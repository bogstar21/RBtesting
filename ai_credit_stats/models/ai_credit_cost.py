from odoo import fields, models


class AiCreditCost(models.Model):
    _name = "ai.credit.cost"
    _description = "Tabla de costes estimados por acción de IA"
    _order = "estimated_cost asc, name asc"

    name = fields.Char(string="Acción / Funcionalidad", required=True)
    code = fields.Char(string="Código interno", required=True)
    example_prompt = fields.Char(string="Ejemplo de prompt")
    estimated_cost = fields.Float(
        string="Coste estimado (créditos)",
        digits=(12, 2),
        required=True,
        default=0.04,
    )
    active = fields.Boolean(default=True)
