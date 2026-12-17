# -*- coding: utf-8 -*-
"""Runbot Test Runner: execute a JSON scenario against a remote Odoo (Runbot)
via XML-RPC, from the Odoo server itself, and log the outcome on the task.

Compatible with Odoo 17 / 18 / 19 (uses only stdlib xmlrpc, no extra pip deps).
"""
import http.cookiejar
import ipaddress
import json
import logging
import re
import socket
import time
import traceback
import urllib.error
import urllib.request
import xmlrpc.client
from urllib.parse import urlparse

from markupsafe import Markup

from odoo import fields, models

_logger = logging.getLogger(__name__)

# Matches a WHOLE string like "$ref:wh_main.id" (also "$ref:search_1.result").
REF_RE = re.compile(r"^\$ref:([A-Za-z0-9_\-]+)\.([A-Za-z0-9_]+)$")
RPC_TIMEOUT = 120          # seconds, per RPC call
MAX_TRACE_CHARS = 6000     # cap on a single traceback written to the log
# Some Runbot hosts sit behind a firewall that blocks the default "Python-xmlrpc" agent (403).
USER_AGENT = "Mozilla/5.0 (compatible; OdooRunbotRunner/1.0; +https://www.odoo.com)"


class ScenarioError(Exception):
    """Readable, expected error (bad JSON structure, missing ref, ...)."""


# --------------------------------------------------------------------------
# XML-RPC transports with a timeout (ServerProxy has none by default)
# --------------------------------------------------------------------------
class _TimeoutTransport(xmlrpc.client.Transport):
    user_agent = USER_AGENT

    def __init__(self, timeout, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class _TimeoutSafeTransport(xmlrpc.client.SafeTransport):
    user_agent = USER_AGENT

    def __init__(self, timeout, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


def _proxy(base_url, endpoint):
    transport_cls = _TimeoutSafeTransport if base_url.startswith("https") else _TimeoutTransport
    return xmlrpc.client.ServerProxy(
        f"{base_url}/xmlrpc/2/{endpoint}",
        transport=transport_cls(RPC_TIMEOUT),
        allow_none=True,
    )


# --------------------------------------------------------------------------
# RPC clients: same interface (authenticate / execute_kw), two transports.
#  * _XmlRpcClient  : /xmlrpc/2/*  (standard external API)
#  * _WebSessionClient : /web/session/authenticate + /web/dataset/call_kw
#    (what the browser uses; fallback when a host blocks /xmlrpc, e.g. Runbot -> 403)
# --------------------------------------------------------------------------
class _XmlRpcClient:
    name = "XML-RPC"

    def __init__(self, base_url):
        self.base = base_url
        self._object = _proxy(base_url, "object")

    def authenticate(self, db, login, password):
        return _proxy(self.base, "common").authenticate(db, login, password, {})

    def execute_kw(self, db, uid, password, model, method, args, kwargs):
        return self._object.execute_kw(db, uid, password, model, method, args, kwargs)


class _WebSessionClient:
    name = "web-session JSON-RPC"

    def __init__(self, base_url):
        self.base = base_url
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def _post(self, path, params):
        url = self.base + path
        payload = json.dumps({"jsonrpc": "2.0", "method": "call", "params": params, "id": 1}).encode()
        req = urllib.request.Request(url, data=payload, headers={
            "Content-Type": "application/json", "User-Agent": USER_AGENT})
        try:
            with self._opener.open(req, timeout=RPC_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise xmlrpc.client.ProtocolError(url, e.code, str(e.reason), e.headers)
        err = data.get("error")
        if err:
            info = err.get("data") or {}
            text = info.get("debug") or info.get("message") or err.get("message") or "Unknown error"
            raise xmlrpc.client.Fault(err.get("code", 1), text)
        return data.get("result")

    def authenticate(self, db, login, password):
        try:
            res = self._post("/web/session/authenticate", {"db": db, "login": login, "password": password})
        except xmlrpc.client.Fault:
            return False  # wrong credentials / unknown db -> caller reports "Authentication failed"
        return (res or {}).get("uid") or False

    def execute_kw(self, db, uid, password, model, method, args, kwargs):
        return self._post(f"/web/dataset/call_kw/{model}/{method}", {
            "model": model, "method": method, "args": args, "kwargs": kwargs})


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _resolve(value, refs):
    """Recursively replace "$ref:<step_id>.<key>" strings using `refs`."""
    if isinstance(value, str):
        match = REF_RE.match(value)
        if not match:
            return value
        step_id, key = match.groups()
        if step_id not in refs:
            raise ScenarioError(
                f"Unresolved reference '{value}': no step with id '{step_id}' "
                f"has run yet (known ids: {', '.join(refs) or 'none'})."
            )
        if key not in refs[step_id]:
            raise ScenarioError(
                f"Unresolved reference '{value}': step '{step_id}' has no '{key}' "
                f"(available: {', '.join(refs[step_id])})."
            )
        return refs[step_id][key]
    if isinstance(value, list):
        return [_resolve(v, refs) for v in value]
    if isinstance(value, dict):
        return {k: _resolve(v, refs) for k, v in value.items()}
    return value


def _fault_summary(fault):
    """Short human message from an XML-RPC Fault (last line of Odoo traceback)."""
    text = str(fault.faultString or "").strip()
    if "Traceback" in text:
        lines = [l for l in text.splitlines() if l.strip()]
        return lines[-1] if lines else text
    return text or f"Fault code {fault.faultCode}"


def _short(obj, limit=300):
    text = json.dumps(obj, default=str, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "...(truncated)"


class ProjectTask(models.Model):
    _inherit = "project.task"

    runbot_url = fields.Char(string="Runbot URL", help="e.g. https://12345-18-0-all.runbot.odoo.com")
    runbot_db = fields.Char(string="Runbot Database")
    runbot_login = fields.Char(string="Runbot Login", default="admin")
    runbot_api_key = fields.Char(string="Runbot API Key / Password", copy=False)
    runbot_scenario_json = fields.Text(string="Scenario (JSON)")
    runbot_test_status = fields.Selection(
        [
            ("draft", "Draft"),
            ("passed", "Passed"),
            ("bug_confirmed", "Bug Confirmed"),
            ("error", "Execution Error"),
        ],
        string="Runbot Test Status",
        default="draft",
        copy=False,
    )
    runbot_execution_log = fields.Text(string="Execution Log", readonly=True, copy=False)

    # ------------------------------------------------------------------
    # Public action
    # ------------------------------------------------------------------
    def action_run_runbot_scenario(self):
        for task in self:
            task._run_runbot_scenario()
        return True

    # ------------------------------------------------------------------
    # Orchestration: always ends with a readable log + chatter message
    # ------------------------------------------------------------------
    def _run_runbot_scenario(self):
        self.ensure_one()
        log = []
        started = time.time()

        def logline(msg):
            log.append(f"[{time.strftime('%H:%M:%S')}] {msg}")

        status, summary = "error", ""
        try:
            status, summary = self._execute_scenario(logline)
        except json.JSONDecodeError as e:
            summary = f"Invalid JSON: {e}"
            logline(f"ERROR - {summary}")
        except ScenarioError as e:
            summary = str(e)
            logline(f"ERROR - {summary}")
        except xmlrpc.client.Fault as e:
            summary = f"Remote error: {_fault_summary(e)}"
            logline(f"ERROR - {summary}")
            logline(str(e.faultString)[:MAX_TRACE_CHARS])
        except xmlrpc.client.ProtocolError as e:
            summary = f"HTTP error {e.errcode} {e.errmsg} (check the Runbot URL / is the build still alive?)"
            logline(f"ERROR - {summary}")
            try:  # help diagnose who answered (e.g. a CDN/firewall vs the Odoo build itself)
                hdrs = {k.lower(): v for k, v in e.headers.items()}
                keep = {k: hdrs[k] for k in ("server", "cf-ray", "via", "content-type", "x-odoo-dbfilter") if k in hdrs}
                logline(f"    URL: {e.url}")
                logline(f"    Response headers: {keep}")
            except Exception:
                pass
        except (socket.timeout, TimeoutError):
            summary = f"Connection timed out after {RPC_TIMEOUT}s (Runbot may be sleeping or the step is too slow)."
            logline(f"ERROR - {summary}")
        except OSError as e:  # DNS, refused, SSL, reset...
            summary = f"Connection problem: {e}"
            logline(f"ERROR - {summary}")
        except Exception as e:  # last-resort: never crash the Odoo request
            _logger.exception("Runbot runner unexpected failure on task %s", self.id)
            summary = f"Unexpected error: {e}"
            logline(f"ERROR - {summary}")
            logline(traceback.format_exc()[:MAX_TRACE_CHARS])

        logline(f"Finished in {time.time() - started:.1f}s - status: {status}")
        self.write({
            "runbot_test_status": status,
            "runbot_execution_log": "\n".join(log),
        })
        label = dict(self._fields["runbot_test_status"].selection)[status]
        self.message_post(
            body=Markup("<b>Runbot test: %s</b><br/>%s") % (label, summary),
        )

    # ------------------------------------------------------------------
    # Core execution
    # ------------------------------------------------------------------
    def _check_runbot_url(self, url):
        """Basic SSRF guard: http(s) only, and no private/loopback targets
        unless ir.config_parameter 'runbot_test_runner.allow_private_hosts' = 1
        (useful when testing against a local/internal Odoo)."""
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ScenarioError("Runbot URL must start with http:// or https://")
        allow = self.env["ir.config_parameter"].sudo().get_param("runbot_test_runner.allow_private_hosts")
        if allow in ("1", "True", "true"):
            return
        for info in socket.getaddrinfo(parsed.hostname, None):
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                raise ScenarioError(
                    f"Refusing to call private/internal address ({ip}). Set system parameter "
                    "'runbot_test_runner.allow_private_hosts' to 1 if this is intended."
                )

    def _execute_scenario(self, logline):
        """Return (status, summary). Raises for anything unexpected."""
        if not (self.runbot_url and self.runbot_db and self.runbot_login and self.runbot_api_key):
            raise ScenarioError("Fill in Runbot URL, database, login and API key/password first.")
        if not self.runbot_scenario_json:
            raise ScenarioError("The scenario JSON is empty.")

        scenario = json.loads(self.runbot_scenario_json)
        steps = scenario.get("steps") if isinstance(scenario, dict) else None
        if not isinstance(steps, list) or not steps:
            raise ScenarioError('JSON must be an object with a non-empty "steps" list.')

        url = self.runbot_url.strip().rstrip("/")
        db, login, key = self.runbot_db.strip(), self.runbot_login.strip(), self.runbot_api_key
        self._check_runbot_url(url)

        # --- Authentication (the key itself is never logged) ---
        logline(f"Connecting to {url} (db={db}, login={login})")
        client = _XmlRpcClient(url)
        try:
            uid = client.authenticate(db, login, key)
        except xmlrpc.client.ProtocolError as e:
            if e.errcode not in (403, 404, 405):
                raise
            logline(f"XML-RPC endpoint refused ({e.errcode}); falling back to web-session JSON-RPC")
            client = _WebSessionClient(url)
            uid = client.authenticate(db, login, key)
        if not uid:
            raise ScenarioError("Authentication failed (uid is False): check database, login and API key/password.")
        logline(f"Authenticated via {client.name}, uid={uid}")

        refs = {}          # step_id -> {"id": 12} or {"result": [...]}
        status, summary = "draft", "No assert step found in the scenario; status left as Draft."
        last_assert_seen = False

        for index, step in enumerate(steps, start=1):
            if not isinstance(step, dict):
                raise ScenarioError(f"Step #{index} must be a JSON object.")
            step_id = step.get("id") or f"step_{index}"
            step_type = step.get("type", "action")
            if step_type not in ("action", "assert"):
                raise ScenarioError(f"Step '{step_id}': unknown type '{step_type}'.")
            model, method = step.get("model"), step.get("method")
            if not model or not method:
                raise ScenarioError(f"Step '{step_id}': both 'model' and 'method' are required.")

            # Resolve $refs up-front so a bad reference fails cleanly (even in assert steps)
            if method == "create":
                args = [_resolve(step.get("vals", {}), refs)]
            else:
                args = _resolve(step.get("args", []), refs)
            kwargs = _resolve(step.get("kwargs", {}), refs)

            logline(f"#{index} [{step_type}] {step_id}: {model}.{method} args={_short(args)} kwargs={_short(kwargs)}")
            t0 = time.time()

            if step_type == "action":
                result = client.execute_kw(db, uid, key, model, method, args, kwargs)
                self._store_ref(refs, step_id, method, result)
                logline(f"    OK in {time.time() - t0:.2f}s -> result={_short(result)}")
                continue

            # ---- assert step ----
            expect = step.get("expect", "success")
            if expect not in ("success", "error"):
                raise ScenarioError(f"Step '{step_id}': 'expect' must be 'success' or 'error'.")
            last_assert_seen = True
            try:
                result = client.execute_kw(db, uid, key, model, method, args, kwargs)
                outcome, detail = "success", f"returned {_short(result)}"
                self._store_ref(refs, step_id, method, result)
            except xmlrpc.client.Fault as fault:
                outcome, detail = "error", _fault_summary(fault)
                logline(f"    Remote traceback:\n{str(fault.faultString)[:MAX_TRACE_CHARS]}")
            logline(f"    Assertion: expected={expect}, got={outcome} in {time.time() - t0:.2f}s - {detail}")

            if outcome == expect:
                status = "bug_confirmed" if expect == "error" else "passed"
                summary = (f"Expected error was raised (bug reproduced): {detail}"
                           if expect == "error" else f"Call succeeded as expected: {detail}")
            else:
                status = "error"
                summary = f"Assertion mismatch: expected {expect} but got {outcome} - {detail}"
                break  # stop at first failed assertion

        if not last_assert_seen:
            logline(summary)
        return status, summary

    @staticmethod
    def _store_ref(refs, step_id, method, result):
        """create -> {"id": <int>}; other methods -> {"result": <anything>}."""
        if method == "create" and isinstance(result, int):
            refs[step_id] = {"id": result}
        else:
            refs[step_id] = {"result": result}
            if isinstance(result, int) and not isinstance(result, bool):
                refs[step_id]["id"] = result
