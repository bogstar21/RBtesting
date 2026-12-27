# -*- coding: utf-8 -*-
"""Translate natural-language reproduction steps into validated Runbot JSON scenarios."""
import json
import os
import re
import urllib.error
import urllib.request

from .scenario_engine import ScenarioError, validate_scenario

AI_TIMEOUT = 60

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "openai_compatible": "gpt-4o-mini",
    "gemini": "gemini-2.5-flash",
    "anthropic": "claude-sonnet-4-20250514",
}

DEFAULT_ENDPOINTS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "openai_compatible": "https://api.openai.com/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
    "anthropic": "https://api.anthropic.com/v1/messages",
}

SYSTEM_PROMPT = """You convert human bug reproduction steps into an Odoo XML-RPC JSON test scenario.
Return ONLY raw JSON (no markdown, no explanation).

Schema:
{
  "steps": [
    {
      "id": "unique_snake_case_id",
      "type": "action",
      "model": "odoo.model.name",
      "method": "create",
      "vals": { "field": "value" }
    },
    {
      "id": "confirm_step",
      "type": "action",
      "model": "sale.order",
      "method": "action_confirm",
      "args": [[ "$ref:create_so.id" ]]
    },
    {
      "id": "verify_step",
      "type": "assert",
      "model": "sale.order",
      "method": "read",
      "args": [[ "$ref:create_so.id" ], ["state", "amount_total"]],
      "expect": "success",
      "expect_result": { "state": "sale" }
    }
  ]
}

Rules:
1. Every step must have "id", "model", "method", and "type" ("action" or "assert").
2. For method "create", put record dictionary in "vals". For all other methods ("write", "search", "search_read", "read", "unlink", button methods like "action_confirm"), put positional args in "args" and optional keyword args in "kwargs".
3. Note that Odoo record methods like write/action_confirm/read take a list of IDs as the first positional arg: e.g. "args": [["$ref:step_1.id"]].
4. Use "$ref:<step_id>.id" for IDs returned by "create", "$ref:<step_id>.result" for other return values, or "$ref:<step_id>.result.0" / "$ref:<step_id>.result.0.id" when indexing lists/dicts from search or search_read.
5. For "assert" steps:
   - Set "expect": "error" if reproducing a crash/ValidationError/UserError, optionally with "expect_error_contains": "<short substring>".
   - Set "expect": "success" if checking normal completion or wrong computed values, optionally with "expect_result": { ... } for dict subset matching or exact expected value.
   - Set "expect": "error" if reproducing a crash/ValidationError/UserError, optionally with "expect_error_contains": "<1-2 distinctive words, e.g. 'delete' or 'lot'>".
6. Include at least one "assert" step at the end representing the expected outcome or bug check. The step that performs the operation under test must itself be the assert step, never a plain action. If the description says it should fail, be blocked or show an error, use "expect": "error" (with "expect_error_contains"); otherwise use "expect": "success".
7. The user message states the TARGET ODOO VERSION. Use only model/field names and selection values valid for THAT version. Important differences:
   - Odoo 17: product.template "type" is "consu" (goods, not tracked), "service", or "product" (storable).
   - Odoo 18 and 19: "type" is "consu" (goods), "service" or "combo". There is NO "product" value. A storable product is {"type": "consu", "is_storable": true}.
   - Odoo 17, 18 and 19: stock.move and stock.move.line use "quantity" (the old "qty_done" and "quantity_done" no longer exist).
   If the version is unknown, prefer the Odoo 18 conventions.
9. The remote database is REUSED across runs and already contains demo data (e.g. a warehouse with short name "WH"), so unique-constrained values must differ every run. Append the built-in run token "${ref:run.id}" (4 random letters/digits) to every value that must be unique: warehouse "code" (max 5 chars, so use e.g. "W${ref:run.id}"), warehouse/product/partner/location names, product "default_code", partner "ref". Example: {"name": "Test Co ${ref:run.id}"}. Never use "run" as a step id. Exception: when the scenario deliberately tests a uniqueness error (duplicate warehouse code, duplicate reference), first create a record with the value (token included), then create a second one with exactly the same value and make that second step an assert with "expect": "error". Never rely on a demo record already holding the value.
10. Only public methods can be called over RPC: names starting with "_" (for example _create_invoices) fail. Use the public button or a wizard instead.
11. Buttons that need a confirmation open a wizard and return an action instead of finishing. Pass context in "kwargs". For stock.picking "button_validate" use {"context": {"skip_immediate": true, "skip_backorder": true}}. For wizards, give {"active_model": "...", "active_ids": [...]} in the context, create the wizard record, then call its action method.
12. Common buttons: sale.order "action_confirm"; purchase.order "button_confirm"; stock.picking "action_confirm" then "button_validate"; mrp.production "action_confirm" then "button_mark_done".
13. Records that Odoo creates by itself (receipts from a purchase order, deliveries from a sale order, move lines, invoices) can only be found reliably through the parent record: "read" the parent's relational field (for example "picking_ids", "move_ids", "invoice_ids") instead of guessing a search domain. If a search is unavoidable, filter on "origin" equal to the parent's name read in an earlier step.
8. Never hard-code database ids of existing records (companies, UoMs, picking types, locations, routes). Look them up first with a "search" step and use "$ref:<step_id>.result.0". For stock.warehouse and stock.picking.type, search with an empty domain [] (or filter by "code" only) — do NOT filter by company_id from search_company.result.0, because the first company returned may not have a warehouse.""" 

def guess_odoo_version(*texts):
    """Guess '18.0' / '17.0' / 'master' from a Runbot build name or URL such as 136979578-18-0-all."""
    for text in texts:
        text = text or ""
        match = re.search(r"(?:^|[/.\-])(\d{2})-(\d)(?:[-.]|$)", text)
        if match:
            return f"{match.group(1)}.{match.group(2)}"
        if re.search(r"(?:^|[/.\-])master(?:[-./]|$)", text):
            return "master"
    return ""


class AITranslationError(Exception):
    """Readable error when calling or parsing the external AI provider."""


def _strip_code_fences(text):
    cleaned = text.strip()
    fence = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", cleaned, re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return cleaned


def _http_post_json(url, headers, payload, timeout=AI_TIMEOUT):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        raise AITranslationError(f"AI provider HTTP {exc.code}: {body or exc.reason}") from exc
    except Exception as exc:
        raise AITranslationError(f"AI provider request failed: {exc}") from exc


def _call_openai_family(endpoint, api_key, model, user_prompt, is_official_openai=True):
    payload = {
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    if is_official_openai:
        payload["response_format"] = {"type": "json_object"}
    data = _http_post_json(endpoint, {"Authorization": f"Bearer {api_key}"}, payload)
    choices = data.get("choices") or []
    if not choices:
        raise AITranslationError(f"AI provider returned no choices: {data}")
    return choices[0].get("message", {}).get("content", "")


def _call_gemini(endpoint, api_key, model, user_prompt):
    url = endpoint.format(model=model)
    sep = "&" if "?" in url else "?"
    full_url = f"{url}{sep}key={api_key}"
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }
    data = _http_post_json(full_url, {}, payload)
    candidates = data.get("candidates") or []
    if not candidates:
        raise AITranslationError(f"Gemini returned no candidates: {data}")
    parts = candidates[0].get("content", {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts)


def _call_anthropic(endpoint, api_key, model, user_prompt):
    payload = {
        "model": model,
        "max_tokens": 4096,
        "temperature": 0.1,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    data = _http_post_json(endpoint, headers, payload)
    blocks = data.get("content") or []
    return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")


def resolve_ai_config(env):
    """Read AI configuration from ir.config_parameter with env var fallbacks."""
    icp = env["ir.config_parameter"].sudo()
    provider = (
        icp.get_param("runbot_test_runner.ai_provider")
        or os.environ.get("RUNBOT_AI_PROVIDER")
        or "openai"
    ).strip().lower()
    if provider not in DEFAULT_MODELS:
        raise AITranslationError(f"Unsupported AI provider '{provider}'.")

    api_key = (
        icp.get_param("runbot_test_runner.ai_api_key")
        or os.environ.get("RUNBOT_AI_API_KEY")
        or os.environ.get({"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(provider, "OPENAI_API_KEY"))
        or ""
    ).strip()
    if not api_key:
        raise AITranslationError(
            "AI API key is not configured. Set it once in Project → Configuration → Settings "
            "(or env var RUNBOT_AI_API_KEY)."
        )

    model = (
        icp.get_param("runbot_test_runner.ai_model")
        or os.environ.get("RUNBOT_AI_MODEL")
        or DEFAULT_MODELS[provider]
    ).strip()
    base_url = (
        icp.get_param("runbot_test_runner.ai_base_url")
        or os.environ.get("RUNBOT_AI_BASE_URL")
        or DEFAULT_ENDPOINTS[provider]
    ).strip()
    return {
        "provider": provider,
        "api_key": api_key,
        "model": model,
        "base_url": base_url,
    }


def _repair_text(repair):
    """Extra prompt section used when a previous scenario failed (self-repair)."""
    parts = [
        "\n\nTHE PREVIOUS SCENARIO FAILED. Return the complete corrected scenario as JSON.",
        "Previous scenario:\n" + (repair.get("previous_json") or ""),
        "What happened:\n" + (repair.get("error") or ""),
    ]
    if repair.get("outcomes"):
        parts.append("Steps so far:\n" + "\n".join(repair["outcomes"]))
    if repair.get("schema_hint"):
        parts.append("Live information from the test environment:\n" + repair["schema_hint"])
    parts.append(
        "Rules for the fix: change only what is needed to make the setup work (a wrong field or value, a record "
        "that must be created instead of searched for, a wrong reference, a missing context or wizard). Never "
        "weaken, remove or invert an assertion just to make the test pass: the scenario must still check what the "
        "description says. If the error is about an invalid field or value, use only field names and values that appear in the live field list. If the failing step is the operation being tested and the description expects an "
        'error, make that step an assert with "expect": "error".'
    )
    return "\n\n".join(parts)


def translate_steps_to_json(env, steps_text, task_title="", config_override=None, odoo_version="", repair=None):
    """Convert plain-text reproduction steps into formatted, validated JSON string."""
    if not steps_text or not steps_text.strip():
        raise AITranslationError("Write the steps to reproduce first.")
    cfg = config_override or resolve_ai_config(env)
    header = []
    if task_title:
        header.append(f"Task title: {task_title}")
    header.append(f"TARGET ODOO VERSION: {odoo_version or 'unknown (assume 18.0)'}")
    user_prompt = "\n".join(header) + f"\n\nSteps to reproduce:\n{steps_text.strip()}"
    if repair:
        user_prompt += _repair_text(repair)

    provider = cfg["provider"]
    if provider == "openai":
        raw = _call_openai_family(cfg["base_url"], cfg["api_key"], cfg["model"], user_prompt, is_official_openai=True)
    elif provider == "openai_compatible":
        raw = _call_openai_family(cfg["base_url"], cfg["api_key"], cfg["model"], user_prompt, is_official_openai=False)
    elif provider == "gemini":
        raw = _call_gemini(cfg["base_url"], cfg["api_key"], cfg["model"], user_prompt)
    else:
        raw = _call_anthropic(cfg["base_url"], cfg["api_key"], cfg["model"], user_prompt)

    cleaned = _strip_code_fences(raw)
    try:
        parsed = validate_scenario(cleaned)
    except (json.JSONDecodeError, ScenarioError) as exc:
        raise AITranslationError(f"AI output was not a valid scenario JSON ({exc}): {cleaned[:300]}") from exc
    return json.dumps(parsed, indent=2, ensure_ascii=False)
