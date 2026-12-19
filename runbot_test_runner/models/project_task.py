# -*- coding: utf-8 -*-
"""Runbot Test Runner on project.task: AI step translation + remote XML-RPC/JSON-RPC execution."""
import json
import os
import socket
import time
import traceback
import xmlrpc.client

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from .ai_translator import AITranslationError, guess_odoo_version, translate_steps_to_json
from .rpc_client import RemoteConnectionError, connect_and_authenticate
from .scenario_engine import (
    MAX_TRACE_CHARS,
    ScenarioError,
    execute_steps,
    fault_summary,
    format_result_text,
    validate_scenario,
)

SCENARIO_TIMEOUT = 240  # stay safely below Odoo's 300s worker limit_time_real


class ProjectTask(models.Model):
    _inherit = "project.task"

    runbot_target_id = fields.Many2one(
        "runbot.target",
        string="Runbot Target",
        help="Reusable target preset. Leave empty to use the default Runbot Target.",
    )
    runbot_url = fields.Char(
        string="Override URL",
        help="Optional override, e.g. https://12345-18-0-all.runbot.odoo.com",
    )
    runbot_db = fields.Char(string="Override Database")
    runbot_login = fields.Char(string="Override Login")
    runbot_api_key = fields.Char(
        string="Override API Key / Password",
        copy=False,
        groups="project.group_project_manager",
    )

    runbot_steps_text = fields.Text(
        string="Steps to Reproduce",
        help="Write plain-text reproduction steps. AI converts them into a Runbot JSON scenario and runs it.",
    )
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
    runbot_result_text = fields.Text(string="Test Results", readonly=True, copy=False)
    runbot_execution_log = fields.Text(string="Execution Log", readonly=True, copy=False)

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        if "runbot_target_id" in fields_list and not defaults.get("runbot_target_id"):
            target = self.env["runbot.target"].get_default_target()
            if target:
                defaults["runbot_target_id"] = target.id
        return defaults

    # ------------------------------------------------------------------
    # Target resolution
    # ------------------------------------------------------------------
    def _resolve_target_credentials(self):
        """Return (label, url, db, login, api_key, allow_private) using task -> preset -> env."""
        self.ensure_one()
        task_sudo = self.sudo()
        target = task_sudo.runbot_target_id or self.env["runbot.target"].sudo().get_default_target()

        url = (task_sudo.runbot_url or (target.url if target else "") or os.environ.get("RUNBOT_URL") or "").strip().rstrip("/")
        db = (task_sudo.runbot_db or (target.db if target else "") or os.environ.get("RUNBOT_DB") or "").strip()
        login = (task_sudo.runbot_login or (target.login if target else "") or os.environ.get("RUNBOT_LOGIN") or "admin").strip()
        key = task_sudo.runbot_api_key or (target.api_key if target else "") or os.environ.get("RUNBOT_API_KEY") or ""

        allow_global = self.env["ir.config_parameter"].sudo().get_param(
            "runbot_test_runner.allow_private_hosts"
        ) in ("1", "True", "true")
        allow_private = bool((target and target.allow_private_hosts) or allow_global)
        label = target.name if (target and not task_sudo.runbot_url) else (url or "unconfigured")
        return label, url, db, login, key, allow_private

    def _target_odoo_version(self):
        """Best-effort Odoo version of the target (from the Runbot build name/URL), e.g. '18.0'."""
        self.ensure_one()
        _label, url, db, *_rest = self._resolve_target_credentials()
        return guess_odoo_version(db, url)

    # ------------------------------------------------------------------
    # UI Actions
    # ------------------------------------------------------------------
    def action_generate_scenario_json(self):
        for task in self:
            if not task.runbot_steps_text or not task.runbot_steps_text.strip():
                raise UserError("Write 'Steps to Reproduce' first before generating JSON.")
            try:
                generated = translate_steps_to_json(
                    self.env, task.runbot_steps_text, task_title=task.name,
                    odoo_version=task._target_odoo_version(),
                )
            except AITranslationError as exc:
                raise UserError(str(exc)) from exc
            task.runbot_scenario_json = generated
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Scenario JSON generated",
                "message": "Converted steps to Runbot JSON. Review or click 'Run JSON on Runbot'.",
                "type": "success",
            },
        }

    def action_reproduce_with_ai(self):
        for task in self:
            task._run_task(use_ai=True)
        return True

    def action_run_runbot_scenario(self):
        for task in self:
            task._run_task(use_ai=False)
        return True

    def action_validate_scenario_json(self):
        self.ensure_one()
        try:
            parsed = validate_scenario(self.runbot_scenario_json or "")
            count = len(parsed["steps"])
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": "Scenario JSON is valid",
                    "message": f"Validated {count} step(s) and all $ref references.",
                    "type": "success",
                },
            }
        except (json.JSONDecodeError, ScenarioError) as exc:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": "Invalid Scenario JSON",
                    "message": str(exc),
                    "type": "danger",
                    "sticky": True,
                },
            }

    def action_test_runbot_connection(self):
        self.ensure_one()
        label, url, db, login, key, allow_private = self._resolve_target_credentials()
        try:
            if not (url and db and login and key):
                raise RemoteConnectionError(
                    "Select a default Runbot Target (or fill Override URL, Database, Login and API Key)."
                )
            client, uid = connect_and_authenticate(url, db, login, key, allow_private=allow_private, timeout=20)
            msg = f"Connected to {label} ({url}, db={db}) via {client.name}, uid={uid}."
            notif_type = "success"
        except Exception as exc:
            msg = str(exc)
            notif_type = "danger"
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Runbot Connection Test",
                "message": msg,
                "type": notif_type,
                "sticky": notif_type == "danger",
            },
        }

    # ------------------------------------------------------------------
    # Orchestration: always ends with text result + technical log + chatter
    # ------------------------------------------------------------------
    def _run_task(self, use_ai=False, client_override=None):
        self.ensure_one()
        log = []
        step_outcomes = []
        started = time.time()
        deadline = started + SCENARIO_TIMEOUT
        label = "unconfigured"

        def logline(msg):
            log.append(f"[{time.strftime('%H:%M:%S')}] {msg}")

        status, summary = "error", ""
        try:
            label = self._resolve_target_credentials()[0]
        except Exception:
            pass
        try:
            if use_ai:
                if not (self.runbot_steps_text and self.runbot_steps_text.strip()):
                    raise ScenarioError("Write 'Steps to Reproduce' first.")
                logline("Translating reproduction steps to scenario JSON via AI...")
                generated = translate_steps_to_json(
                    self.env, self.runbot_steps_text, task_title=self.name,
                    odoo_version=self._target_odoo_version(),
                )
                self.runbot_scenario_json = generated
                logline("AI translation succeeded.")

            label, status, summary, step_outcomes = self._execute_scenario(
                logline, deadline=deadline, client_override=client_override,
            )
        except AITranslationError as exc:
            summary = f"AI translation error: {exc}"
            logline(f"ERROR - {summary}")
        except json.JSONDecodeError as exc:
            summary = f"Invalid JSON: {exc}"
            logline(f"ERROR - {summary}")
        except (ScenarioError, RemoteConnectionError) as exc:
            summary = str(exc)
            logline(f"ERROR - {summary}")
        except xmlrpc.client.Fault as exc:
            summary = f"Remote error: {fault_summary(exc)}"
            logline(f"ERROR - {summary}")
            logline(str(exc.faultString)[:MAX_TRACE_CHARS])
        except xmlrpc.client.ProtocolError as exc:
            summary = f"HTTP error {exc.errcode} {exc.errmsg} (check the Runbot URL / is the build still alive?)"
            logline(f"ERROR - {summary}")
            try:
                hdrs = {k.lower(): v for k, v in exc.headers.items()}
                keep = {k: hdrs[k] for k in ("server", "cf-ray", "via", "content-type", "x-odoo-dbfilter") if k in hdrs}
                logline(f"    URL: {exc.url}")
                logline(f"    Response headers: {keep}")
            except Exception:
                pass
        except (socket.timeout, TimeoutError) as exc:
            summary = str(exc) if "budget" in str(exc) else (
                "Connection timed out (Runbot may be sleeping or a step is too slow)."
            )
            logline(f"ERROR - {summary}")
        except OSError as exc:
            summary = f"Connection problem: {exc}"
            logline(f"ERROR - {summary}")
        except Exception as exc:
            logline(f"ERROR - Unexpected error: {exc}")
            logline(traceback.format_exc()[:MAX_TRACE_CHARS])
            summary = f"Unexpected error: {exc}"

        duration = time.time() - started
        logline(f"Finished in {duration:.1f}s - status: {status}")
        result_text = format_result_text(status, summary, label, duration, step_outcomes)

        self.write({
            "runbot_test_status": status,
            "runbot_result_text": result_text,
            "runbot_execution_log": "\n".join(log),
        })
        selection_label = dict(self._fields["runbot_test_status"].selection)[status]
        self.message_post(
            body=Markup("<b>Runbot test: %s</b> (%s)<br/>%s") % (selection_label, label, summary),
        )

    def _execute_scenario(self, logline, deadline=None, client_override=None):
        """Validate scenario, authenticate, and run steps. Returns (label, status, summary, outcomes)."""
        label, url, db, login, key, allow_private = self._resolve_target_credentials()
        if not (url and db and login and key):
            raise RemoteConnectionError(
                "Configure a default Runbot Target in Project → Configuration → Runbot Targets "
                "(or fill Override URL, Database, Login and API Key)."
            )
        scenario = validate_scenario(self.runbot_scenario_json or "")

        if client_override is not None:
            client = client_override
            uid = client.authenticate(db, login, key)
            if not uid:
                raise RemoteConnectionError(
                    "Authentication failed (uid is False): check database, login and API key/password."
                )
        else:
            remaining = max(10, int(deadline - time.time())) if deadline else 120
            client, uid = connect_and_authenticate(
                url, db, login, key,
                allow_private=allow_private,
                timeout=min(120, remaining),
                logline=logline,
            )

        status, summary, step_outcomes = execute_steps(
            client, db, uid, key, scenario, logline, deadline=deadline,
        )
        return label, status, summary, step_outcomes
