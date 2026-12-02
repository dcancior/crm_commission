# -*- coding: utf-8 -*-
# ╔══════════════════════════════════════════════════════════════════╗
# ║  DCR INFORMATIC SERVICES SAS DE CV                               ║
# ║  Web: https://www.dcrsoluciones.com                              ║
# ║  Contacto: info@dcrsoluciones.com                                ║
# ║                                                                  ║
# ║  Este módulo está bajo licencia (LGPLv3).                        ║
# ║  Licencia completa: https://www.gnu.org/licenses/lgpl-3.0.html   ║
# ╚══════════════════════════════════════════════════════════════════╝

from odoo import models, fields, api
from odoo.exceptions import ValidationError
from datetime import datetime
import calendar
import re  # para _get_report_base_filename


# Campos que definen CUÁNTO se pagó y EN QUÉ PERIODO. Una vez la comisión está
# marcada como pagada dejan de recalcularse: el reporte tiene que seguir
# cuadrando con el dinero que ya salió del taller, aunque después cambie el
# método de cálculo, el momento en que nace la comisión, el precio del servicio
# o las horas de la ficha del producto. La fecha también se congela: una
# comisión pagada en el reporte de noviembre no puede mudarse a diciembre.
# El resto de campos (nombres, vehículo) sí se refrescan: son descriptivos.
_CAMPOS_CONGELADOS_AL_PAGAR = (
    'payout',
    'calc_method',
    'cost_per_hour',
    'porcentaje_comision',
    'hours',
    'quantity',
    'subtotal_customer',
    'invoice_date',
    'month',
    'year',
    'invoice_id',
)

# Estados de una factura de cliente que cuentan como "ya la pagó el cliente".
# in_payment: el pago está registrado pero aún no se concilia con el banco; para
# el taller el cliente ya pagó.
_FACTURA_PAGADA = ('paid', 'in_payment')


def _fecha_pago_factura(move):
    """Día en que la factura quedó saldada: el del último pago que se le aplicó.

    Sale de las conciliaciones de su línea por cobrar (max_date es la fecha más
    reciente entre la factura y el pago). False si no tiene pagos aplicados.
    """
    cobro = move.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')
    fechas = [p.max_date for p in (cobro.matched_debit_ids | cobro.matched_credit_ids) if p.max_date]
    return max(fechas) if fechas else False


def _trigger_note(trigger):
    """Texto corto que dice qué servicios entran al periodo del reporte."""
    if trigger == 'confirm':
        return ("Se cuentan los servicios de las órdenes confirmadas en el periodo "
                "(fecha de la orden).")
    return ("Se cuentan los servicios cuya factura quedó pagada en el periodo "
            "(fecha del pago).")


def _calc_method_note(methods):
    """Texto corto que dice con qué método se calculó la comisión mostrada.

    Recibe los métodos REALMENTE usados al generar cada comisión (se guardan en
    mechanic.commission.entry.calc_method), no el que esté configurado hoy: si
    alguien cambia el ajuste, las comisiones ya generadas conservan el método
    con el que se calcularon, y tanto el wizard como el PDF tienen que decir la
    verdad sobre lo que están mostrando.

    Devuelve '' si no hay métodos, para que quien llame decida el respaldo.
    """
    methods = {m for m in methods if m}
    if len(methods) > 1:
        return ("Método de cálculo: mixto — estas líneas se generaron con ambos métodos "
                "(costo/hora × horas × cantidad, y precio unitario × cantidad × %).")
    if 'percent' in methods:
        return "Método de cálculo: porcentaje — precio unitario × cantidad × % del mecánico."
    if 'hours_cost' in methods:
        return "Método de cálculo: costo por hora — costo/hora × horas requeridas × cantidad."
    return ""


class MechanicCommissionWizard(models.TransientModel):
    _name = "mechanic.commission.wizard"
    _description = "Wizard: Comisiones de mecánicos por rango de fechas (facturas activas)"

    # === Filtros ===
    employee_selection = fields.Selection(
        string="Mecánico",
        selection="_get_employee_selection",
        required=True,
        default='all',
    )
    employee_id = fields.Many2one(
        "hr.employee",
        string="Mecánico Interno",
        compute="_compute_employee_from_selection",
        store=True,
    )

    # >>> RANGO DE FECHAS (reemplaza month/year)
    def _default_date_from(self):
        today = fields.Date.context_today(self)
        # today es datetime.date; llevamos al primer día del mes actual
        return today.replace(day=1)

    def _default_date_to(self):
        today = fields.Date.context_today(self)
        last_day = calendar.monthrange(today.year, today.month)[1]
        return today.replace(day=last_day)

    date_from = fields.Date(string="Desde", required=True, default=_default_date_from)
    date_to = fields.Date(string="Hasta", required=True, default=_default_date_to)

    # === KPIs ===
    services_count = fields.Integer(
        string="Servicios (líneas)",
        compute="_compute_totals",
        store=False,
    )
    total_hours = fields.Float(
        string="Horas totales",
        compute="_compute_totals",
        store=False,
        digits=(16, 2),
    )
    payout_total = fields.Monetary(
        string="Total a pagar",
        compute="_compute_totals",
        store=False,
        currency_field="currency_id",
    )
    amount_invoiced = fields.Monetary(
        string="Importe facturado (cliente)",
        compute="_compute_totals",
        store=False,
        currency_field="currency_id",
    )
    currency_id = fields.Many2one(
        "res.currency",
        default=lambda self: self.env.company.currency_id.id,
    )

    # O2M NO compute: lo pobla exclusivamente _onchange_build_lines()
    line_ids = fields.One2many(
        "mechanic.commission.wizard.line",
        "wizard_id",
        string="Pago de comisión por servicio",
        readonly=False,
    )

    # Usuarios permitidos (miembros del equipo "Mecánicos")
    allowed_user_ids = fields.Many2many('res.users', compute='_compute_allowed_user_ids', store=False)
    allowed_employee_ids = fields.Many2many('hr.employee', compute='_compute_allowed_employee_ids', store=False)

    report_paid_filter = fields.Selection(
        [
            ('all', 'Todas'),
            ('paid', 'Pagadas'),
            ('unpaid', 'No pagadas'),
        ],
        string="Filtrar para PDF",
        default='all',
    )

    # Nota al pie de los KPIs: con qué método se calcularon las comisiones que
    # se están viendo. Va como texto y no como Selection porque puede ser mixto.
    calc_method_note = fields.Char(
        string="Método de cálculo",
        compute="_compute_calc_method_note",
        store=False,
    )

    # Qué servicios entran al periodo: depende del "Momento de pago de comisión"
    # de la compañía (ver _onchange_build_lines).
    trigger_note = fields.Char(
        string="Momento de pago",
        compute="_compute_trigger_note",
        store=False,
    )

    def _compute_trigger_note(self):
        for w in self:
            w.trigger_note = _trigger_note(w.env.company.mechanic_commission_trigger)

    @api.depends('line_ids', 'line_ids.calc_method')
    def _compute_calc_method_note(self):
        for w in self:
            # Sin líneas todavía, se anuncia el método configurado hoy: es el
            # que se va a aplicar en cuanto se generen.
            w.calc_method_note = (
                _calc_method_note(w.line_ids.mapped('calc_method'))
                or _calc_method_note([w.env.company.mechanic_commission_calc_method])
            )

    # --- Validaciones de rango ---
    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        for w in self:
            if w.date_from and w.date_to and w.date_from > w.date_to:
                raise ValidationError("La fecha 'Desde' no puede ser posterior a la fecha 'Hasta'.")

    # --- PERSISTENCIA de lo editado en líneas (forma de pago, pagado, metadata) ---
    def _inverse_line_ids(self):
        for w in self:
            for line in w.line_ids:
                entry = line.commission_entry_id
                if not entry:
                    continue

                vals = {}
                # Si el usuario eligió forma de pago, forzar pagado + metadata
                if line.pago_comision:
                    vals.update({
                        'pago_comision': line.pago_comision,
                        'is_paid': True,
                        'paid_date': fields.Datetime.now(),
                        'paid_by': self.env.user.id,
                    })
                # Si tocó explícitamente el check de pagado (por edición inline)
                if line.is_paid and not entry.is_paid:
                    vals.setdefault('is_paid', True)
                    vals.setdefault('paid_date', fields.Datetime.now())
                    vals.setdefault('paid_by', self.env.user.id)
                elif (not line.is_paid) and entry.is_paid:
                    vals.update({'is_paid': False, 'paid_date': False, 'paid_by': False})

                if vals:
                    entry.write(vals)

    # Botón "Guardar cambios": NO 'reload' (cierra modal). Reabre el MISMO wizard.
    def action_save_lines(self):
        self.ensure_one()
        self._inverse_line_ids()      # persiste pagos/forma/metadata
        self._onchange_build_lines()  # reconstruye el O2M con los entries actuales
        self._compute_totals()        # recalcula KPIs ya mismo

        # Mantiene el modal abierto y evita cierres
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Cambios guardados',
                'message': 'Líneas y totales actualizados.',
                'sticky': False,
            }
        }

    def _get_employee_selection(self):
        """Devuelve lista de opciones: [('all', 'Todos')] + [(emp.id, emp.name), ...]"""
        Employee = self.env['hr.employee']
        # Buscar empleados con job que contenga 'Mecán'
        mechanics = Employee.search([
            ('active', '=', True),
            ('job_id.name', 'ilike', 'Mecán')
        ])
        options = [('all', 'Todos')]
        for emp in mechanics:
            options.append((str(emp.id), emp.name))
        return options
    
    @api.depends('employee_selection')
    def _compute_employee_from_selection(self):
        """Convierte la selección en employee_id real para lógica interna"""
        Employee = self.env['hr.employee']
        for w in self:
            if w.employee_selection == 'all':
                w.employee_id = False  # Significa "todos"
            else:
                try:
                    emp_id = int(w.employee_selection)
                    w.employee_id = Employee.browse(emp_id)
                except (ValueError, TypeError):
                    w.employee_id = False

    @api.depends()
    def _compute_allowed_employee_ids(self):
        Team = self.env['crm.team']
        Employee = self.env['hr.employee']
        team = Team.search([('name', '=', 'Mecánicos')], limit=1) \
            or Team.search([('name', 'ilike', 'mecan')], limit=1)
        emps = Employee.browse([])
        if team:
            member_users = team.member_ids.mapped('user_id')
            if team.user_id:
                member_users |= team.user_id
            if member_users:
                emps = Employee.search([('user_id', 'in', member_users.ids)])
        for w in self:
            w.allowed_employee_ids = emps

    @api.depends()
    def _compute_allowed_user_ids(self):
        Team = self.env['crm.team']
        team = Team.search([('name', '=', 'Mecánicos')], limit=1)
        for w in self:
            if team:
                users = team.member_ids.mapped('user_id')
                if team.user_id:
                    users |= team.user_id
                w.allowed_user_ids = users
            else:
                w.allowed_user_ids = self.env['res.users'].browse([])

    # >>>>>> Calcula KPIs leyendo mechanic.commission.entry y respeta el filtro <<<<<<
    @api.depends(
        'employee_selection', 'date_from', 'date_to', 'report_paid_filter',
        'line_ids', 'line_ids.is_paid', 'line_ids.pago_comision'
    )
    def _compute_totals(self):
        Entry = self.env['mechanic.commission.entry']
        for w in self:
            if not (w.date_from and w.date_to):
                w.services_count = 0
                w.total_hours = 0.0
                w.payout_total = 0.0
                w.amount_invoiced = 0.0
                continue

            date_start = fields.Date.to_string(w.date_from)
            date_end = fields.Date.to_string(w.date_to)

            # Busca entries vinculadas a order_line (no a invoice_line) del rango seleccionado
            # Las entries pueden no tener factura aún (invoice_id=False es válido)
            dom = [
                ('invoice_date', '>=', date_start),
                ('invoice_date', '<=', date_end),
                ('order_line_id', '!=', False),  # Solo entries de orden de venta
            ]
            
            # Filtrar por empleado si no es "Todos"
            if w.employee_selection != 'all' and w.employee_id:
                dom.append(('employee_id', '=', w.employee_id.id))
            elif w.employee_selection == 'all':
                # Filtrar solo empleados mecánicos
                Employee = w.env['hr.employee']
                mechanics = Employee.search([
                    ('active', '=', True),
                    ('job_id.name', 'ilike', 'Mecán')
                ])
                if mechanics:
                    dom.append(('employee_id', 'in', mechanics.ids))
            
            entries = Entry.search(dom)

            # Solo contar entries con payout > 0 (igual que las mostradas en la tabla)
            entries = entries.filtered(lambda e: e.payout and e.payout > 0)

            if w.report_paid_filter == 'paid':
                entries = entries.filtered(lambda e: e.is_paid)
            elif w.report_paid_filter == 'unpaid':
                entries = entries.filtered(lambda e: not e.is_paid)

            w.services_count = len(entries)
            w.total_hours = sum(entries.mapped('hours') or [0.0])
            w.payout_total = sum(entries.mapped('payout') or [0.0])
            w.amount_invoiced = sum(entries.mapped('subtotal_customer') or [0.0])

    def action_print_pdf(self):
        self.ensure_one()
        self._compute_totals()

        cur = self.currency_id or self.env.company.currency_id
        decimals = int(getattr(cur, "decimal_places", 2) or 2)

        def _num(x, nd=2):
            return f"{(x or 0.0):.{nd}f}"

        def _money(x):
            val = f"{(x or 0.0):.{decimals}f}"
            return f"{cur.symbol} {val}" if (getattr(cur, "position", "after") == "before") else f"{val} {cur.symbol}"

        # Aplica filtro para el PDF sobre las líneas del wizard
        line_records = self.line_ids
        # Excluir líneas con payout <= 0 también en el PDF
        line_records = line_records.filtered(lambda r: r.payout and r.payout > 0)
        if self.report_paid_filter == 'paid':
            line_records = line_records.filtered(lambda r: bool(r.is_paid))
        elif self.report_paid_filter == 'unpaid':
            line_records = line_records.filtered(lambda r: not bool(r.is_paid))

        # KPIs recalculados para el PDF según el filtro
        services_count_pdf = len(line_records)
        total_hours_pdf = sum(line_records.mapped('hours') or [0.0])
        payout_total_pdf = sum(line_records.mapped('payout') or [0.0])
        amount_invoiced_pdf = sum(line_records.mapped('subtotal_customer') or [0.0])

        # Construir líneas para el template desde line_records filtradas
        lines = [{
            "is_paid": bool(l.is_paid),
            "invoice_name": l.invoice_name or "",
            "invoice_date": l.invoice_date or "",
            "product_name": l.product_name or "",
            "nombre_auto": l.nombre_auto or "",  # ya es texto (related a .name)
            "color_auto": l.color_auto or "",
            "quantity": _num(l.quantity, 2),
            "cost_per_hour": _money(l.cost_per_hour),
            "hours": _num(l.hours, 2),
            "subtotal_customer": _money(l.subtotal_customer),
            "payout": _money(l.payout),
            "paid_date": fields.Datetime.to_string(l.paid_date) if l.paid_date else "",
        } for l in line_records]

        # Etiqueta de periodo para el reporte
        date_from_txt = fields.Date.to_string(self.date_from) if self.date_from else ""
        date_to_txt = fields.Date.to_string(self.date_to) if self.date_to else ""
        period_label = f"{date_from_txt} → {date_to_txt}".strip()

        data = {
            "employee_name": "Todos los mecánicos" if self.employee_selection == 'all' else (self.employee_id.name or ""),
            # Compatibilidad previa: dejamos claves antiguas vacías por si el QWeb aún las referencia
            "month": "",
            "month_name": "",
            "year": "",
            # Nuevas claves de periodo
            "date_from": date_from_txt,
            "date_to": date_to_txt,
            "period_label": period_label,
            # KPIs
            "services_count": int(services_count_pdf or 0),
            "total_hours": _num(total_hours_pdf, 2),
            "amount_invoiced": _money(amount_invoiced_pdf),
            "payout_total": _money(payout_total_pdf),
            # Se calcula sobre line_records (ya filtradas) para que la nota
            # describa exactamente lo que se imprime, no lo que hay en pantalla.
            "calc_method_note": (
                _calc_method_note(line_records.mapped('calc_method'))
                or _calc_method_note([self.env.company.mechanic_commission_calc_method])
            ),
            "trigger_note": _trigger_note(self.env.company.mechanic_commission_trigger),
            "lines": lines,
        }
        return self.env.ref('crm_commission.action_mechanic_commission_report').report_action(self, data=data)

    # ÚNICO lugar que construye line_ids (blindado y por registro)
    @api.onchange('employee_selection', 'date_from', 'date_to')
    def _onchange_build_lines(self):
        for w in self:
            lines_cmds = []

            if not (w.date_from and w.date_to and w.employee_selection):
                w.line_ids = [(5, 0, 0)]
                continue

            date_start = fields.Date.to_string(w.date_from)
            date_end = fields.Date.to_string(w.date_to)

            # QUÉ LÍNEAS ENTRAN AL PERIODO Y CON QUÉ FECHA, según el
            # "Momento de pago de comisión" de la compañía:
            # - confirm: las de órdenes confirmadas en el rango, con la fecha de la orden.
            # - paid: las que tienen su factura pagada en el rango, con la fecha del pago.
            # fecha_por_linea = {sale.order.line: (fecha del periodo, facturas)}
            trigger = w.env.company.mechanic_commission_trigger or 'paid'
            if trigger == 'paid':
                fecha_por_linea = w._lineas_con_factura_pagada(w.date_from, w.date_to)
            else:
                orders = w.env['sale.order'].search([
                    ('state', '=', 'sale'),  # solo pedidos confirmados/publicados
                    ('date_order', '>=', date_start),
                    ('date_order', '<=', date_end),
                ])
                no_facturas = w.env['account.move']
                fecha_por_linea = {
                    line: (line.order_id.date_order or fields.Date.context_today(w), no_facturas)
                    for line in orders.mapped('order_line')
                }

            # LÍNEAS DE SERVICIO DE LOS mecánicos seleccionados
            # Nota: exclude_from_totals es un campo del módulo externo 'repairshop_automobile'
            # Usamos try-except para evitar errores si el campo no existe en el modelo
            
            # Determinar qué mecánicos incluir
            if w.employee_selection == 'all':
                # Obtener todos los empleados con trabajo de mecánico
                Employee = w.env['hr.employee']
                target_mechanics = Employee.search([
                    ('active', '=', True),
                    ('job_id.name', 'ilike', 'Mecán')
                ])
            else:
                # Solo el mecánico seleccionado
                target_mechanics = w.employee_id
            
            if not target_mechanics:
                w.line_ids = [(5, 0, 0)]
                continue
                
            order_lines = w.env['sale.order.line'].concat(*fecha_por_linea).filtered(
                lambda l: l.product_id and l.product_id.type == 'service'
                          and getattr(l, 'mechanic_id', False)
                          and l.mechanic_id in target_mechanics
                          and l.order_id.state == 'sale'  # Asegura que la orden sigue confirmada
            )
            
            # Excluir líneas marcadas con exclude_from_totals=True (si existe el campo)
            try:
                order_lines = order_lines.filtered(lambda l: not l.exclude_from_totals)
            except AttributeError:
                # El campo no existe en esta instalación
                pass


            Entry = w.env['mechanic.commission.entry']
            entries_to_keep = Entry.browse()

            for line in order_lines:
                tmpl = line.product_id.product_tmpl_id

                cph = getattr(tmpl, 'mechanic_cost_per_hour', None)
                if cph in (None, False):
                    cph = getattr(tmpl, 'service_cost_per_hour', 0.0)
                cph = cph or 0.0

                hrs_req = getattr(tmpl, 'mechanic_hours_required', None)
                if hrs_req in (None, False):
                    hrs_req = getattr(tmpl, 'service_hours_required', 0.0)
                hrs_req = hrs_req or 0.0

                qty = line.product_uom_qty or 0.0
                hrs = hrs_req * qty

                # ¿Esta línea ya tiene comisión generada?
                entry = Entry.search([
                    ('employee_id', '=', line.mechanic_id.id),  # Buscar por el mecánico real
                    ('order_line_id', '=', line.id)
                ], limit=1)

                # El método de la compañía manda SOLO para comisiones nuevas.
                # Una comisión que ya existe conserva el método con el que nació,
                # así cambiar el ajuste afecta a las órdenes de ahí en adelante y
                # no reescribe lo que ya se calculó (y quizá ya se pagó).
                metodo_actual = w.env.company.mechanic_commission_calc_method or 'hours_cost'
                calc_method = (entry.calc_method or metodo_actual) if entry else metodo_actual

                # - hours_cost: costo por hora × horas (comportamiento original)
                # - percent: % del precio unitario × cantidad (el % viene de la
                #   línea de cotización; si no, del producto)
                if calc_method == 'percent':
                    # Manda el % escrito en la línea (un ajuste para ese trabajo
                    # concreto). Si la línea no trae nada, decide el servicio, que
                    # puede responder 0 a propósito: hay trabajos que el taller paga
                    # a mecánicos externos y no comisionan a los internos.
                    porcentaje = getattr(line, 'porcentaje_comision_mecanico', 0.0) or 0.0
                    if not porcentaje:
                        porcentaje = tmpl._mechanic_effective_percent() if tmpl else 0.0
                    payout = (line.price_unit or 0.0) * qty * (porcentaje / 100.0)
                else:
                    porcentaje = getattr(tmpl, 'porcentaje_comision_mecanico', 0.0) or 0.0
                    payout = cph * hrs

                # Información del vehículo desde el pedido
                car_id = False
                marca_auto = False
                nombre_auto = False
                color_auto = False
                if line.order_id and hasattr(line.order_id, 'selected_car_id') and line.order_id.selected_car_id:
                    car = line.order_id.selected_car_id
                    car_id = car.id
                    marca_auto = getattr(car, 'marca_auto', False)
                    nombre_auto = getattr(car, 'nombre_auto', False)
                    color_auto = getattr(car, 'color_auto', False)

                # Fecha que ubica la comisión en un periodo: la de la orden o la
                # del pago de su factura, según el momento configurado.
                order_dt, facturas = fecha_por_linea[line]
                month_text = str(order_dt.month).zfill(2)
                year_text = str(order_dt.year)

                folio = line.order_id.name or ""
                if facturas:
                    folio = f"{folio} · {', '.join(facturas.mapped('name'))}"

                vals_base = {
                    'company_id': w.env.company.id,
                    'employee_id': line.mechanic_id.id,  # El mecánico real de la línea
                    # Al confirmar todavía no hay factura; al pagar, la que se cobró.
                    'invoice_id': facturas[:1].id or False,
                    'invoice_line_id': False,  # Se liga a la línea de cotización, no a la de factura
                    'order_id': line.order_id.id,
                    'order_line_id': line.id,
                    'invoice_name': f'{folio} - {line.order_id.partner_id.display_name}',
                    'invoice_date': order_dt,
                    'product_id': line.product_id.id,
                    'product_name': line.product_id.display_name,
                    'quantity': qty,
                    'hours': hrs,
                    'subtotal_customer': line.price_subtotal,
                    'payout': payout,
                    'cost_per_hour': cph,
                    'porcentaje_comision': porcentaje,
                    'calc_method': calc_method,
                    'currency_id': line.currency_id.id or w.env.company.currency_id.id,
                    'car_id': car_id,
                    'marca_auto': marca_auto,
                    'nombre_auto': nombre_auto.id if nombre_auto else False,
                    'color_auto': color_auto,
                    'month': month_text,
                    'year': year_text,
                }

                if entry:
                    if entry.is_paid:
                        # Ya pagada: se actualiza solo lo descriptivo. El importe,
                        # el método y sus insumos quedan como estaban.
                        vals_base = {k: v for k, v in vals_base.items()
                                     if k not in _CAMPOS_CONGELADOS_AL_PAGAR}
                    entry.write(vals_base)
                else:
                    entry = Entry.create(vals_base)

                entries_to_keep |= entry

            # Las comisiones ya pagadas del periodo se quedan en la tabla aunque su
            # línea ya no entre (por ejemplo, se pagó con "al confirmar" y luego se
            # cambió a "cuando se paga la factura"): así la tabla cuadra con los
            # totales de arriba, que cuentan todo lo del periodo.
            entries_to_keep |= Entry.search([
                ('invoice_date', '>=', date_start),
                ('invoice_date', '<=', date_end),
                ('order_line_id', '!=', False),
                ('is_paid', '=', True),
                ('employee_id', 'in', target_mechanics.ids),
            ])

            # Elimina entradas de comisión que provengan de líneas de factura (legacy)
            # Solo deben existir entradas ligadas a order_line_id, no a invoice_line_id
            cleanup_domain = [
                ('invoice_line_id', '!=', False),
                ('order_line_id', '=', False),
                ('invoice_date', '>=', date_start),
                ('invoice_date', '<=', date_end),
            ]
            if w.employee_selection != 'all' and w.employee_id:
                cleanup_domain.append(('employee_id', '=', w.employee_id.id))
            else:
                # Para "todos", limpiar solo mecánicos válidos
                if target_mechanics:
                    cleanup_domain.append(('employee_id', 'in', target_mechanics.ids))
                    
            # sudo(): borrar lo que ya no aplica es parte de armar el reporte, y quien
            # solo tiene "Ver Comisiones de Mecánicos" no tiene permiso de borrar.
            obsolete_invoice_entries = Entry.search(cleanup_domain)
            if obsolete_invoice_entries:
                obsolete_invoice_entries.sudo().unlink()
                
            # Limpieza: elimina entradas del rango que ya no aplican (p.ej., orden
            # cancelada, o una factura que dejó de estar pagada). Nunca las ya
            # pagadas al mecánico: ese dinero ya salió y el reporte debe seguir
            # mostrándolo.
            cleanup_domain2 = [
                ('invoice_date', '>=', date_start),
                ('invoice_date', '<=', date_end),
                ('id', 'not in', entries_to_keep.ids),
                ('is_paid', '=', False),
            ]
            if w.employee_selection != 'all' and w.employee_id:
                cleanup_domain2.append(('employee_id', '=', w.employee_id.id))
            else:
                # Para "todos", limpiar solo mecánicos válidos  
                if target_mechanics:
                    cleanup_domain2.append(('employee_id', 'in', target_mechanics.ids))
                    
            obsolete = Entry.search(cleanup_domain2)
            if obsolete:
                obsolete.sudo().unlink()  # ver sudo() arriba; las pagadas no entran aquí

            # Construir comandos (aplicando filtro si corresponde)
            lines_cmds = [
                    (0, 0, {
                        'commission_entry_id': e.id,
                    })
                    for e in entries_to_keep.sorted(lambda r: (r.invoice_date or fields.Date.today(), r.id)) if e.payout and e.payout > 0
                ]

            if w.report_paid_filter == 'paid':
                lines_cmds = [cmd for cmd in lines_cmds if cmd and cmd[2] and
                              w.env['mechanic.commission.entry'].browse(cmd[2]['commission_entry_id']).is_paid]
            elif w.report_paid_filter == 'unpaid':
                lines_cmds = [cmd for cmd in lines_cmds if cmd and cmd[2] and
                              not w.env['mechanic.commission.entry'].browse(cmd[2]['commission_entry_id']).is_paid]

            w.line_ids = [(5, 0, 0)] + lines_cmds

    def _lineas_con_factura_pagada(self, date_from, date_to):
        """Líneas de venta cuya factura quedó pagada entre date_from y date_to.

        Devuelve {sale.order.line: (fecha de pago, facturas)}. Una línea cuenta
        cuando TODAS sus facturas de cliente publicadas están pagadas, y su fecha
        es la del día en que se saldó la última. Se parte de los pagos aplicados
        en el rango para no recorrer todas las facturas de la historia.

        Se lee con sudo(): quien ve comisiones de mecánicos no tiene por qué
        tener permisos de contabilidad, y aquí solo se averigua si una factura
        está pagada y desde cuándo. Las líneas que se devuelven se vuelven a
        leer con el usuario normal (concat en _onchange_build_lines).
        """
        partials = self.env['account.partial.reconcile'].sudo().search([
            ('max_date', '>=', date_from),
            ('max_date', '<=', date_to),
            # sudo() se salta las reglas de compañía: solo las que el usuario tiene activas.
            ('company_id', 'in', self.env.companies.ids),
        ])
        facturas_del_rango = (partials.debit_move_id.move_id | partials.credit_move_id.move_id).filtered(
            lambda m: m.move_type == 'out_invoice' and m.state == 'posted'
            and m.payment_state in _FACTURA_PAGADA)

        resultado = {}
        for line in facturas_del_rango.invoice_line_ids.sale_line_ids:
            facturas = line.invoice_lines.move_id.filtered(
                lambda m: m.move_type == 'out_invoice' and m.state == 'posted')
            if not facturas or any(m.payment_state not in _FACTURA_PAGADA for m in facturas):
                continue
            fechas = [f for f in (_fecha_pago_factura(m) for m in facturas) if f]
            fecha = max(fechas) if fechas else False
            if fecha and date_from <= fecha <= date_to:
                resultado[line] = (fecha, facturas)

        # Solo las líneas que el usuario puede ver (reglas de registro), igual que
        # cuando se buscan las órdenes confirmadas sin sudo().
        visibles = set(self.env['sale.order.line'].search(
            [('id', 'in', [l.id for l in resultado])]).ids)
        return {l: v for l, v in resultado.items() if l.id in visibles}

    @api.onchange('report_paid_filter')
    def _onchange_report_paid_filter(self):
        self._onchange_build_lines()

    def action_mark_all_paid(self):
        self.ensure_one()
        entries = self.line_ids.mapped('commission_entry_id')
        if not entries:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Marcar como pagadas',
                    'message': 'No hay líneas para marcar.',
                    'sticky': False,
                }
            }
        return {
            'type': 'ir.actions.act_window',
            'name': 'Marcar todas como pagadas',
            'res_model': 'mechanic.commission.mass.pay.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_entry_ids': [(6, 0, entries.ids)],
                'parent_wizard_id': self.id,
            }
        }

    def _get_report_base_filename(self):
        """Nombre del archivo: Reporte de comisiones (Mecánico) AAAA-MM-DD HH-MM"""
        self.ensure_one()
        if self.employee_selection == 'all':
            mech_safe = "Todos los mecánicos"
        else:
            mech = (self.employee_id.name or "Sin mecanico").strip()
            mech_safe = re.sub(r'[\\/*?:"<>|]', '-', mech)
        dt_local = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        stamp = dt_local.strftime('%Y-%m-%d %H-%M')
        # Añadimos el rango en el nombre para ubicar rápido el archivo
        date_from_txt = fields.Date.to_string(self.date_from) if self.date_from else ""
        date_to_txt = fields.Date.to_string(self.date_to) if self.date_to else ""
        return f"Reporte de comisiones ({mech_safe}) {date_from_txt} a {date_to_txt} - {stamp}"


class MechanicCommissionWizardLine(models.TransientModel):
    _name = 'mechanic.commission.wizard.line'
    _description = 'Línea wizard comisión mecánicos'

    order_id = fields.Many2one('sale.order', string='Cotización/Orden', related='commission_entry_id.order_id', readonly=True)
    order_line_id = fields.Many2one('sale.order.line', string='Línea de cotización/orden', related='commission_entry_id.order_line_id', readonly=True)

    wizard_id = fields.Many2one('mechanic.commission.wizard', required=True, ondelete='cascade')
    commission_entry_id = fields.Many2one('mechanic.commission.entry', ondelete='cascade')

    ## Copias para visualización -> RELATED
    employee_name = fields.Char(related='commission_entry_id.employee_id.name', readonly=True, string='Mecánico')
    invoice_name = fields.Char(related='commission_entry_id.invoice_name', readonly=True)
    invoice_date = fields.Date(related='commission_entry_id.invoice_date', readonly=True)
    product_name = fields.Char(related='commission_entry_id.product_name', readonly=True)
    quantity = fields.Float(related='commission_entry_id.quantity', readonly=True)
    hours = fields.Float(related='commission_entry_id.hours', readonly=True)
    subtotal_customer = fields.Monetary(related='commission_entry_id.subtotal_customer',
                                        currency_field='currency_id', readonly=True)
    payout = fields.Monetary(related='commission_entry_id.payout',
                             currency_field='currency_id', readonly=True)

    # Usa la moneda de la entrada (más correcto que la del wizard)
    currency_id = fields.Many2one(related='commission_entry_id.currency_id', readonly=True)

    cost_per_hour = fields.Monetary(
        string='Costo por hora',
        readonly=True,
        currency_field='currency_id',
        related='commission_entry_id.cost_per_hour'
    )
    
    porcentaje_comision = fields.Float(
        string='% Comisión',
        related='commission_entry_id.porcentaje_comision',
        readonly=True,
        digits=(5, 2)
    )

    calc_method = fields.Selection(
        string='Método de cálculo',
        related='commission_entry_id.calc_method',
        readonly=True,
    )

    # Estado de pago (editable)
    is_paid = fields.Boolean(string='Pagado', related='commission_entry_id.is_paid', readonly=False)

    # Metadata pago (solo lectura aquí, se setea al escribir)
    paid_date = fields.Datetime(related='commission_entry_id.paid_date', readonly=True)
    paid_by = fields.Many2one('res.users', related='commission_entry_id.paid_by', readonly=True)

    # Forma de pago (editable, persiste en entry)
    pago_comision = fields.Selection(
        [('efect', 'Efectivo'), ('trans', 'Transferencia')],
        string='Forma de pago',
        related='commission_entry_id.pago_comision',
        readonly=False,
        store=False,
    )

    # Campos del vehículo (relacionados)
    marca_auto = fields.Char(
        string='Marca',
        related='commission_entry_id.marca_auto',
        readonly=True
    )
    nombre_auto = fields.Char(
        string='Modelo',
        related='commission_entry_id.nombre_auto',
        readonly=True
    )
    color_auto = fields.Char(
        string='Color',
        related='commission_entry_id.color_auto',
        readonly=True
    )

    def write(self, vals):
        res = super().write(vals)
        for line in self:
            entry = line.commission_entry_id
            if not entry:
                continue

            # Toggle desde check
            if 'is_paid' in vals:
                if vals['is_paid']:
                    entry.write({
                        'is_paid': True,
                        'paid_date': fields.Datetime.now(),
                        'paid_by': self.env.user.id,
                        **({} if entry.pago_comision else {'pago_comision': 'efect'}),
                    })
                else:
                    # También se borra la forma de pago: si se quedara, "Guardar
                    # cambios" (_inverse_line_ids) la vería y volvería a marcarla
                    # como pagada.
                    entry.write({
                        'is_paid': False,
                        'paid_date': False,
                        'paid_by': False,
                        'pago_comision': False,
                    })

            # Elegir forma de pago => marcar pagado + metadata
            if 'pago_comision' in vals and vals['pago_comision']:
                entry.write({
                    'pago_comision': vals['pago_comision'],
                    'is_paid': True,
                    'paid_date': fields.Datetime.now(),
                    'paid_by': self.env.user.id,
                })
        return res


class MechanicCommissionMassPayWizard(models.TransientModel):
    _name = 'mechanic.commission.mass.pay.wizard'
    _description = 'Marcar comisiones pagadas (masivo)'

    entry_ids = fields.Many2many(
        'mechanic.commission.entry',
        'mc_masspay_entry_rel',
        'wizard_id',
        'entry_id',
        string='Entradas',
        required=True,
    )
    pago_comision = fields.Selection(
        [('efect', 'Efectivo'), ('trans', 'Transferencia')],
        string='Forma de pago',
        required=True
    )
    paid_date = fields.Datetime(string='Fecha y hora de pago', default=lambda self: fields.Datetime.now())
    pay_note = fields.Char(string='Nota (opcional)')

    def action_confirm(self):
        self.ensure_one()
        vals = {
            'is_paid': True,
            'pago_comision': self.pago_comision,
            'paid_date': self.paid_date,
            'paid_by': self.env.user.id,
        }
        if self.pay_note:
            vals['pay_note'] = self.pay_note
        # Solo las pendientes: a una comisión ya pagada no se le cambia la fecha
        # ni la forma de pago (mismo criterio que el reporte de ventas).
        self.entry_ids.filtered(lambda e: not e.is_paid).write(vals)

        parent_id = self.env.context.get('parent_wizard_id')
        if parent_id:
            return {
                'type': 'ir.actions.act_window',
                'res_model': 'mechanic.commission.wizard',
                'res_id': parent_id,
                'view_mode': 'form',
                'view_id': self.env.ref('crm_commission.view_mechanic_commission_wizard_form').id,
                'target': 'new',
                'context': dict(self.env.context, notif_msg='Comisiones marcadas como pagadas.'),
            }
        return {'type': 'ir.actions.act_window_close'}
