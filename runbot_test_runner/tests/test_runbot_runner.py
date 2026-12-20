# -*- coding: utf-8 -*-
import json
from unittest.mock import patch
import xmlrpc.client

from odoo.tests.common import TransactionCase, tagged

from ..models.ai_translator import AITranslationError, translate_steps_to_json
from ..models.rpc_client import RemoteConnectionError, _SsrfSafeRedirectHandler, check_url_ssrf
from ..models.scenario_engine import (
    ScenarioError,
    check_expect_result,
    resolve_refs,
    validate_scenario,
)


class _StubClient:
    """In-memory fake RPC client for offline scenario execution tests."""
    name = "stub-RPC"

    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.timeout = None

    def set_timeout(self, timeout):
        self.timeout = timeout

    def authenticate(self, db, login, password):
        return 2 if password == "secret" else False

    def execute_kw(self, db, uid, password, model, method, args, kwargs):
        self.calls.append((model, method, args, kwargs))
        return self.handler(model, method, args, kwargs)


@tagged("post_install", "-at_install", "runbot_test_runner")
class TestRunbotRunner(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.project = cls.env["project.project"].create({"name": "Test Project"})
        cls.target = cls.env["runbot.target"].create({
            "name": "Personal Runbot",
            "is_default": True,
            "url": "https://example-runbot.odoo.com",
            "db": "runbot_db",
            "login": "admin",
            "api_key": "secret",
        })

    # ------------------------------------------------------------------
    # $ref resolution & scenario validation
    # ------------------------------------------------------------------
    def test_resolve_refs_nested_and_inline(self):
        refs = {
            "c1": {"id": 42, "result": 42},
            "s1": {"result": [{"id": 99, "name": "SO099"}]},
        }
        payload = {
            "partner_id": "$ref:c1.id",
            "first_id": "$ref:s1.result.0.id",
            "note": "Linked to ${ref:s1.result.0.name} (#${ref:c1.id})",
        }
        resolved = resolve_refs(payload, refs)
        self.assertEqual(resolved, {
            "partner_id": 42,
            "first_id": 99,
            "note": "Linked to SO099 (#42)",
        })

    def test_validate_scenario_rejects_forward_ref(self):
        bad = {
            "steps": [
                {"id": "s1", "type": "action", "model": "res.partner", "method": "write", "args": [["$ref:s2.id"]]},
                {"id": "s2", "type": "action", "model": "res.partner", "method": "create", "vals": {"name": "A"}},
            ]
        }
        with self.assertRaises(ScenarioError):
            validate_scenario(bad)

    def test_check_expect_result_subset_and_mismatch(self):
        ok, _ = check_expect_result([{"id": 1, "state": "sale", "amount_total": 100.0}], {"state": "sale"})
        self.assertTrue(ok)
        ok_bad, reason = check_expect_result({"state": "draft"}, {"state": "sale"})
        self.assertFalse(ok_bad)
        self.assertIn("state", reason)

    # ------------------------------------------------------------------
    # SSRF guard & redirect protection
    # ------------------------------------------------------------------
    def test_ssrf_blocks_private_and_redirects(self):
        with self.assertRaises(RemoteConnectionError):
            check_url_ssrf("http://127.0.0.1:8069", allow_private=False)
        with self.assertRaises(RemoteConnectionError):
            check_url_ssrf("http://169.254.169.254/latest/meta-data", allow_private=False)
        # Allowed when explicitly enabled
        check_url_ssrf("http://127.0.0.1:8069", allow_private=True)

        handler = _SsrfSafeRedirectHandler(allow_private=False)
        with self.assertRaises(RemoteConnectionError):
            handler.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1:8069/admin")

    # ------------------------------------------------------------------
    # Reusable default target + execution + plain-text output
    # ------------------------------------------------------------------
    def test_default_target_uniqueness_and_task_resolution(self):
        t2 = self.env["runbot.target"].create({
            "name": "Second Target",
            "is_default": True,
            "url": "https://second.odoo.com",
            "db": "db2",
            "login": "admin",
            "api_key": "k2",
        })
        self.assertFalse(self.target.is_default)
        self.assertTrue(t2.is_default)
        # Restore self.target as default
        self.target.is_default = True
        self.assertFalse(t2.is_default)

        task = self.env["project.task"].create({"name": "Auto Target Task", "project_id": self.project.id})
        self.assertEqual(task.runbot_target_id, self.target)
        label, url, db, login, key, _ = task._resolve_target_credentials()
        self.assertEqual((label, url, db, login, key), ("Personal Runbot", "https://example-runbot.odoo.com", "runbot_db", "admin", "secret"))

    def test_execute_passed_and_value_mismatch(self):
        def handler(model, method, args, kwargs):
            if method == "create":
                return 7
            if method == "read":
                return [{"id": 7, "state": "sale", "amount_total": 50.0}]
            return True

        task = self.env["project.task"].create({
            "name": "Passing Scenario",
            "project_id": self.project.id,
            "runbot_scenario_json": json.dumps({
                "steps": [
                    {"id": "so", "type": "action", "model": "sale.order", "method": "create", "vals": {"partner_id": 1}},
                    {"id": "check", "type": "assert", "model": "sale.order", "method": "read", "args": [["$ref:so.id"], ["state"]], "expect": "success", "expect_result": {"state": "sale"}},
                ]
            }),
        })
        task._run_task(use_ai=False, client_override=_StubClient(handler))
        self.assertEqual(task.runbot_test_status, "passed")
        self.assertIn("RESULT: Works as expected", task.runbot_result_text)
        self.assertIn("[PASS] check", task.runbot_result_text)

        # Value mismatch -> error
        task.runbot_scenario_json = json.dumps({
            "steps": [
                {"id": "check", "type": "assert", "model": "sale.order", "method": "read", "args": [[7], ["state"]], "expect": "success", "expect_result": {"state": "cancel"}},
            ]
        })
        task._run_task(use_ai=False, client_override=_StubClient(handler))
        self.assertEqual(task.runbot_test_status, "error")
        self.assertIn("RESULT: Test couldn't run", task.runbot_result_text)

    def test_execute_bug_confirmed_with_error_substring(self):
        def handler(model, method, args, kwargs):
            if method == "action_confirm":
                raise xmlrpc.client.Fault(1, "Traceback...\nodoo.exceptions.ValidationError: Negative quantity not allowed")
            return 10

        task = self.env["project.task"].create({
            "name": "Bug Confirmed",
            "project_id": self.project.id,
            "runbot_scenario_json": json.dumps({
                "steps": [
                    {"id": "so", "type": "action", "model": "sale.order", "method": "create", "vals": {"name": "S1"}},
                    {"id": "boom", "type": "assert", "model": "sale.order", "method": "action_confirm", "args": [["$ref:so.id"]], "expect": "error", "expect_error_contains": "Negative quantity"},
                ]
            }),
        })
        task._run_task(use_ai=False, client_override=_StubClient(handler))
        self.assertEqual(task.runbot_test_status, "bug_confirmed")
        self.assertIn("RESULT: Bug reproduced", task.runbot_result_text)

        # Wrong error message must NOT falsely confirm the bug
        task.runbot_scenario_json = json.dumps({
            "steps": [
                {"id": "boom", "type": "assert", "model": "sale.order", "method": "action_confirm", "args": [[10]], "expect": "error", "expect_error_contains": "Access Denied"},
            ]
        })
        task._run_task(use_ai=False, client_override=_StubClient(handler))
        self.assertEqual(task.runbot_test_status, "error")

    # ------------------------------------------------------------------
    # AI translation + 1-click Reproduce & Test flow
    # ------------------------------------------------------------------
    def test_ai_translation_and_reproduce_flow(self):
        ai_json = json.dumps({
            "steps": [
                {"id": "p1", "type": "action", "model": "res.partner", "method": "create", "vals": {"name": "AI Co"}},
                {"id": "check", "type": "assert", "model": "res.partner", "method": "read", "args": [["$ref:p1.id"], ["name"]], "expect": "success", "expect_result": {"name": "AI Co"}},
            ]
        })

        def fake_ai_post(url, headers, payload, timeout=60):
            return {"choices": [{"message": {"content": f"```json\n{ai_json}\n```"}}]}

        def fake_rpc(model, method, args, kwargs):
            if method == "create":
                return 55
            if method == "read":
                return [{"id": 55, "name": "AI Co"}]
            return True

        self.env["ir.config_parameter"].sudo().set_param("runbot_test_runner.ai_provider", "openai")
        self.env["ir.config_parameter"].sudo().set_param("runbot_test_runner.ai_api_key", "sk-test")

        task = self.env["project.task"].create({
            "name": "AI E2E Task",
            "project_id": self.project.id,
            "runbot_steps_text": "1. Create partner AI Co\n2. Read partner and verify name is AI Co",
        })

        with patch("odoo.addons.runbot_test_runner.models.ai_translator._http_post_json", side_effect=fake_ai_post):
            task._run_task(use_ai=True, client_override=_StubClient(fake_rpc))

        self.assertEqual(task.runbot_test_status, "passed")
        self.assertIn("AI Co", task.runbot_scenario_json)
        self.assertIn("RESULT: Works as expected", task.runbot_result_text)
        self.assertIn("1. [OK] p1 (res.partner.create)", task.runbot_result_text)
        self.assertIn("2. [PASS] check (res.partner.read)", task.runbot_result_text)

        # Invalid AI JSON raises AITranslationError cleanly
        with patch("odoo.addons.runbot_test_runner.models.ai_translator._http_post_json", return_value={"choices": [{"message": {"content": "not json"}}]}):
            with self.assertRaises(AITranslationError):
                translate_steps_to_json(self.env, "do something")

    def test_target_url_is_cleaned(self):
        t = self.env["runbot.target"].create({
            "name": "Pasted from browser",
            "url": "123-18-0-all.runbot237.odoo.com/odoo/discuss",
            "db": "123-18-0-all",
            "login": "admin",
            "api_key": "admin",
        })
        self.assertEqual(t.url, "https://123-18-0-all.runbot237.odoo.com")
