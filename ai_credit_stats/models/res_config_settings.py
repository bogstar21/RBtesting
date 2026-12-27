from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    ai_initial_credits = fields.Float(
        string="Créditos iniciales / Presupuesto",
        default=100.0,
        config_parameter="ai_credit_stats.initial_credits",
    )
    ai_warn_enabled = fields.Boolean(
        string="Avisar cuando el saldo sea bajo",
        default=True,
        config_parameter="ai_credit_stats.warn_enabled",
    )
    ai_warn_threshold = fields.Float(
        string="Umbral de alerta (créditos restantes)",
        default=15.0,
        config_parameter="ai_credit_stats.warn_threshold",
    )
    ai_warn_email = fields.Char(
        string="Correo de aviso (ej. IT / Contabilidad)",
        config_parameter="ai_credit_stats.warn_email",
    )
