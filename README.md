# Odoo + Runbot Test Runner

Odoo Community (17 / 18 / 19 compatible; Docker targets `odoo:19.0`) with the `runbot_test_runner` addon on `project.task`:

- Write **Steps to Reproduce** in plain text on a task.
- Click **Reproduce & Test (AI → Runbot)** to translate steps into a validated JSON scenario via an external AI provider (OpenAI, Gemini, Anthropic, or any OpenAI-compatible endpoint) and replay it against a saved **Runbot Target** over XML-RPC (with web JSON-RPC fallback).
- Read the plain-text verdict and step-by-step outcome in **Test Results (Text)** (plus full **Technical Execution Log** and chatter summary).

## Setup (once)
1. **Personal Runbot Target:** Go to **Project → Configuration → Runbot Targets**, create a target (URL, DB, login, API key/password), check **Default Target**, and click **Test Connection**.
   - Tasks automatically use the default target without asking for credentials again.
   - Optional environment variable fallbacks: `RUNBOT_URL`, `RUNBOT_DB`, `RUNBOT_LOGIN`, `RUNBOT_API_KEY`.
2. **External AI:** Go to **Project → Configuration → Settings → Runbot Test Runner**, choose your AI provider and paste your API key once (or set `RUNBOT_AI_PROVIDER`, `RUNBOT_AI_API_KEY`, `RUNBOT_AI_MODEL`, `RUNBOT_AI_BASE_URL`).

## Deploy on Railway
1. New project → **Deploy from GitHub repo** (`Dockerfile`).
2. Add a **PostgreSQL** service and link `PGHOST`, `PGPORT`, plus `DB_ADMIN_PASSWORD` (Postgres `PGPASSWORD`), `ODOO_DB_PASSWORD`, `ADMIN_PASSWORD`, `MASTER_PASSWORD`.
3. Subsequent updates: push code, run one deploy with `UPDATE_MODULES=runbot_test_runner`, then remove `UPDATE_MODULES`.

## JSON Scenario Features
- **Steps:** `"type": "action"` or `"type": "assert"`.
- **References:** `"$ref:<step_id>.id"`, `"$ref:<step_id>.result"`, nested paths like `"$ref:search_1.result.0.id"`, or inline `"SO-${ref:so_1.id}"`.
- **Assertions:**
  - `"expect": "success" | "error"`
  - `"expect_result"`: exact value or subset dictionary match (e.g., `{"state": "sale"}`)
  - `"expect_error_contains"`: substring check on the remote traceback/error message
