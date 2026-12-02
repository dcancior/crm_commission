# -*- coding: utf-8 -*-
# ╔══════════════════════════════════════════════════════════════════╗
# ║  DCR INFORMATIC SERVICES SAS DE CV                               ║
# ║  Web: https://www.dcrsoluciones.com                              ║
# ║  Contacto: info@dcrsoluciones.com                                ║
# ║                                                                  ║
# ║  Este módulo está bajo licencia (LGPLv3).                        ║
# ║  Licencia completa: https://www.gnu.org/licenses/lgpl-3.0.html   ║
# ╚══════════════════════════════════════════════════════════════════╝
"""Ajustes de comisiones fuera de Ajustes generales de Odoo.

res.config.settings solo deja guardar a administradores
(``execute()`` exige ``env.is_admin()``), y a los clientes no se les da ese
acceso. Esta pantalla expone los mismos ajustes en el menú Mecánicos →
Configuración para los usuarios del grupo
``crm_commission.group_commission_settings``, y escribe en la compañía y en
los grupos con sudo() solo después de comprobar ese grupo.
"""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

# Campo booleano de esta pantalla -> grupo que activa para los usuarios internos.
_GROUP_FIELDS = {
    'group_mechanic_commission_view': 'crm_commission.group_mechanic_commission_view',
    'group_commission_view': 'crm_commission.group_commission_view',
}

_COMPANY_FIELDS = (
    'mechanic_commission_trigger',
    'mechanic_commission_calc_method',
    'mechanic_commission_default_percent',
)


class CrmCommissionSettings(models.TransientModel):
    _name = 'crm.commission.settings'
    _description = 'Ajustes de comisiones'

    company_id = fields.Many2one(
        'res.company', string='Compañía', required=True, readonly=True,
        default=lambda self: self.env.company,
    )

    mechanic_commission_trigger = fields.Selection(
        selection=lambda self: self.env['res.company']._fields[
            'mechanic_commission_trigger'].selection,
        string='Momento de pago de comisión (mecánico)',
        required=True,
    )
    mechanic_commission_calc_method = fields.Selection(
        selection=lambda self: self.env['res.company']._fields[
            'mechanic_commission_calc_method'].selection,
        string='Cálculo de comisión (mecánico)',
        required=True,
    )
    mechanic_commission_default_percent = fields.Float(
        string='Porcentaje mecánico general (%)', digits=(16, 2),
    )
    mechanic_commission_calc_method_since = fields.Date(
        string='Método vigente desde', readonly=True,
    )

    group_mechanic_commission_view = fields.Boolean(
        string='Comisiones Mecánicos',
        help='Muestra el menú y reporte de Comisiones de Mecánicos a los usuarios internos.',
    )
    group_commission_view = fields.Boolean(
        string='Comisiones de Ventas',
        help='Muestra el menú y reporte de Comisiones de Ventas a los usuarios internos.',
    )

    def _check_settings_access(self):
        if not self.env.user.has_group('crm_commission.group_commission_settings'):
            raise AccessError(_(
                "No tienes permiso para modificar los ajustes de comisiones. "
                "Pide al administrador el permiso 'Administrar ajustes de comisiones'."))

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        company = self.env.company.sudo()
        for fname in _COMPANY_FIELDS + ('mechanic_commission_calc_method_since',):
            if fname in fields_list:
                res[fname] = company[fname]
        user_group = self.env.ref('base.group_user').sudo()
        for fname, xmlid in _GROUP_FIELDS.items():
            if fname in fields_list:
                res[fname] = self.env.ref(xmlid) in user_group.implied_ids
        return res

    def action_save(self):
        self._check_settings_access()
        self.ensure_one()

        company = self.company_id.sudo()
        vals = {f: self[f] for f in _COMPANY_FIELDS if company[f] != self[f]}
        if vals:
            # res.company.write estampa la fecha si cambia el método.
            company.write(vals)

        user_group = self.env.ref('base.group_user').sudo()
        groups_changed = False
        # La visibilidad de menús la decide solo el administrador de Odoo;
        # el cliente configura el resto.
        group_fields = _GROUP_FIELDS if self.env.user.has_group('base.group_system') else {}
        for fname, xmlid in group_fields.items():
            group = self.env.ref(xmlid).sudo()
            active = group in user_group.implied_ids
            if self[fname] and not active:
                user_group._apply_group(group)
                groups_changed = True
            elif not self[fname] and active:
                user_group._remove_group(group)
                groups_changed = True

        if groups_changed:
            # Los menús dependen de los grupos: recargar para que se vean al momento.
            return {'type': 'ir.actions.client', 'tag': 'reload'}
        # Reabre la pantalla con los valores ya guardados (p. ej. "vigente desde").
        action = self.env['ir.actions.act_window']._for_xml_id(
            'crm_commission.action_crm_commission_settings')
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'message': _('Ajustes de comisiones guardados.'),
                'next': action,
            },
        }
