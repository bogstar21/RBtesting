# -*- coding: utf-8 -*-
"""Test environments (remote Odoo instances), plus a one-click refresh of live Runbot builds."""
import json
import logging
import re
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urlparse

from odoo import api, fields, models

from .rpc_client import connect_and_authenticate

_logger = logging.getLogger(__name__)

# The public Runbot front page (server-rendered, no login). The second URL is a fallback.
RUNBOT_PAGE_URLS = (
    "https://runbot.odoo.com/runbot/r-d-1?category=1&filter_mode=sticky",
    "https://runbot.odoo.com/",
)
MAX_PAGE_BYTES = 8 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (compatible; OdooRunbotTestRunner/1.0)"


def _clean_url(url):
    """'abc.runbot1.odoo.com/odoo' -> 'https://abc.runbot1.odoo.com' (scheme + host only)."""
    url = (url or "").strip()
    if not url:
        return url
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else url


# ----------------------------------------------------------------------------------------
# Reading the Runbot front page
# ----------------------------------------------------------------------------------------
class _RunbotPageParser(HTMLParser):
    """Collects, per version row ("bundle"), the build buttons shown on the Runbot front page.

    Each button is a <build-options-dropdown data-...> element carrying the build's state, the
    databases it has ("all", "base"), its name (data-dest) and its host (data-host). The button's
    label ("Community Run" / "Enterprise Run") sits in the <a class="slot_name"> just before it.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.bundles = []
        self._current = None
        self._in_slot = False
        self._slot_text = []
        self._slot_name = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a":
            href = a.get("href") or ""
            title = a.get("title") or ""
            if href.startswith("/runbot/bundle/") and title.startswith("View Bundle "):
                self._current = {"name": title[len("View Bundle "):].strip(), "builds": []}
                self.bundles.append(self._current)
            elif "slot_name" in (a.get("class") or "").split():
                self._in_slot = True
                self._slot_text = []
        elif tag == "build-options-dropdown" and self._current is not None:
            self._current["builds"].append({
                "slot": self._slot_name,
                "global_result": a.get("data-global_result"),
                "local_state": a.get("data-local_state"),
                "databases": a.get("data-databases"),
                "dest": a.get("data-dest"),
                "host": a.get("data-host"),
            })

    def handle_data(self, data):
        if self._in_slot:
            self._slot_text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._in_slot:
            self._slot_name = " ".join("".join(self._slot_text).split())
            self._in_slot = False


def _edition_of(slot_name):
    slot = (slot_name or "").lower()
    if slot.startswith("enterprise"):
        return "Enterprise"
    if slot.startswith("community"):
        return "Community"
    return None


def parse_runbot_builds(html):
    """Return the newest live, usable build per (version, edition) found in the page.

    Usable = the Odoo instance is still running (local_state), tests did not fail
    (global_result ok) and the "all" database exists (all modules installed).
    Batches are listed newest first, so the first match per version/edition wins.
    """
    parser = _RunbotPageParser()
    parser.feed(html)
    parser.close()
    result = []
    for position, bundle in enumerate(parser.bundles):
        taken = set()
        for build in bundle["builds"]:
            edition = _edition_of(build["slot"])
            if not edition or edition in taken:
                continue
            if build["local_state"] != "running" or build["global_result"] != "ok":
                continue
            try:
                databases = json.loads(build["databases"] or "[]")
            except ValueError:
                continue
            if "all" not in databases:
                continue
            dest, host = build["dest"] or "", build["host"] or ""
            # Strict shape checks: this text ends up in a URL our server will call.
            if not re.fullmatch(r"\d+-[\w.\-]+", dest) or not re.fullmatch(r"runbot\d+\.odoo\.com", host):
                continue
            taken.add(edition)
            result.append({
                "name": f"Runbot {bundle['name']} ({edition})",
                "version": bundle["name"],
                "edition": edition,
                "url": f"https://{dest}-all.{host}",
                "db": f"{dest}-all",
                "login": "admin",
                "api_key": "admin",
                "sequence": position * 10 + (0 if edition == "Enterprise" else 1),
            })
    return result


def fetch_runbot_builds(timeout=20):
    """Download the Runbot front page once and parse it. Raises on network errors."""
    last_error = None
    for url in RUNBOT_PAGE_URLS:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                html = response.read(MAX_PAGE_BYTES).decode("utf-8", errors="ignore")
        except Exception as exc:  # try the next URL
            last_error = exc
            continue
        builds = parse_runbot_builds(html)
        if builds:
            return builds
    if last_error:
        raise last_error
    return []


# ----------------------------------------------------------------------------------------
# Model
# ----------------------------------------------------------------------------------------
class RunbotTarget(models.Model):
    _name = "runbot.target"
    _description = "Test Environment"
    _order = "is_default desc, sequence, name, id"

    name = fields.Char(string="Name", required=True, help="e.g. 'Odoo 18 Runbot'")
    sequence = fields.Integer(default=100)
    version = fields.Char(string="Version", help="e.g. 18.0, 19.0, saas-19.4, master")
    auto_synced = fields.Boolean(
        string="From Runbot",
        default=False,
        readonly=True,
        help="Created by 'Update builds from Runbot'. Its address is refreshed every time you click that button.",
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

    # ------------------------------------------------------------------
    # Update builds from Runbot (only when a user clicks; never scheduled)
    # ------------------------------------------------------------------
    @api.model
    def _sync_runbot_records(self):
        """Create or refresh one environment per live (version, edition). Returns a summary dict."""
        builds = fetch_runbot_builds()
        targets = self.sudo().with_context(active_test=False)
        created = updated = archived = 0
        seen = set()
        for build in builds:
            seen.add(build["name"])
            existing = targets.search(
                [("auto_synced", "=", True), ("name", "=", build["name"])], limit=1)
            if existing:
                # Only refresh where the build lives. Keep any password an admin changed,
                # and leave environments they archived alone.
                existing.write({
                    "version": build["version"], "url": build["url"],
                    "db": build["db"], "sequence": build["sequence"],
                })
                updated += 1
            else:
                targets.create({
                    "name": build["name"], "version": build["version"], "url": build["url"],
                    "db": build["db"], "login": build["login"], "api_key": build["api_key"],
                    "sequence": build["sequence"], "auto_synced": True,
                })
                created += 1
        if builds:
            # Builds that disappeared from Runbot are dead links: archive them (never the default).
            stale = targets.search([
                ("auto_synced", "=", True), ("active", "=", True),
                ("is_default", "=", False), ("name", "not in", list(seen)),
            ])
            archived = len(stale)
            stale.write({"active": False})
        return {"found": len(builds), "created": created, "updated": updated, "archived": archived}

    def action_sync_from_runbot(self):
        """Button: look at the Runbot front page once and refresh the live builds."""
        try:
            result = self._sync_runbot_records()
            if result["found"]:
                msg = (f"Found {result['found']} live Runbot builds: {result['created']} new, "
                       f"{result['updated']} refreshed")
                if result["archived"]:
                    msg += f", {result['archived']} expired archived"
                msg += ". Use 'Check connection' to try one."
                notif_type = "success"
            else:
                msg = ("No live builds found on the Runbot page. Its layout may have changed, "
                       "or it is temporarily unreachable.")
                notif_type = "warning"
        except Exception as exc:
            _logger.warning("Runbot update failed: %s", exc)
            msg = f"Could not read the Runbot page: {exc}"
            notif_type = "danger"
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Runbot builds",
                "message": msg,
                "type": notif_type,
                "sticky": notif_type != "success",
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
