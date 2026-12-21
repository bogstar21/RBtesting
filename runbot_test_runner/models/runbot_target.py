# -*- coding: utf-8 -*-
"""Reusable target Odoo/Runbot presets so credentials don't need to be re-entered per task."""
import logging
import re
import urllib.request
from urllib.parse import urlparse

from odoo import api, fields, models

from .rpc_client import connect_and_authenticate

_logger = logging.getLogger(__name__)

RUNBOT_URL = "https://runbot.odoo.com"
# Matches links like: https://136979578-18-0-all.runbot237.odoo.com
BUILD_URL_RE = re.compile(
    r"https?://(\d+-([a-zA-Z0-9\-]+?)-(all|base))\.runbot\d+\.odoo\.com"
)


def _clean_url(url):
    """'abc.runbot1.odoo.com/odoo' -> 'https://abc.runbot1.odoo.com' (scheme + host only)."""
    url = (url or "").strip()
    if not url:
        return url
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else url


def fetch_latest_runbot_builds(timeout=15):
    """Scrape runbot.odoo.com and return the latest build per (version, edition)."""
    req = urllib.request.Request(
        RUNBOT_URL,
        headers={"User-Agent": "Odoo-Runbot-Test-Runner/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

    latest = {}
    for match in BUILD_URL_RE.finditer(html):
        db_name, raw_ver, suffix = match.group(1), match.group(2), match.group(3)
        full_url = _clean_url(match.group(0))
        edition = "Enterprise" if suffix == "all" else "Community"
        version = raw_ver.replace("-", ".")  # "18-0" -> "18.0", "saas-19-4" -> "saas.19.4"
        key = (version, edition)
        # First match on the page for a branch is the newest build (left-most column)
        if key not in latest:
            latest[key] = {
                "name": f"Runbot {version} ({edition})",
                "version": version,
                "url": full_url,
                "db": db_name,
                "login": "admin",
                "api_key": "admin",
            }
    return list(latest.values())


class RunbotTarget(models.Model):
    _name = "runbot.target"
    _description = "Test Environment"
    _order = "is_default desc, version desc, name, id"

    name = fields.Char(string="Name", required=True, help="e.g. 'Odoo 18 Runbot'")
    version = fields.Char(string="Version", help="e.g. 18.0, 19.0, saas.19.4")
    auto_synced = fields.Boolean(
        string="Auto-synced from Runbot",
        default=False,
        help="Automatically updated by the scheduled Runbot sync.",
    )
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

    @api.model
    def _cron_sync_from_runbot(self):
        """Scheduled job: keep auto-synced Runbot targets pointing at fresh builds."""
        try:
            self.sudo()._sync_runbot_records()
        except Exception as exc:
            _logger.warning("Runbot auto-sync failed: %s", exc)

    def _sync_runbot_records(self):
        builds = fetch_latest_runbot_builds()
        created = updated = 0
        for b in builds:
            existing = self.sudo().search([
                ("auto_synced", "=", True),
                ("name", "=", b["name"]),
            ], limit=1)
            vals = {
                "name": b["name"],
                "version": b["version"],
                "url": b["url"],
                "db": b["db"],
                "login": b["login"],
                "api_key": b["api_key"],
                "auto_synced": True,
                "active": True,
            }
            if existing:
                existing.write(vals)
                updated += 1
            else:
                self.sudo().create(vals)
                created += 1
        return created, updated

    def action_sync_from_runbot(self):
        """Manual button action to refresh Runbot builds immediately."""
        try:
            created, updated = self._sync_runbot_records()
            msg = f"Synced Runbot builds: {created} created, {updated} updated."
            notif_type = "success"
        except Exception as exc:
            msg = f"Runbot sync failed: {exc}"
            notif_type = "danger"
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Runbot Sync",
                "message": msg,
                "type": notif_type,
                "sticky": notif_type == "danger",
            },
        }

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
