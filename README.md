# Odoo Bug Reproduction Runner (`runbot_test_runner`)

Describe a bug in plain words on an Odoo project task. An AI turns the description into a
test scenario, the scenario is replayed against a disposable Odoo (typically an
[Odoo Runbot](https://runbot.odoo.com) build), and the task shows whether the bug really
happens, with a step-by-step report.

Built for support engineers and consultants who need to reproduce a client's complex
scenario (multi-warehouse, routes, putaway rules, BoMs, MRP flows...) without building it
by hand every time.

> **Status:** working MVP. Verified end to end with Odoo 19 hosting the addon and an
> Odoo 18 Runbot build as the test target. See [Known limitations](#known-limitations) and
> the [Roadmap](#roadmap-the-future-of-this-project).

---

## Table of contents

1. [How it works](#how-it-works)
2. [Features](#features)
3. [Repository layout](#repository-layout)
4. [Quick start](#quick-start)
5. [Deploying on Railway](#deploying-on-railway)
6. [Configuration reference](#configuration-reference)
7. [Using it](#using-it)
8. [Scenario format (JSON)](#scenario-format-json)
9. [Odoo version notes](#odoo-version-notes)
10. [Security model](#security-model)
11. [Known limitations](#known-limitations)
12. [Troubleshooting](#troubleshooting)
13. [Development](#development)
14. [Roadmap: the future of this project](#roadmap-the-future-of-this-project)

---

## How it works

```
 Task (project.task)                  Your Odoo server (Railway)                 Test Odoo (Runbot)
 ┌───────────────────┐   click       ┌─────────────────────────────┐
 │ "Create a PO for  │  Reproduce    │ 1. AI translator            │──► AI provider
 │  10 units, confirm│  with AI      │    steps text → JSON        │    (OpenAI / Gemini /
 │  it, validate the │ ────────────► │ 2. Scenario engine          │     Anthropic / compatible)
 │  receipt. Expect  │               │    validate, resolve $ref   │
 │  an error."       │               │ 3. RPC client               │ ──────────────► create / write /
 └───────────────────┘               │    XML-RPC, falls back to   │                 action_confirm ...
          ▲                          │    web-session JSON-RPC     │ ◄────────────── results / errors
          │  result text,            │ 4. Verdict + report         │
          └──────────────────────────┴─────────────────────────────┘
```

1. **Translate.** The plain-text steps (plus the task title and the target Odoo version,
   read from the Runbot build name) go to the configured AI provider, which returns a JSON
   scenario. The scenario is validated before anything is executed.
2. **Execute.** Your Odoo server calls the test Odoo step by step. Results of earlier steps
   can be referenced by later ones (`$ref:`), and every run gets a unique token so repeated
   runs don't collide on unique fields.
3. **Judge.** `assert` steps compare what happened with what was expected: an error, a
   success, or specific field values. The task shows one of four outcomes.
4. **Report.** A plain-language report (and a technical log for consultants) is written to
   the task, and a summary is posted in the chatter.

All remote calls are made **server side** with the Python standard library only: no browser
CORS problems and no extra pip dependencies.

## Features

- **Plain-language flow** on the task: *Where to test → What should happen → Result*.
- **Reusable test environments** (URL, database, login, password) managed in one place,
  with a default that tasks pick automatically. Addresses are cleaned (`/odoo/discuss` is
  stripped) and, for Runbot builds, the database name is filled in for you.
- **AI translation** with a choice of providers: OpenAI, Google Gemini, Anthropic Claude,
  or any OpenAI-compatible endpoint (OpenRouter, Groq, Ollama...). The AI is told the target
  Odoo version and its main version-specific differences.
- **Two transports with automatic fallback:** XML-RPC first; if the host refuses it
  (Runbot answers `403`), the same calls go through the web-client session
  (`/web/session/authenticate` + `/web/dataset/call_kw`).
- **Four clear outcomes:** *Not run yet*, *Works as expected*, *Bug reproduced*,
  *Test couldn't run*.
- **Rich assertions:** expected success or error, error-message substring, and exact or
  subset matching of returned values.
- **References between steps:** whole-value (`$ref:so.id`), nested (`$ref:search.result.0.id`)
  and inline (`SO-${ref:so.id}`).
- **Per-run unique token** (`${ref:run.id}`) for warehouse codes, names and other unique fields.
- **Technical tab** for consultants: edit the JSON, re-run without the AI, validate, read the log.
- **Safety guards:** SSRF protection (private addresses blocked by default, redirects
  re-checked), timeouts per call and per scenario, readable errors instead of crashes.
- **Railway-ready container** that provisions its own Postgres role and database.

## Repository layout

```
.
├── Dockerfile                      Odoo 19 image + the addon in /mnt/extra-addons
├── start.sh                        Railway boot script (DB role/db, config, install, settings)
├── README.md
└── runbot_test_runner/             the Odoo addon
    ├── __manifest__.py
    ├── models/
    │   ├── project_task.py         task fields, buttons, orchestration, chatter message
    │   ├── runbot_target.py        "Test Environment" records (URL, db, login, password)
    │   ├── ai_translator.py        prompt + calls to OpenAI/Gemini/Anthropic/compatible
    │   ├── scenario_engine.py      validation, $ref resolution, execution, assertions, report
    │   ├── rpc_client.py           XML-RPC and web-session clients, SSRF guard, timeouts
    │   └── res_config_settings.py  AI provider settings, private-hosts switch
    ├── views/                      task tabs, test environment screens, settings block
    ├── security/ir.model.access.csv
    └── tests/test_runbot_runner.py offline tests (no network needed)
```

## Quick start

**Prerequisites:** Odoo with the `project` app (the container targets 19.0), a PostgreSQL
database, and an API key for one AI provider.

1. Put the `runbot_test_runner` folder in your Odoo addons path and install the module
   (Apps → Update Apps List → *Runbot Test Runner* → Install). The Docker setup below does
   this automatically.
2. **Add a test environment:** Project → Configuration → **Test Environments** → New.
   - Website address: the Runbot build address (ends in `.odoo.com`).
   - Database name: the first part of that address, e.g. `136979578-18-0-all`.
   - Login / password: usually `admin` / `admin` on a Runbot build.
   - Tick **Use by default**, then click **Check connection**.
3. **Set up the AI:** Project → Configuration → Settings → **Bug Reproduction (AI)**: pick the
   service, paste its API key, save.
4. Open a task → tab **Reproduce Bug** → describe the bug → **Reproduce with AI**.

## Deploying on Railway

1. Create a Railway project → **Deploy from GitHub repo** (Railway builds the `Dockerfile`).
2. Add a **PostgreSQL** service to the same project.
3. On the **Odoo** service, add a **Volume** mounted at `/var/lib/odoo`
   (the Odoo filestore; without it the web assets disappear on every redeploy and the
   page goes blank) and set the variables from the table below.
4. Generate a public domain for the Odoo service and open it. Log in as `admin` with your
   `ADMIN_PASSWORD`. The first load takes a while because Odoo builds its web bundles.

`start.sh` runs on every boot and: creates a normal `odoo` database role and an `odoo`
database if missing (Odoo refuses to run as the `postgres` superuser), writes the Odoo
config, installs `project` and this addon on first start only, applies the admin password
and `web.base.url`, then starts Odoo.

**Updating the addon:** push the code, deploy once with `UPDATE_MODULES=runbot_test_runner`
(upgrades the module), then remove that variable. A hard browser refresh helps after view changes.

## Configuration reference

### Environment variables (Odoo service)

| Variable | Required | Purpose |
|---|---|---|
| `PGHOST`, `PGPORT` | yes | Reference the Postgres service (`${{Postgres.PGHOST}}`, `${{Postgres.PGPORT}}`). |
| `DB_ADMIN_PASSWORD` | yes | The Postgres superuser password (reference `${{Postgres.PGPASSWORD}}`). Used only to create the `odoo` role/database. |
| `ODOO_DB_PASSWORD` | yes | Password for the new `odoo` database user. Letters and digits only. |
| `ADMIN_PASSWORD` | yes | Password for the Odoo `admin` login. |
| `MASTER_PASSWORD` | recommended | Odoo database-manager password (defaults to `admin` if unset, so set it). |
| `RAILWAY_RUN_UID` | yes | Set to `0` so Odoo can write to the mounted volume. |
| `ODOO_WORKERS` | no | Odoo worker count (default `2`). |
| `LOAD_DEMO` | no | `true` loads demo data on first database creation (default off). |
| `UPDATE_MODULES` | no | Set for one deploy to upgrade modules, e.g. `runbot_test_runner`. |
| `REGEN_ASSETS` | no | `1` for one deploy to rebuild cached web bundles. |
| `PORT`, `RAILWAY_PUBLIC_DOMAIN` | automatic | Provided by Railway. |

Do **not** set `PGUSER`, `PGPASSWORD` or `PGDATABASE` on the Odoo service. The script uses
its own `odoo` user and database.

### Optional fallbacks used by the addon

| Variable | Used when |
|---|---|
| `RUNBOT_URL`, `RUNBOT_DB`, `RUNBOT_LOGIN`, `RUNBOT_API_KEY` | No test environment exists. |
| `RUNBOT_AI_PROVIDER`, `RUNBOT_AI_API_KEY`, `RUNBOT_AI_MODEL`, `RUNBOT_AI_BASE_URL` | The AI settings screen is empty. |
| `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` | Provider-specific key fallback. |

### System parameters (Settings → Technical, or the settings screen)

`runbot_test_runner.ai_provider`, `.ai_api_key`, `.ai_model`, `.ai_base_url`,
`.allow_private_hosts`.

## Using it

### As a user (support / consultant)

1. Open a task → **Reproduce Bug**.
2. **1. Where to test:** leave the default, or pick another test environment. *Check connection* verifies it.
3. **2. What should happen, and what happens instead?** Be concrete: names, quantities, settings
   (warehouse steps, routes, tracking, versions) and the expected result. Example:
   > Create warehouse "WH2" with 2-step reception. Create a storable product "P1". Create a
   > purchase order for 10 units of P1 and confirm it. Validate the receipt.
   > Expected: no error. Actual: ValidationError when validating the receipt.
4. Click **Reproduce with AI** and read **3. Result**.

| Outcome | Meaning |
|---|---|
| **Bug reproduced** | The scenario produced the error the ticket describes. |
| **Works as expected** | The scenario ran and the checks passed: no bug in this setup. Compare your steps with the client's configuration. |
| **Test couldn't run** | The test itself failed (wrong field, missing record, connection...). Not a verdict about the bug. Fix the scenario and re-run. |
| **Not run yet** | Nothing has been executed. |

Tab **Test details** shows the generated JSON, lets you edit and re-run it (*Run this scenario
again*), validate it (*Check scenario*) or rewrite it with the AI, and shows the technical log.

### As an administrator

- Create and maintain **Test Environments** (Project → Configuration). Runbot builds are
  deleted after a while, so update the address and database name when you test a new build.
- Configure the AI service in Settings. Keep **Allow private network address** off unless the
  test Odoo really is on your own network.
- Access: *Project User* can read environments and run tests; *Project Manager* can create
  and edit environments and see passwords.

## Scenario format (JSON)

```json
{
  "steps": [
    {
      "id": "wh",
      "type": "action",
      "model": "stock.warehouse",
      "method": "create",
      "vals": {"name": "WH ${ref:run.id}", "code": "W${ref:run.id}"}
    },
    {
      "id": "find_type",
      "type": "action",
      "model": "stock.picking.type",
      "method": "search",
      "args": [[["warehouse_id", "=", "$ref:wh.id"], ["code", "=", "incoming"]]]
    },
    {
      "id": "check",
      "type": "assert",
      "model": "stock.picking.type",
      "method": "read",
      "args": [["$ref:find_type.result.0"], ["name"]],
      "expect": "success",
      "expect_result": {"name": "Receipts"}
    }
  ]
}
```

**Steps**

| Key | Meaning |
|---|---|
| `id` | Unique snake_case name. `run` is reserved. |
| `type` | `"action"` (default) runs and moves on. `"assert"` also judges the outcome. |
| `model`, `method` | Any model and public method on the test Odoo. |
| `vals` | For `create`: the record values. |
| `args`, `kwargs` | For every other method: positional and keyword arguments. Record methods take a list of ids first: `[["$ref:so.id"]]`. |

**References**

| Syntax | Result |
|---|---|
| `"$ref:step.id"` | Id returned by a `create` step. |
| `"$ref:step.result"` | Whatever the step returned (search result, read result...). |
| `"$ref:step.result.0.id"` | Nested path into lists and dicts. |
| `"SO-${ref:step.id}"` | Inline text interpolation. |
| `"${ref:run.id}"` | 4 random characters, the same for every step of one run. Use it for warehouse `code` (max 5 characters), names, `default_code`, partner `ref`... |

References to a step that hasn't run yet are rejected at validation time.

**Assertions** (`type: "assert"`)

| Key | Meaning |
|---|---|
| `expect` | `"success"` (default) or `"error"`. An unexpected outcome is *Test couldn't run*. |
| `expect_error_contains` | With `expect: error`: the error message must contain this text (so a different error doesn't count as the bug). |
| `expect_result` | With `expect: success`: exact value, or a dictionary matched as a subset (`{"state": "sale"}`). |

Scenarios stop at the first failed step or assertion. *Bug reproduced* means at least one
`expect: error` assertion matched and nothing mismatched.

## Odoo version notes

- **Hosting side:** the container and views target **Odoo 19**. The views use `<list>`,
  `<app>/<block>/<setting>` and attribute expressions such as `invisible="not field"`. Running
  the addon on Odoo 17 or 18 may need small view adjustments (for example `<tree>` instead
  of `<list>` on 17); this has not been tested.
- **Target side (the Odoo being tested):** 17, 18 and 19 are supported by the client code.
  Model and field names differ between versions, so the AI is told the target version
  (parsed from names like `136979578-18-0-all`). Examples already built into its prompt:
  storable products are `"type": "product"` on 17 but `"type": "consu"` + `"is_storable": true`
  on 18 and 19; `stock.move.line` uses `quantity` instead of `qty_done` on 18+.
- XML-RPC is a legacy API in newer Odoo releases; check Odoo's release notes for its removal
  schedule. The web-session transport and a possible JSON-2 transport are listed in the roadmap.

## Security model

This tool **executes arbitrary model methods on another Odoo** using the credentials you give it.

- **Only point it at disposable environments.** Never at production. Anything a scenario
  creates stays on the target.
- **No real customer data.** The task title and the steps text are sent to the AI provider,
  and scenarios may contain values. Use fake names, VAT numbers and addresses only.
- **Credentials.** Test environment passwords are stored in the database (a normal Char field)
  and are visible only to *Project Manager*; users can run tests with them without seeing them.
  The AI API key is stored as a system parameter (readable by administrators). Passwords are
  never written to the technical log or chatter, but **step arguments are logged** (truncated):
  never put secrets in a scenario.
- **SSRF guard.** Only `http(s)` URLs; hostnames resolving to private, loopback, link-local or
  reserved addresses are refused unless explicitly allowed; redirects are re-checked on the
  web-session transport. The check resolves the name before connecting, so a hostile DNS
  server could in theory change the answer between check and use (DNS rebinding). Only add
  environments you trust.
- **Confirmation.** The task's *Bug Test* smart button asks for confirmation before re-running.
- **Limits.** Per-call timeout (up to 120 s), a 240 s budget per scenario (Odoo's worker limit
  is set to 300 s), and errors are caught so a failed run never breaks the page.

## Known limitations

- **Runbot builds are temporary.** An old build URL returns 404 or 403. Get a fresh build
  and update the test environment.
- **Data persists between runs** on the target. Use `${ref:run.id}` for unique fields and
  search by returned ids rather than by names that older runs may also have created.
- **The AI guesses field names from memory** and sometimes uses a field or value that
  doesn't exist in that version. The report names the failing step; fix the JSON or add
  detail to your steps and re-run. This is the main source of retries today.
- **Runbot blocks `/xmlrpc`** (HTTP 403), so Runbot runs use the web-session fallback.
  An **API key does not work on that path**: use the account password (`admin`/`admin`).
  Accounts with two-factor authentication can't be used.
- **Runs are synchronous:** the browser waits for the result (a few seconds typically; very
  long scenarios hit the 240 s budget).
- **One result per task.** A new run overwrites the previous result (the chatter keeps a summary).
- **Only model-level behaviour is tested.** No UI, JavaScript, reports or screenshots.
- **English only.** Screens and messages are not translated yet.

## Troubleshooting

| What you see | Cause and fix |
|---|---|
| Blank page, `500` on `web.assets_web.min.js`, `FileNotFoundError ... filestore` | The filestore is lost on redeploy. Add a Volume at `/var/lib/odoo` and `RAILWAY_RUN_UID=0`; one deploy with `REGEN_ASSETS=1`. |
| `Using the database user 'postgres' is a security risk` | Odoo is connecting as `postgres`. Remove `PGUSER`/`PGPASSWORD`/`PGDATABASE` from the Odoo service; the script creates the `odoo` role. |
| `password authentication failed for user "postgres"` | `DB_ADMIN_PASSWORD` doesn't match the Postgres password the database was created with. Re-reference `${{Postgres.PGPASSWORD}}` and restore the original `POSTGRES_PASSWORD` value on the Postgres service. |
| Build fails: `COPY ./runbot_test_runner ... not found` | The addon folder isn't at the repo root (files uploaded loose, or wrong nesting). |
| Module not in Apps | Folder missing from the image, or Apps list not updated (developer mode → Update Apps List; remove the "Apps" filter). |
| `HTTP 403 Forbidden` on connect | The host blocks the API path. The runner falls back to the web session automatically; if it still fails, check the build is alive in a browser. |
| `HTTP 404 Not Found` | Wrong or expired address, or a path left in the URL (now stripped automatically), or the build was deleted. |
| `Authentication failed ... Database not found` | The database name is wrong. On Runbot it is the first part of the address. |
| `Authentication failed ... Access Denied` | Wrong login/password. On Runbot try `admin` / `admin`. |
| `Wrong value for product.template.type: 'product'` | Odoo 18+ target: use `"type": "consu"` with `"is_storable": true`. |
| `The short name of the warehouse must be unique per company` | A warehouse with that code exists (Runbot demo data has `WH`). Use `"W${ref:run.id}"`. |
| `Step ... returned no records (empty list)` | A `search` matched nothing, so `.result.0` can't be used. Check its domain in the technical log; the record may not exist yet at that point. |
| `Unresolved reference` | A `$ref` points to a step that hasn't run, or a key that step doesn't return. |
| Nothing changes after pressing Validate | *Validate* only checks the JSON. Use *Reproduce with AI* or *Run this scenario again*. |
| Old labels after an update | Deploy with `UPDATE_MODULES=runbot_test_runner`, then hard-refresh the browser. |

## Development

```bash
# Run the addon's tests (no network needed; RPC and AI calls are stubbed)
odoo -d test_db -i runbot_test_runner --test-tags runbot_test_runner --stop-after-init
```

- `scenario_engine.py` and the transports in `rpc_client.py` are plain Python with no Odoo
  imports in their logic, so they can be exercised against a fake server.
- Tests cover: reference resolution, forward-reference rejection, assertion matching, the SSRF
  guard and redirect handler, default-environment behaviour, URL cleaning, pass / bug /
  mismatch outcomes, and the AI flow with a mocked provider.
- Code style: keep error messages in plain language, since they are shown to non-developers.

## Roadmap: the future of this project

These are ideas and priorities, not commitments. Roughly ordered by value for the effort.

### Next: make reproductions succeed on the first try
- **Self-repair loop.** When a step fails, send the error and the failing step back to the AI
  and retry (limited number of attempts), so wrong field names fix themselves.
- **Schema-aware prompts.** Before translating, fetch `fields_get` for the models involved
  from the target and include it in the prompt, so the AI uses fields that actually exist.
- **Detect the target version from the server** (`/web/webclient/version_info`) instead of
  parsing the build name, and refuse mismatches early.
- **Build-up helpers.** Reusable building blocks (create warehouse with N-step routes, storable
  product with lots, purchase-to-receipt flow...) the AI can compose instead of inventing.

### Next: history and reuse
- **Run history.** A `Test Run` record per execution (status, duration, environment, version,
  report, log) instead of overwriting one result per task; compare runs side by side.
- **Scenario library.** Save a working scenario as a named template, tag it (MRP, stock, sales...)
  and re-use it on any task or Odoo version.
- **Export for developers.** Turn a *Bug reproduced* scenario into an Odoo `TransactionCase`
  test or a ready-to-paste bug report with exact steps, versions and the error.

### Later: confidence across versions and over time
- **Version matrix.** Run the same scenario on 17, 18 and 19 builds in one click and show
  which versions are affected.
- **Regression runs.** Schedule saved scenarios against fresh builds and notify when a
  previously fixed bug returns (chatter, email, Slack/Teams webhook).
- **Asynchronous execution.** Run scenarios in the background (queue job or cron) with live
  progress, removing the worker time limit from the picture.
- **Cleanup.** Optionally delete the records a run created (tracked ids) so long-lived
  environments stay tidy.

### Later: environments and operations
- **Runbot integration.** Create a test environment from a build link or build id, detect
  expired builds and offer a fresh one (to be investigated; depends on what Runbot exposes).
- **Newer Odoo APIs.** A JSON-2 transport for versions where XML-RPC is removed.
- **Better secret handling.** Encrypted credential storage or per-user environments;
  masking of sensitive step arguments in logs.
- **Per-team defaults and access rules.** Default environment per project; finer groups for
  who can run, edit scenarios or see credentials.
- **Cost and privacy controls for the AI.** Redaction of obvious personal data before sending,
  usage logging and optional self-hosted models.

### Quality and polish
- Translations (`.pot` files) for the screens and messages.
- Continuous integration (run the Odoo tests on every push).
- Attach the report to the task as a file (PDF / text) for sharing with clients.
- Optional UI-level checks (headless browser) for bugs that don't show up at the model level.

---

## Contributing

Issues and pull requests are welcome. For a bug report include: Odoo version of the host and
of the test target, the scenario JSON, and the technical log (with credentials removed).

## License

LGPL-3 (see `__manifest__.py`). Replace the author name in the manifest with your own.