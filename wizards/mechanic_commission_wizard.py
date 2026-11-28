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
from odoo.exceptions import ValidationError, UserError
from datetime import datetime, date, time
import pytz
import re  # para _get_report_base_filename


class MechanicCommissionWizard(models.TransientModel):
    _name = "mechanic.commission.wizard"
    _description = "Wizard: Comisiones de mecánicos por rango de fechas (facturas activas)"

    # === Filtros ===
    # Sin valor por defecto: el reporte abre vacío (rápido) y el usuario elige
    # qué consultar antes de pulsar "Aplicar filtros".
    employee_selection = fields.Selection(
        string="Mecánico",
        selection="_get_employee_selection",
        required=True,
    )
    employee_id = fields.Many2one(
        "hr.employee",
        string="Mecánico Interno",
        compute="_compute_employee_from_selection",
        store=True,
    )

    # >>> RANGO DE FECHAS (reemplaza month/year). Sin valor por defecto: antes
    # abría con todo el mes en curso de todos los mecánicos y tardaba en cargar.
    date_from = fields.Date(string="Desde", required=True)
    date_to = fields.Date(string="Hasta", required=True)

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

    # O2M NO compute: lo pobla exclusivamente _build_lines()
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

    # === Ordenación de la tabla (se sincroniza al pulsar un encabezado) ===
    # Guarda el criterio de orden elegido en la vista para que el PDF salga en el
    # mismo orden que la tabla. Lo rellena list_sort_sync.js.
    sort_field = fields.Char(string="Ordenar por", default='order_id')
    sort_direction = fields.Char(string="Sentido del orden", default='asc')
    # Solo informativo en pantalla (no aparece en el PDF)
    sort_label = fields.Char(string="Orden actual", compute='_compute_sort_label')

    # === Filtros APLICADOS ===
    # La tabla y los KPIs ya no cambian solos al mover un filtro: muestran lo que
    # se consultó la última vez que se pulsó "Aplicar filtros". Aquí se guarda esa
    # foto; los campos de arriba (employee_selection, date_from, ...) son solo lo
    # que el usuario está eligiendo en pantalla.
    applied_employee_selection = fields.Char(string="Mecánico aplicado")
    applied_date_from = fields.Date(string="Desde aplicado")
    applied_date_to = fields.Date(string="Hasta aplicado")
    applied_paid_filter = fields.Char(string="Filtro de pago aplicado")
    # True cuando lo elegido en pantalla no coincide con lo que se está mostrando
    filters_dirty = fields.Boolean(
        string="Filtros pendientes de aplicar",
        compute='_compute_filters_dirty',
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
        self._build_lines()           # reconstruye el O2M con los filtros ya aplicados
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
            ('department_id.name', 'ilike', 'Mecánicos')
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
            if not w.employee_selection or w.employee_selection == 'all':
                w.employee_id = False  # Vacío o "todos"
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
        'applied_employee_selection', 'applied_date_from', 'applied_date_to', 'applied_paid_filter',
        'line_ids', 'line_ids.is_paid', 'line_ids.pago_comision'
    )
    def _compute_totals(self):
        """KPIs de lo que se está mostrando (filtros aplicados, no los de pantalla)."""
        Entry = self.env['mechanic.commission.entry']
        for w in self:
            if not (w.applied_date_from and w.applied_date_to):
                w.services_count = 0
                w.total_hours = 0.0
                w.payout_total = 0.0
                w.amount_invoiced = 0.0
                continue

            date_start = fields.Date.to_string(w.applied_date_from)
            date_end = fields.Date.to_string(w.applied_date_to)
            applied_employee = w._get_applied_employee()

            # Busca entries vinculadas a order_line (no a invoice_line) del rango seleccionado
            # Las entries pueden no tener factura aún (invoice_id=False es válido)
            dom = [
                ('invoice_date', '>=', date_start),
                ('invoice_date', '<=', date_end),
                ('order_line_id', '!=', False),  # Solo entries de orden de venta
            ]
            
            # Filtrar por empleado si no es "Todos"
            if w.applied_employee_selection != 'all' and applied_employee:
                dom.append(('employee_id', '=', applied_employee.id))
            elif w.applied_employee_selection == 'all':
                # Filtrar solo empleados mecánicos
                Employee = w.env['hr.employee']
                mechanics = Employee.search([
                    ('active', '=', True),
                    ('department_id.name', 'ilike', 'Mecánicos')
                ])
                if mechanics:
                    dom.append(('employee_id', 'in', mechanics.ids))
            
            entries = Entry.search(dom)

            # Solo contar entries con payout > 0 (igual que las mostradas en la tabla)
            entries = entries.filtered(lambda e: e.payout and e.payout > 0)

            if w.applied_paid_filter == 'paid':
                entries = entries.filtered(lambda e: e.is_paid)
            elif w.applied_paid_filter == 'unpaid':
                entries = entries.filtered(lambda e: not e.is_paid)

            w.services_count = len(entries)
            w.total_hours = sum(entries.mapped('hours') or [0.0])
            w.payout_total = sum(entries.mapped('payout') or [0.0])
            w.amount_invoiced = sum(entries.mapped('subtotal_customer') or [0.0])

    @api.depends(
        'employee_selection', 'date_from', 'date_to', 'report_paid_filter',
        'applied_employee_selection', 'applied_date_from', 'applied_date_to', 'applied_paid_filter',
    )
    def _compute_filters_dirty(self):
        for w in self:
            w.filters_dirty = bool(w.applied_date_from) and (
                (w.employee_selection or False) != (w.applied_employee_selection or False)
                or w.date_from != w.applied_date_from
                or w.date_to != w.applied_date_to
                or (w.report_paid_filter or 'all') != (w.applied_paid_filter or 'all')
            )

    def _get_applied_employee(self):
        """Empleado de los filtros aplicados (vacío = todos)."""
        self.ensure_one()
        Employee = self.env['hr.employee']
        sel = self.applied_employee_selection
        if not sel or sel == 'all':
            return Employee
        try:
            return Employee.browse(int(sel)).exists()
        except (ValueError, TypeError):
            return Employee

    def _copy_filters_to_applied(self):
        """Toma lo elegido en pantalla como los filtros a mostrar."""
        for w in self:
            w.applied_employee_selection = w.employee_selection
            w.applied_date_from = w.date_from
            w.applied_date_to = w.date_to
            w.applied_paid_filter = w.report_paid_filter or 'all'

    def _reopen_action(self):
        """Vuelve a abrir este mismo wizard para que la pantalla muestre lo recalculado."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Reporte de Comisiones (Mecánicos)',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref('crm_commission.view_mechanic_commission_wizard_form').id, 'form')],
            'target': 'new',
            'context': self.env.context,
        }

    # Botón "Aplicar filtros"
    def action_apply_filters(self):
        self.ensure_one()
        if not self.employee_selection:
            raise UserError("Selecciona un mecánico (o «Todos»).")
        if not (self.date_from and self.date_to):
            raise UserError("Indica las fechas 'Desde' y 'Hasta'.")
        if self.date_from > self.date_to:
            raise UserError("La fecha 'Desde' no puede ser posterior a la fecha 'Hasta'.")
        self._onchange_build_lines()
        return self._reopen_action()

    @api.depends('sort_field', 'sort_direction')
    def _compute_sort_label(self):
        """Texto que explica con qué columna y en qué sentido se está mostrando la tabla.

        La etiqueta de la columna se toma del propio campo, así que si algún día
        se le cambia el string al campo, este aviso se actualiza solo.
        """
        Line = self.env['mechanic.commission.wizard.line']
        for w in self:
            field = Line._fields.get(w.sort_field or 'order_id')
            if not field:
                w.sort_label = ''
                continue
            sentido = 'descendente' if (w.sort_direction or 'asc') == 'desc' else 'ascendente'
            w.sort_label = (
                f"Se muestra ordenado de manera {sentido} por la columna «{field.string}»"
            )

    @staticmethod
    def _natural_key(value):
        """Clave de orden natural para nombres de documento.

        Separa los números del texto para que S00009 / S9 quede antes que S10,
        y devuelve tuplas homogéneas para que nunca se comparen int con str.
        """
        chunks = [c for c in re.split(r'(\d+)', value or '') if c]
        return tuple((0, int(c), '') if c.isdigit() else (1, 0, c.lower()) for c in chunks)

    def _sort_line_records(self, line_records):
        """Ordena las líneas según sort_field / sort_direction (columna pulsada en la tabla).

        sort_field guarda el name= de la columna del tree. Si está vacío se usa
        order_id (número de cotización/orden ascendente), que es el orden por
        defecto de la tabla; si no corresponde a ningún campo del modelo se
        conserva el orden original.
        """
        self.ensure_one()
        name = self.sort_field or 'order_id'
        field = line_records._fields.get(name)
        if not field:
            return line_records

        def sort_key(line):
            value = line[name]
            if field.type == 'many2one':
                return self._natural_key(value.display_name) if value else ()
            if field.type in ('char', 'text', 'selection', 'html'):
                return self._natural_key(value) if isinstance(value, str) else ()
            if field.type == 'datetime':
                return value or datetime.min
            if field.type == 'date':
                return value or date.min
            if field.type == 'boolean':
                return bool(value)
            return value or 0.0

        return line_records.sorted(key=sort_key, reverse=(self.sort_direction or 'asc') == 'desc')

    def _format_local_datetime(self, value):
        """Datetime guardado en UTC -> texto en la zona horaria del usuario.

        Odoo guarda los Datetime en UTC; en el PDF se escribía tal cual y la
        hora de pago salía adelantada 6 h (Cd. de México / Guadalajara).
        """
        if not value:
            return ""
        return fields.Datetime.context_timestamp(self, value).strftime('%Y-%m-%d %H:%M:%S')

    def action_print_pdf(self):
        self.ensure_one()
        if not self.applied_date_from:
            raise UserError(
                "Todavía no hay información para imprimir.\n"
                "Selecciona los filtros y presiona el botón «Aplicar filtros»."
            )
        if self.filters_dirty:
            raise UserError(
                "Cambiaste los filtros pero no los has aplicado.\n"
                "Presiona el botón «Aplicar filtros» para ver los cambios y después descarga el PDF."
            )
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

        # Respeta el orden con el que el usuario dejó la tabla en pantalla
        line_records = self._sort_line_records(line_records)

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
            "nombre_auto": l.nombre_auto.name if l.nombre_auto else "",
            "color_auto": l.color_auto or "",
            "quantity": _num(l.quantity, 2),
            "cost_per_hour": _money(l.cost_per_hour),
            "hours": _num(l.hours, 2),
            "subtotal_customer": _money(l.subtotal_customer),
            "payout": _money(l.payout),
            "paid_date": self._format_local_datetime(l.paid_date),
        } for l in line_records]

        # Etiqueta de periodo para el reporte
        date_from_txt = fields.Date.to_string(self.date_from) if self.date_from else ""
        date_to_txt = fields.Date.to_string(self.date_to) if self.date_to else ""
        period_label = f"{date_from_txt} → {date_to_txt}".strip()

        # Interruptor: mostrar Costo/Hr, Pago Mecánico y Total a Pagar en el PDF.
        # Se calcula siempre; solo se oculta. Para volver a mostrarlo, en Ajustes >
        # Técnico > Parámetros del sistema poner crm_commission.pdf_show_mechanic_pay = True
        show_param = self.env['ir.config_parameter'].sudo().get_param(
            'crm_commission.pdf_show_mechanic_pay', 'False')
        show_mechanic_pay = str(show_param).strip().lower() in ('1', 'true', 'yes', 'si', 'sí')

        data = {
            "show_mechanic_pay": show_mechanic_pay,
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
            "lines": lines,
        }
        return self.env.ref('crm_commission.action_mechanic_commission_report').report_action(self, data=data)

    def _local_day_bounds_utc(self):
        """Convierte el rango aplicado [applied_date_from, applied_date_to] (fechas locales del usuario) a
        límites datetime en UTC.

        sale.order.date_order es Datetime y se guarda en UTC. Comparar ese campo
        contra una fecha suelta ('2026-08-20') equivale a '2026-08-20 00:00:00',
        por lo que las órdenes confirmadas ese mismo día quedaban fuera del
        reporte. Aquí se toma el día completo en la zona horaria del usuario.
        """
        self.ensure_one()
        tz_name = self.env.user.tz or self.env.context.get('tz') or 'UTC'
        try:
            user_tz = pytz.timezone(tz_name)
        except Exception:
            user_tz = pytz.UTC

        start_local = datetime.combine(self.applied_date_from, time.min)
        end_local = datetime.combine(self.applied_date_to, time.max)  # 23:59:59.999999
        start_utc = user_tz.localize(start_local).astimezone(pytz.UTC).replace(tzinfo=None)
        end_utc = user_tz.localize(end_local).astimezone(pytz.UTC).replace(tzinfo=None)
        return fields.Datetime.to_string(start_utc), fields.Datetime.to_string(end_utc)

    def _order_local_date(self, order):
        """Fecha (local del usuario) en la que se confirmó/registró la orden.

        Se usa para invoice_date/month/year de la entry, de modo que coincida con
        el día que ve el usuario y con el rango del reporte.
        """
        self.ensure_one()
        if order and order.date_order:
            return fields.Datetime.context_timestamp(self, order.date_order).date()
        return fields.Date.context_today(self)

    # Mover un filtro NO recalcula nada (ni siquiera al abrir el reporte): la
    # consulta solo se hace al pulsar "Aplicar filtros" (action_apply_filters).

    def _onchange_build_lines(self):
        """Aplica los filtros de pantalla y reconstruye las líneas.

        Se conserva el nombre porque otros modelos lo llaman tras crear el wizard
        (mechanic.commission.entry y sale.order) para regenerar comisiones.
        """
        self._copy_filters_to_applied()
        self._build_lines()

    # ÚNICO lugar que construye line_ids (blindado y por registro).
    # Usa SIEMPRE los filtros aplicados, no lo que esté elegido en pantalla.
    def _build_lines(self):
        for w in self:
            lines_cmds = []
            emp_sel = w.applied_employee_selection
            applied_employee = w._get_applied_employee()

            if not (w.applied_date_from and w.applied_date_to and emp_sel):
                w.line_ids = [(5, 0, 0)]
                continue

            # Rango como fechas (para comparar contra entry.invoice_date, que es Date)
            date_start = fields.Date.to_string(w.applied_date_from)
            date_end = fields.Date.to_string(w.applied_date_to)

            # Rango completo del día local convertido a UTC (date_order es Datetime UTC)
            dt_start, dt_end = w._local_day_bounds_utc()

            # PEDIDOS DE VENTA CONFIRMADOS (state = 'sale'), dentro del rango
            orders = w.env['sale.order'].search([
                ('state', '=', 'sale'),  # solo pedidos confirmados/publicados
                ('date_order', '>=', dt_start),
                ('date_order', '<=', dt_end),
            ])

            # LÍNEAS DE SERVICIO DE LOS mecánicos seleccionados
            # Nota: exclude_from_totals es un campo del módulo externo 'repairshop_automobile'
            # Usamos try-except para evitar errores si el campo no existe en el modelo
            
            # Determinar qué mecánicos incluir
            if emp_sel == 'all':
                # Obtener todos los empleados con trabajo de mecánico
                Employee = w.env['hr.employee']
                target_mechanics = Employee.search([
                    ('active', '=', True),
                    ('department_id.name', 'ilike', 'Mecánicos')
                ])
            else:
                # Solo el mecánico seleccionado
                target_mechanics = applied_employee
            
            if not target_mechanics:
                w.line_ids = [(5, 0, 0)]
                continue
                
            order_lines = orders.mapped('order_line').filtered(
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
                payout = cph * hrs

                porcentaje = getattr(tmpl, 'porcentaje_comision_mecanico', 0.0) or 0.0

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

                # Fecha local (no UTC): si la orden se confirmó por la tarde, la fecha
                # UTC podía caer al día siguiente y la comisión salía en otro día.
                order_date = w._order_local_date(line.order_id)
                month_text = str(order_date.month).zfill(2)
                year_text = str(order_date.year)

                vals_base = {
                    'company_id': w.env.company.id,
                    'employee_id': line.mechanic_id.id,  # El mecánico real de la línea
                    'invoice_id': False,  # No hay factura aún
                    'invoice_line_id': False,  # No hay línea de factura
                    'order_id': line.order_id.id,
                    'order_line_id': line.id,
                    'invoice_name': f'{line.order_id.name or ""} - {line.order_id.partner_id.display_name}',
                    'invoice_date': order_date,
                    'product_id': line.product_id.id,
                    'product_name': line.product_id.display_name,
                    'quantity': qty,
                    'hours': hrs,
                    'subtotal_customer': line.price_subtotal,
                    'payout': payout,
                    'cost_per_hour': cph,
                    'porcentaje_comision': porcentaje,
                    'currency_id': line.currency_id.id or w.env.company.currency_id.id,
                    'car_id': car_id,
                    'marca_auto': marca_auto,
                    'nombre_auto': nombre_auto.id if nombre_auto else False,
                    'color_auto': color_auto,
                    'month': month_text,
                    'year': year_text,
                }

                # 🔥 Buscar solo por línea, no por empleado
                entry = Entry.search([
                    ('order_line_id', '=', line.id)
                ], limit=1)
                # Si aún no hay mecánico, NO crear entry
                if not line.mechanic_id:
                    continue
                vals_base['employee_id'] = line.mechanic_id.id
                if entry:
                    entry.write(vals_base)
                else:
                    entry = Entry.create(vals_base)

                entries_to_keep |= entry

            # Elimina entradas de comisión que provengan de líneas de factura (legacy)
            # Solo deben existir entradas ligadas a order_line_id, no a invoice_line_id
            cleanup_domain = [
                ('invoice_line_id', '!=', False),
                ('order_line_id', '=', False),
                ('invoice_date', '>=', date_start),
                ('invoice_date', '<=', date_end),
            ]
            if emp_sel != 'all' and applied_employee:
                cleanup_domain.append(('employee_id', '=', applied_employee.id))
            else:
                # Para "todos", limpiar solo mecánicos válidos
                if target_mechanics:
                    cleanup_domain.append(('employee_id', 'in', target_mechanics.ids))
                    
            obsolete_invoice_entries = Entry.search(cleanup_domain)
            if obsolete_invoice_entries:
                obsolete_invoice_entries.unlink()
                
            # Limpieza: elimina entradas del rango que ya no aplican (p.ej., factura cancelada)
            if entries_to_keep:
                cleanup_domain2 = [
                    ('invoice_date', '>=', date_start),
                    ('invoice_date', '<=', date_end),
                    ('id', 'not in', entries_to_keep.ids),
                ]
                if emp_sel != 'all' and applied_employee:
                    cleanup_domain2.append(('employee_id', '=', applied_employee.id))
                else:
                    # Para "todos", limpiar solo mecánicos válidos  
                    if target_mechanics:
                        cleanup_domain2.append(('employee_id', 'in', target_mechanics.ids))
                        
                obsolete = Entry.search(cleanup_domain2)
                if obsolete:
                    obsolete.unlink()

            # Construir comandos (aplicando filtro si corresponde)
            lines_cmds = [
                    (0, 0, {
                        'commission_entry_id': e.id,
                    })
                    # Orden por defecto: número de cotización/orden ascendente
                    for e in entries_to_keep.sorted(
                        lambda r: (w._natural_key(r.order_id.name), r.id)
                    ) if e.payout and e.payout > 0
                ]

            if w.applied_paid_filter == 'paid':
                lines_cmds = [cmd for cmd in lines_cmds if cmd and cmd[2] and
                              w.env['mechanic.commission.entry'].browse(cmd[2]['commission_entry_id']).is_paid]
            elif w.applied_paid_filter == 'unpaid':
                lines_cmds = [cmd for cmd in lines_cmds if cmd and cmd[2] and
                              not w.env['mechanic.commission.entry'].browse(cmd[2]['commission_entry_id']).is_paid]

            w.line_ids = [(5, 0, 0)] + lines_cmds

            # La tabla se vuelve a abrir en el orden en que se crean las líneas
            # (el clic en un encabezado no sobrevive a "Aplicar filtros"), pero
            # sort_field sí se conserva y es lo que usa el PDF. Si el usuario había
            # ordenado por otra columna, se crean en ese orden para que pantalla
            # y PDF coincidan.
            ordered = w._sort_line_records(w.line_ids)
            if ordered.ids != w.line_ids.ids:
                w.line_ids = [(5, 0, 0)] + [
                    (0, 0, {'commission_entry_id': l.commission_entry_id.id}) for l in ordered
                ]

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

    # store=True para que la columna se pueda ordenar (clic en el encabezado);
    # Odoo solo permite ordenar por columnas de campos almacenados.
    order_id = fields.Many2one('sale.order', string='Cotización/Orden', related='commission_entry_id.order_id',
                               readonly=True, store=True)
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
    marca_auto = fields.Selection(
        string='Marca',
        related='commission_entry_id.marca_auto',
        readonly=True
    )
    nombre_auto = fields.Many2one(
        'car.model',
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
                    entry.write({
                        'is_paid': False,
                        'paid_date': False,
                        'paid_by': False,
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
        self.entry_ids.write(vals)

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
