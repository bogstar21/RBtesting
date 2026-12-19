# -*- coding: utf-8 -*-
"""Reusable target Odoo/Runbot presets so credentials don't need to be re-entered per task."""
from odoo import api, fields, models

from .rpc_client import connect_and_authenticate


class RunbotTarget(models.Model):
    _name = "runbot.target"
    _description = "Runbot / Remote Odoo Target"
    _order = "is_default desc, name, id"

    name = fields.Char(string="Name", required=True)
    active = fields.Boolean(default=True)
    is_default = fields.Boolean(
        string="Default Target",
        default=False,
        help="Automatically selected on tasks that don't specify their own target.",
    )
    url = fields.Char(
        string="Odoo / Runbot URL",
        required=True,
        help="Base URL, e.g. https://12345-18-0-all.runbot.odoo.com or https://my-runbot.up.railway.app",
    )
    db = fields.Char(string="Database", required=True)
    login = fields.Char(string="Login", required=True, default="admin")
    api_key = fields.Char(
        string="API Key / Password",
        required=True,
        copy=False,
        groups="project.group_project_manager",
    )
    allow_private_hosts = fields.Boolean(
        string="Allow Private / Local Hosts",
        default=False,
        help="Allow connecting to 127.0.0.1 / private RFC1918 addresses for this target.",
    )
    last_tested_at = fields.Datetime(string="Last Tested", readonly=True, copy=False)
    last_test_status = fields.Char(string="Last Test Result", readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        default_rec = records.filtered("is_default")[:1]
        if default_rec:
            self._clear_other_defaults(default_rec.id)
        return records

    def write(self, vals):
        res = super().write(vals)
        if vals.get("is_default"):
            self._clear_other_defaults(self[:1].id)
        return res

    def _clear_other_defaults(self, keep_id):
        others = self.sudo().search([("id", "!=", keep_id), ("is_default", "=", True)])
        if others:
            others.write({"is_default": False})

    @api.model
    def get_default_target(self):
        return self.search([("is_default", "=", True)], limit=1) or self.search([], limit=1)

    def action_test_connection(self):
        self.ensure_one()
        rec = self.sudo()
        allow_global = self.env["ir.config_parameter"].sudo().get_param(
            "runbot_test_runner.allow_private_hosts"
        ) in ("1", "True", "true")
        allow_private = bool(rec.allow_private_hosts or allow_global)
        try:
            client, uid = connect_and_authenticate(
                rec.url, rec.db, rec.login, rec.api_key,
                allow_private=allow_private, timeout=20,
            )
            msg = f"Connected via {client.name} (uid={uid})."
            rec.write({"last_tested_at": fields.Datetime.now(), "last_test_status": msg})
            notif_type = "success"
        except Exception as exc:
            msg = str(exc)
            rec.write({"last_tested_at": fields.Datetime.now(), "last_test_status": f"Error: {msg}"})
            notif_type = "danger"
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": f"Target: {self.name}",
                "message": msg,
                "type": notif_type,
                "sticky": notif_type == "danger",
            },
        }
