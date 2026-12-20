# -*- coding: utf-8 -*-
"""Reusable target Odoo/Runbot presets so credentials don't need to be re-entered per task."""
import re
from urllib.parse import urlparse

from odoo import api, fields, models

from .rpc_client import connect_and_authenticate


def _clean_url(url):
    """'abc.runbot1.odoo.com/odoo' -> 'https://abc.runbot1.odoo.com' (scheme + host only)."""
    url = (url or "").strip()
    if not url:
        return url
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else url


class RunbotTarget(models.Model):
    _name = "runbot.target"
    _description = "Test Environment"
    _order = "is_default desc, name, id"

    name = fields.Char(string="Name", required=True, help="e.g. 'Odoo 18 Runbot'")
    active = fields.Boolean(default=True)
    is_default = fields.Boolean(
        string="Use by default",
        default=False,
        help="Tasks use this test environment unless you pick another one.",
    )
    url = fields.Char(
        string="Website address",
        required=True,
        help="Address of the Odoo instance, e.g. https://12345-18-0-all.runbot237.odoo.com "
             "(anything after .com is removed automatically).",
    )
    db = fields.Char(
        string="Database name",
        required=True,
        help="On a Runbot build this is the first part of the address, e.g. 12345-18-0-all.",
    )
    login = fields.Char(string="Login", required=True, default="admin")
    api_key = fields.Char(
        string="Password",
        required=True,
        copy=False,
        groups="project.group_project_manager",
        help="On a Runbot build this is usually 'admin'. An API key also works on normal instances.",
    )
    allow_private_hosts = fields.Boolean(
        string="Allow private network address",
        default=False,
        help="Advanced: only tick this if the test environment is on your own private network "
             "(localhost or an internal server). Leave unticked for Runbot.",
    )
    last_tested_at = fields.Datetime(string="Last checked", readonly=True, copy=False)
    last_test_status = fields.Char(string="Last check result", readonly=True, copy=False)

    @api.onchange("url")
    def _onchange_url_fill_db(self):
        for rec in self:
            if rec.url:
                rec.url = _clean_url(rec.url)
                host = urlparse(rec.url).hostname or ""
                if not rec.db and re.match(r"^[\w-]+\.runbot\d*\.odoo\.com$", host):
                    rec.db = host.split(".")[0]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("url"):
                vals["url"] = _clean_url(vals["url"])
        records = super().create(vals_list)
        default_rec = records.filtered("is_default")[:1]
        if default_rec:
            self._clear_other_defaults(default_rec.id)
        return records

    def write(self, vals):
        if vals.get("url"):
            vals = dict(vals, url=_clean_url(vals["url"]))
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
            msg = f"Connection OK: logged in as {rec.login} (database {rec.db})."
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
                "title": f"Test environment: {self.name}",
                "message": msg,
                "type": notif_type,
                "sticky": notif_type == "danger",
            },
        }
