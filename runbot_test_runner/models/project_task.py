# -*- coding: utf-8 -*-
"""Runbot Test Runner on project.task: AI step translation + remote XML-RPC/JSON-RPC execution."""
import json
import os
import re
import socket
import time
import traceback
import xmlrpc.client

from markupsafe import Markup
from psycopg2 import errors as pg_errors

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
MAX_AI_REPAIRS = 2      # how many times the AI may fix a scenario that failed while being set up


class ProjectTask(models.Model):
    _inherit = "project.task"

    runbot_target_id = fields.Many2one(
        "runbot.target",
        string="Test environment",
        help="The Odoo instance (e.g. a Runbot build) where the test runs. "
             "Leave empty to use the default one. Manage them in Project > Configuration > Test Environments.",
    )
    runbot_steps_text = fields.Text(
        string="Steps to reproduce",
        help="Describe in plain words what to do and what you expect. The AI turns it into a test.",
    )
    runbot_scenario_json = fields.Text(
        string="Test scenario (JSON)",
        help="The test as a list of steps. Written by the AI; consultants can edit it.",
    )
    runbot_test_status = fields.Selection(
        [
            ("draft", "Not run yet"),
            ("passed", "Works as expected"),
            ("bug_confirmed", "Bug reproduced"),
            ("error", "Test couldn't run"),
        ],
        string="Outcome",
        default="draft",
        copy=False,
    )
    runbot_result_text = fields.Text(string="Result", readonly=True, copy=False)
    runbot_execution_log = fields.Text(string="Technical log", readonly=True, copy=False)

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
        """Return (label, url, db, login, api_key, allow_private) from the test environment (or env vars)."""
        self.ensure_one()
        task_sudo = self.sudo()
        target = task_sudo.runbot_target_id or self.env["runbot.target"].sudo().get_default_target()

        url = ((target.url if target else "") or os.environ.get("RUNBOT_URL") or "").strip().rstrip("/")
        db = ((target.db if target else "") or os.environ.get("RUNBOT_DB") or "").strip()
        login = ((target.login if target else "") or os.environ.get("RUNBOT_LOGIN") or "admin").strip()
        key = (target.api_key if target else "") or os.environ.get("RUNBOT_API_KEY") or ""

        allow_global = self.env["ir.config_parameter"].sudo().get_param(
            "runbot_test_runner.allow_private_hosts"
        ) in ("1", "True", "true")
        allow_private = bool((target and target.allow_private_hosts) or allow_global)
        label = target.name if target else (url or "unconfigured")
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
                raise UserError("Describe the steps first (section 2) before generating the test.")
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
                "title": "Test created",
                "message": "The AI wrote the test. You can review it in the 'Test details' tab or run it again.",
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
                    "title": "Scenario looks valid",
                    "message": f"Checked {count} step(s): structure and references are fine.",
                    "type": "success",
                },
            }
        except (json.JSONDecodeError, ScenarioError) as exc:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": "Scenario has a problem",
                    "message": str(exc),
                    "type": "danger",
                    "sticky": True,
                },
            }

    def action_sync_runbot_targets(self):
        """Refresh the live Runbot builds (one request to runbot.odoo.com), then reload the form."""
        result = self.env["runbot.target"].action_sync_from_runbot()
        result["params"]["next"] = {"type": "ir.actions.client", "tag": "reload"}
        return result

    def action_test_runbot_connection(self):
        self.ensure_one()
        label, url, db, login, key, allow_private = self._resolve_target_credentials()
        try:
            if not (url and db and login and key):
                raise RemoteConnectionError(
                    "No test environment selected. Create one in Project > Configuration > Test Environments."
                )
            client, uid = connect_and_authenticate(url, db, login, key, allow_private=allow_private, timeout=20)
            msg = f"Connection OK: logged in to {label} (database {db})."
            notif_type = "success"
        except Exception as exc:
            msg = str(exc)
            notif_type = "danger"
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Connection check",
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
        generated = None
        try:
            # Everything that can touch the database runs in a savepoint: if a SQL command fails,
            # it is rolled back, so the result below can still be saved (a failed SQL command
            # otherwise poisons the whole transaction: "current transaction is aborted").
            with self.env.cr.savepoint():
                label = self._resolve_target_credentials()[0]
                if use_ai:
                    if not (self.runbot_steps_text and self.runbot_steps_text.strip()):
                        raise ScenarioError("Describe the steps first (section 2), then click Reproduce with AI.")
                    logline("Translating reproduction steps to scenario JSON via AI...")
                    generated = translate_steps_to_json(
                        self.env, self.runbot_steps_text, task_title=self.name,
                        odoo_version=self._target_odoo_version(),
                    )
                    self.runbot_scenario_json = generated
                    logline("AI translation succeeded.")

                                repairs = 0
                while True:
                    label, status, summary, step_outcomes, failure = self._execute_scenario(
                        logline, deadline=deadline, client_override=client_override,
                    )
                    # Self-repair: only for scenarios the AI wrote, only when a setup step failed
                    # (never for a failed assertion), a limited number of times.
                    if not (use_ai and status == "error" and failure.get("repairable")
                            and repairs < MAX_AI_REPAIRS and deadline - time.time() > 60):
                        break
                    repairs += 1
                    logline(f"Attempt {repairs} failed: {summary}")
                    logline(f"Asking the AI to repair the scenario ({repairs}/{MAX_AI_REPAIRS})...")
                    hint = self._schema_hint(failure.get("model"), summary)
                    logline(f"Live field list sent to the AI: {len(hint)} characters")
                    try:
                        generated = translate_steps_to_json(
                            self.env, self.runbot_steps_text, task_title=self.name,
                            odoo_version=self._target_odoo_version(),
                            repair={
                                "previous_json": self.runbot_scenario_json,
                                "error": summary,
                                "outcomes": step_outcomes,
                                "schema_hint": hint,
                            },
                        )
                    except AITranslationError as exc:
                        logline(f"The AI could not repair the scenario: {exc}")
                        break
                    self.runbot_scenario_json = generated
                if repairs:
                    summary += (f" [the AI repaired the scenario {repairs} time(s)]" if status != "error"
                                else f" [the AI tried to fix the scenario {repairs} time(s) without success]")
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
            summary = (f"The test environment answered with an error (HTTP {exc.errcode} {exc.errmsg}). "
                       "If this is a Runbot build it has probably expired (they are deleted after a while): "
                       "click 'Update builds from Runbot' in section 1 and run the test again.")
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
                "The test environment did not answer in time (it may be asleep, or a step is too slow)."
            )
            logline(f"ERROR - {summary}")
        except OSError as exc:
            summary = f"Connection problem: {exc}"
            logline(f"ERROR - {summary}")
        except (pg_errors.UndefinedColumn, pg_errors.UndefinedTable) as exc:
            logline(f"ERROR - database schema out of date: {exc}")
            logline(traceback.format_exc()[:MAX_TRACE_CHARS])
            summary = ("The database does not match the installed code (a column or table is missing). "
                       "An administrator must upgrade the module: Apps > Runbot Test Runner > Upgrade "
                       "(developer mode), or deploy once with UPDATE_MODULES=runbot_test_runner.")
        except Exception as exc:
            logline(f"ERROR - Unexpected error: {exc}")
            logline(traceback.format_exc()[:MAX_TRACE_CHARS])
            summary = f"Unexpected error: {exc}"

        duration = time.time() - started
        logline(f"Finished in {duration:.1f}s - status: {status}")
        result_text = format_result_text(status, summary, label, duration, step_outcomes)

        vals = {
            "runbot_test_status": status,
            "runbot_result_text": result_text,
            "runbot_execution_log": "\n".join(log),
        }
        if generated:  # keep the AI's scenario even when the run itself failed (it may have been rolled back)
            vals["runbot_scenario_json"] = generated
        self.write(vals)
        selection_label = dict(self._fields["runbot_test_status"].selection)[status]
        self.message_post(
            body=Markup("<b>Bug reproduction: %s</b> (test environment: %s)<br/>%s") % (selection_label, label, summary),
        )

        def _schema_hint(self, model, error_text):
        """Fields of the models named in the error (plus the failing step's model), read live from the
        test environment. Gives the AI the real field names, types and allowed values of that version."""
        wanted = []
        for name in re.findall(r"model '([\w.]+)'", error_text or "") + [model]:
            if name and name not in wanted:
                wanted.append(name)
        wanted = wanted[:2]
        if not wanted:
            return ""
        try:
            label, url, db, login, key, allow_private = self._resolve_target_credentials()
            client, uid = connect_and_authenticate(
                url, db, login, key, allow_private=allow_private, timeout=20)
        except Exception:
            return ""
        mentioned = set(re.findall(r"'(\w+)'", error_text or ""))
        blocks = []
        for model_name in wanted:
            try:
                fields_info = client.execute_kw(
                    db, uid, key, model_name, "fields_get", [],
                    {"attributes": ["type", "required", "selection", "relation"]})
            except Exception:
                continue
            lines = []
            for name in sorted(fields_info)[:300]:
                info = fields_info[name]
                bits = [info.get("type", "")]
                if info.get("required"):
                    bits.append("required")
                if info.get("relation"):
                    bits.append("-> " + info["relation"])
                selection = info.get("selection") or []
                if selection and (name in mentioned or len(selection) <= 12):
                    bits.append("values: " + "|".join(str(opt[0]) for opt in selection))
                lines.append(f"{name}: {', '.join(bits)}")
            blocks.append((f"Fields of {model_name} on this environment:\n" + "\n".join(lines))[:6000])
        return "\n\n".join(blocks)

    def _execute_scenario(self, logline, deadline=None, client_override=None):
        """Validate scenario, authenticate, and run steps. Returns (label, status, summary, outcomes, failure)."""
        label, url, db, login, key, allow_private = self._resolve_target_credentials()
        if not (url and db and login and key):
            raise RemoteConnectionError(
                "No test environment selected. Create one in Project > Configuration > Test Environments "
                "(tick 'Use by default') or pick one in section 1."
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

        status, summary, step_outcomes, failure = execute_steps(
            client, db, uid, key, scenario, logline, deadline=deadline,
        )
        return label, status, summary, step_outcomes, failure
