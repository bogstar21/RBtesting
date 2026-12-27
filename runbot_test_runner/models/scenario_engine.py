# -*- coding: utf-8 -*-
"""Pure scenario validation, $ref resolution, assertion checks, and text report formatting."""
import json
import re
import secrets
import string
import time
import xmlrpc.client

# Whole-string reference: "$ref:step_id.id", "$ref:step_id.result", "$ref:step_id.result.0.id"
REF_WHOLE_RE = re.compile(r"^\$ref:([A-Za-z0-9_\-]+)\.([A-Za-z0-9_.\-]+)$")
# Inline string interpolation: "SO-${ref:step_id.id}"
REF_INLINE_RE = re.compile(r"\$\{ref:([A-Za-z0-9_\-]+)\.([A-Za-z0-9_.\-]+)\}")

MAX_TRACE_CHARS = 6000


class ScenarioError(Exception):
    """Readable, expected scenario validation or reference error."""


# Built-in reference "run": a short random token, identical for every step of ONE run.
# Use it as "${ref:run.id}" to keep unique-constrained values (warehouse codes, names,
# internal references) from colliding with data left on the remote DB by earlier runs.
RUN_REF = "run"

# search-type methods take a domain as first argument
DOMAIN_METHODS = {"search", "search_read", "search_count"}


def new_run_token():
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(4))


def clean_domain(domain):
    """Drop empty items the AI sometimes adds ([[]] -> [], [[], ["a","=",1]] -> [["a","=",1]]).
    Newer Odoo versions reject an empty item inside a domain."""
    if not isinstance(domain, list):
        return domain
    return [item for item in domain if not (isinstance(item, list) and not item)]


def short_repr(obj, limit=300):
    text = json.dumps(obj, default=str, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "...(truncated)"


def fault_summary(fault):
    """Short human message from an XML-RPC Fault (last line of Odoo traceback)."""
    text = str(fault.faultString or "").strip()
    if "Traceback" in text:
        lines = [line for line in text.splitlines() if line.strip()]
        return lines[-1] if lines else text
    return text or f"Fault code {fault.faultCode}"


def _lookup_ref(step_id, path_str, refs, raw_token):
    if step_id not in refs:
        raise ScenarioError(
            f"Unresolved reference '{raw_token}': no step with id '{step_id}' "
            f"has run yet (known ids: {', '.join(refs) or 'none'})."
        )
    parts = path_str.split(".")
    root_key = parts[0]
    if root_key not in refs[step_id]:
        raise ScenarioError(
            f"Unresolved reference '{raw_token}': step '{step_id}' has no '{root_key}' "
            f"(available: {', '.join(refs[step_id])})."
        )
    cur = refs[step_id][root_key]
    for seg in parts[1:]:
        # If a step (such as create) already returned a plain integer record id,
        # unwrap redundant ".0", ".id", or ".result" segments instead of crashing.
        if isinstance(cur, int) and not isinstance(cur, bool) and seg in ("0", "id", "result"):
            continue

        if isinstance(cur, list):
            if not cur and seg.isdigit():
                raise ScenarioError(
                    f"Step '{step_id}' returned no records (empty list), so '{raw_token}' cannot be used. "
                    "Its search matched nothing: check the search domain (a value that doesn't exist yet, "
                    "or a search that runs before the record is created)."
                )
            try:
                idx = int(seg)
                cur = cur[idx]
            except (ValueError, IndexError) as exc:
                raise ScenarioError(
                    f"Unresolved reference '{raw_token}': index '{seg}' out of range for list {short_repr(cur, 120)}."
                ) from exc
        elif isinstance(cur, dict):
            if seg not in cur:
                raise ScenarioError(
                    f"Unresolved reference '{raw_token}': key '{seg}' not found in {short_repr(cur, 120)}."
                )
            cur = cur[seg]
        else:
            raise ScenarioError(
                f"Unresolved reference '{raw_token}': cannot access '{seg}' on {type(cur).__name__}."
            )
    return cur


def resolve_refs(value, refs):
    """Recursively resolve whole-string '$ref:...' and inline '${ref:...}' references."""
    if isinstance(value, str):
        whole = REF_WHOLE_RE.match(value)
        if whole:
            return _lookup_ref(whole.group(1), whole.group(2), refs, value)
        if "${ref:" in value:
            def _sub(match):
                resolved = _lookup_ref(match.group(1), match.group(2), refs, match.group(0))
                return str(resolved)
            return REF_INLINE_RE.sub(_sub, value)
        return value
    if isinstance(value, list):
        return [resolve_refs(v, refs) for v in value]
    if isinstance(value, dict):
        return {k: resolve_refs(v, refs) for k, v in value.items()}
    return value


def store_ref(refs, step_id, method, result):
    """Store step output in refs: create -> {'id': int}, others -> {'result': val} (+ 'id' if int)."""
    if method == "create" and isinstance(result, int) and not isinstance(result, bool):
        refs[step_id] = {"id": result, "result": result}
    else:
        entry = {"result": result}
        if isinstance(result, int) and not isinstance(result, bool):
            entry["id"] = result
        refs[step_id] = entry


def validate_scenario(raw_or_dict):
    """Parse and validate scenario structure without hitting the network. Returns parsed dict."""
    if isinstance(raw_or_dict, str):
        if not raw_or_dict.strip():
            raise ScenarioError("The scenario JSON is empty.")
        scenario = json.loads(raw_or_dict)
    else:
        scenario = raw_or_dict

    steps = scenario.get("steps") if isinstance(scenario, dict) else None
    if not isinstance(steps, list) or not steps:
        raise ScenarioError('JSON must be an object with a non-empty "steps" list.')

    known_ids = {RUN_REF}
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ScenarioError(f"Step #{index} must be a JSON object.")
        step_id = step.get("id") or f"step_{index}"
        if step_id == RUN_REF:
            raise ScenarioError(f"Step id '{RUN_REF}' is reserved (it holds the per-run unique token).")
        step_type = step.get("type", "action")
        if step_type not in ("action", "assert"):
            raise ScenarioError(f"Step '{step_id}': unknown type '{step_type}'.")
        if not step.get("model") or not step.get("method"):
            raise ScenarioError(f"Step '{step_id}': both 'model' and 'method' are required.")
        if step_type == "assert":
            expect = step.get("expect", "success")
            if expect not in ("success", "error"):
                raise ScenarioError(f"Step '{step_id}': 'expect' must be 'success' or 'error'.")
        _validate_ref_order(step, step_id, known_ids)
        known_ids.add(step_id)
    return scenario


def _validate_ref_order(value, step_id, known_ids):
    if isinstance(value, str):
        whole = REF_WHOLE_RE.match(value)
        if whole and whole.group(1) not in known_ids:
            raise ScenarioError(
                f"Step '{step_id}' references '{value}' before step '{whole.group(1)}' has run."
            )
        for m in REF_INLINE_RE.finditer(value):
            if m.group(1) not in known_ids:
                raise ScenarioError(
                    f"Step '{step_id}' references '{m.group(0)}' before step '{m.group(1)}' has run."
                )
    elif isinstance(value, list):
        for item in value:
            _validate_ref_order(item, step_id, known_ids)
    elif isinstance(value, dict):
        for item in value.values():
            _validate_ref_order(item, step_id, known_ids)


def check_expect_result(actual, expected):
    """Compare actual RPC result with expected value.

    Dicts use subset matching (every key in expected must match in actual);
    lists and primitives use recursive / exact matching. Returns (ok: bool, reason: str).
    """
    if isinstance(expected, dict):
        if isinstance(actual, list) and len(actual) == 1 and isinstance(actual[0], dict):
            actual = actual[0]
        if not isinstance(actual, dict):
            return False, f"expected dict {short_repr(expected, 150)}, got {short_repr(actual, 150)}"
        for key, exp_val in expected.items():
            if key not in actual:
                return False, f"missing key '{key}' in result {short_repr(actual, 150)}"
            ok, reason = check_expect_result(actual[key], exp_val)
            if not ok:
                return False, f"field '{key}': {reason}"
        return True, "matched expected fields"

    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            return False, f"expected list {short_repr(expected, 150)}, got {short_repr(actual, 150)}"
        for idx, (act_item, exp_item) in enumerate(zip(actual, expected)):
            ok, reason = check_expect_result(act_item, exp_item)
            if not ok:
                return False, f"index {idx}: {reason}"
        return True, "matched expected list"

    # Treat int/float equality cleanly (e.g., 10 == 10.0), keeping bool distinct
    if isinstance(expected, bool) or isinstance(actual, bool):
        ok = type(expected) is type(actual) and actual == expected
    else:
        ok = actual == expected
    if ok:
        return True, f"equals {short_repr(expected, 80)}"
    return False, f"expected {short_repr(expected, 80)}, got {short_repr(actual, 80)}"


def format_result_text(status, summary, target_label, duration_s, step_outcomes):
    """Build a clean, human-readable plain-text test report for runbot_result_text."""
    status_labels = {
        "draft": "Not run yet",
        "passed": "Works as expected (no bug found)",
        "bug_confirmed": "Bug reproduced",
        "error": "Test couldn't run",
    }
    lines = [
        f"RESULT: {status_labels.get(status, status)}",
        f"TEST ENVIRONMENT: {target_label}",
        f"TIME: {duration_s:.1f}s",
        f"SUMMARY: {summary}",
        "",
        "STEPS:",
    ]
    if not step_outcomes:
        lines.append("  (none executed)")
    else:
        for item in step_outcomes:
            lines.append(f"  {item}")
    return "\n".join(lines)


def execute_steps(client, db, uid, key, scenario, logline, deadline=None):
    """Execute validated scenario steps against an authenticated RPC client.

    Returns (status, summary, step_outcomes, failure). 'failure' is {} unless the run stopped
    on a problem with the scenario itself: {"repairable": True, "model": ...} when a setup step
    failed or a reference could not be resolved (the AI may fix those), and {"repairable": False}
    when an assertion did not match (never "repaired": that would hide a real bug).
    """
    steps = scenario["steps"]
    run_token = new_run_token()
    refs = {RUN_REF: {"id": run_token, "result": run_token}}
    logline(f"Run token: {run_token} (available as ${{ref:run.id}} for unique names/codes)")
    step_outcomes = []
    assert_total = 0
    assert_passed = 0
    assert_bugs = 0
    last_detail = ""
    mismatch_summary = None

    for index, step in enumerate(steps, start=1):
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining <= 1:
                raise TimeoutError("Scenario total time budget exceeded before completing all steps.")
            if hasattr(client, "set_timeout"):
                client.set_timeout(max(5, int(min(120, remaining))))

        step_id = step.get("id") or f"step_{index}"
        step_type = step.get("type", "action")
        model, method = step["model"], step["method"]

        try:
            if method == "create":
                args = [resolve_refs(step.get("vals", {}), refs)]
            else:
                args = resolve_refs(step.get("args", []), refs)
            kwargs = resolve_refs(step.get("kwargs", {}), refs)
        except ScenarioError as exc:
            logline(f"#{index} [{step_type}] {step_id}: {model}.{method} -> ERROR - {exc}")
            step_outcomes.append(f"{index}. [FAIL] {step_id} ({model}.{method}) - {exc}")
            return "error", f"Step '{step_id}' could not run: {exc}", step_outcomes, {"repairable": True, "model": model}

        if method in DOMAIN_METHODS:
            args = list(args) if args else [[]]
            if isinstance(args[0], list):
                args[0] = clean_domain(args[0])

        logline(f"#{index} [{step_type}] {step_id}: {model}.{method} args={short_repr(args)} kwargs={short_repr(kwargs)}")
        t0 = time.time()

        if step_type == "action":
            try:
                result = client.execute_kw(db, uid, key, model, method, args, kwargs)
            except xmlrpc.client.Fault as fault:
                detail = fault_summary(fault)
                logline(f"    FAILED in {time.time() - t0:.2f}s - {detail}")
                logline(f"    Remote traceback:\n{str(fault.faultString or '')[:MAX_TRACE_CHARS]}")
                step_outcomes.append(f"{index}. [FAIL] {step_id} ({model}.{method}) - {detail}")
                hint = ""
                if index == len(steps) and not any(st.get("type") == "assert" for st in steps):
                    hint = (' This was the last step and the scenario has no assert step. If this error is '
                            'the behaviour you are testing, change the step to "type": "assert" with '
                            '"expect": "error".')
                return ("error", f"Step '{step_id}' failed: {detail}" + hint, step_outcomes,
                        {"repairable": True, "model": model})
            store_ref(refs, step_id, method, result)
            elapsed = time.time() - t0
            logline(f"    OK in {elapsed:.2f}s -> result={short_repr(result)}")
            step_outcomes.append(f"{index}. [OK] {step_id} ({model}.{method}) -> {short_repr(result, 120)}")
            continue

        # ---- assert step ----
        assert_total += 1
        expect = step.get("expect", "success")
        expect_error_contains = step.get("expect_error_contains")
        has_expect_result = "expect_result" in step
        expect_result = step.get("expect_result")

        # Resolve $ref / ${ref:...} inside assertions before comparing
        try:
            if expect_error_contains is not None:
                expect_error_contains = resolve_refs(expect_error_contains, refs)
            if has_expect_result:
                expect_result = resolve_refs(expect_result, refs)
        except ScenarioError as exc:
            logline(f"#{index} [{step_type}] {step_id}: assertion ref ERROR - {exc}")
            step_outcomes.append(f"{index}. [FAIL] {step_id} ({model}.{method}) - {exc}")
            return "error", f"Step '{step_id}' could not run: {exc}", step_outcomes, {"repairable": True, "model": model}

        fault_text_full = ""
        try:
            result = client.execute_kw(db, uid, key, model, method, args, kwargs)
            outcome, detail = "success", f"returned {short_repr(result)}"
            store_ref(refs, step_id, method, result)
        except xmlrpc.client.Fault as fault:
            outcome, detail = "error", fault_summary(fault)
            fault_text_full = str(fault.faultString or "")
            logline(f"    Remote traceback:\n{fault_text_full[:MAX_TRACE_CHARS]}")

        elapsed = time.time() - t0
        logline(f"    Assertion: expected={expect}, got={outcome} in {elapsed:.2f}s - {detail}")
        if outcome != expect:
            if expect == "error":
                mismatch_summary = (
                    f"Step '{step_id}': the operation succeeded ({detail}) but an error was expected, so the bug "
                    "was NOT reproduced here. Check that the scenario creates the same situation as the ticket.")
            else:
                mismatch_summary = f"Step '{step_id}': expected success but it failed - {detail}"
            step_outcomes.append(f"{index}. [FAIL] {step_id} ({model}.{method}) - {mismatch_summary}")
            break
            
        if expect == "error" and expect_error_contains:
            needle = str(expect_error_contains)
            norm_needle = re.sub(r"\s+", "", needle.lower())
            norm_detail = re.sub(r"\s+", "", detail.lower())
            norm_full = re.sub(r"\s+", "", fault_text_full.lower())
            if norm_needle not in norm_detail and norm_needle not in norm_full:
                mismatch_summary = (
                    f"Step '{step_id}': expected error containing '{needle}', got '{detail}'"
                )
                step_outcomes.append(f"{index}. [FAIL] {step_id} ({model}.{method}) - {mismatch_summary}")
                break
                
        if expect == "success" and has_expect_result:
            ok, reason = check_expect_result(result, expect_result)
            if not ok:
                mismatch_summary = f"Step '{step_id}': value mismatch ({reason})"
                step_outcomes.append(f"{index}. [FAIL] {step_id} ({model}.{method}) - {mismatch_summary}")
                break
            detail = f"{detail} ({reason})"

        last_detail = detail
        if expect == "error":
            assert_bugs += 1
            step_outcomes.append(f"{index}. [BUG REPRODUCED] {step_id} ({model}.{method}) -> {detail}")
        else:
            assert_passed += 1
            step_outcomes.append(f"{index}. [PASS] {step_id} ({model}.{method}) -> {detail}")

    if mismatch_summary:
        return "error", mismatch_summary, step_outcomes, {"repairable": False}
    if assert_total == 0:
        summary = "All action steps succeeded (no assert step found; status left as Draft)."
        logline(summary)
        return "draft", summary, step_outcomes, {}
    if assert_bugs > 0:
        summary = (
            f"Bug reproduced ({assert_bugs}/{assert_total} assertions reproduced expected error; "
            f"{assert_passed} passed). Last: {last_detail}"
        )
        return "bug_confirmed", summary, step_outcomes, {}
    summary = f"All {assert_passed}/{assert_total} assertions passed. Last: {last_detail}"
    return "passed", summary, step_outcomes, {}
