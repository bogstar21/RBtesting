from odoo import api, fields, models


class AiCreditUsage(models.Model):
    _name = "ai.credit.usage"
    _description = "Registro de consumo de créditos de IA"
    _order = "date desc, id desc"

    date = fields.Datetime(
        string="Fecha",
        default=fields.Datetime.now,
        required=True,
    )
    user_id = fields.Many2one(
        "res.users",
        string="Usuario",
        default=lambda self: self.env.user,
        required=True,
    )
    cost_id = fields.Many2one(
        "ai.credit.cost",
        string="Funcionalidad",
        required=True,
    )
    quantity = fields.Integer(string="Ejecuciones", default=1, required=True)
    credits_used = fields.Float(
        string="Créditos consumidos",
        digits=(12, 2),
        compute="_compute_credits_used",
        store=True,
        readonly=False,
    )
    note = fields.Char(string="Nota / Registro relacionado")

    @api.depends("cost_id.estimated_cost", "quantity")
    def _compute_credits_used(self):
        for rec in self:
            unit = rec.cost_id.estimated_cost if rec.cost_id else 0.0
            rec.credits_used = round(unit * (rec.quantity or 0), 2)

    @api.model
    def get_systray_stats(self):
        """Devuelve el resumen en vivo para el widget del systray."""
        params = self.env["ir.config_parameter"].sudo()
        total_budget = float(params.get_param("ai_credit_stats.initial_credits", 100.0))
        warn_enabled = params.get_param("ai_credit_stats.warn_enabled", "True") == "True"
        warn_threshold = float(params.get_param("ai_credit_stats.warn_threshold", 15.0))

        all_usage = self.sudo().search([])
        total_used = round(sum(all_usage.mapped("credits_used")), 2)
        remaining = round(total_budget - total_used, 2)
        percent_used = round((total_used / total_budget * 100), 1) if total_budget > 0 else 0.0

        recent = []
        for rec in all_usage[:5]:
            recent.append({
                "id": rec.id,
                "feature": rec.cost_id.name,
                "user": rec.user_id.name,
                "credits": round(rec.credits_used, 2),
            })

        costs = [
            {"id": c.id, "name": c.name, "cost": c.estimated_cost}
            for c in self.env["ai.credit.cost"].search([], order="estimated_cost asc")
        ]

        return {
            "budget": total_budget,
            "used": total_used,
            "remaining": remaining,
            "percent_used": min(percent_used, 100.0),
            "is_low": warn_enabled and remaining <= warn_threshold,
            "threshold": warn_threshold,
            "recent": recent,
            "costs": costs,
        }

    @api.model
    def quick_log_usage(self, cost_id):
        """Permite registrar un consumo rápido de 1 ejecución desde el systray."""
        self.create({
            "cost_id": int(cost_id),
            "quantity": 1,
            "user_id": self.env.user.id,
        })
        return self.get_systray_stats()
