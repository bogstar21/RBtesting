# Odoo 19 + Runbot Test Runner

Standard Odoo 19 Community with one custom addon, `runbot_test_runner`, that adds a
**Runbot Test** tab and smart button on project tasks to replay JSON bug scenarios
on an external Runbot instance.

## Deploy on Railway
1. New project -> **Deploy from GitHub repo** (this repo). Railway builds the `Dockerfile`.
2. Add a **PostgreSQL** service to the same project.
3. On the Odoo service, set variables (use Railway's "Add reference" for the PG ones):
   - `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE` -> reference the Postgres service
   - `ADMIN_PASSWORD` -> password for the `admin` login (no single quotes needed anymore)
   - `MASTER_PASSWORD` -> Odoo database-manager password
   - optional: `ODOO_WORKERS` (default 2), `LOAD_DEMO` (default false)
4. Generate a public domain for the service (Settings -> Networking). Open it and log in as `admin`.

The first boot installs `project` and `runbot_test_runner` automatically.

## Updating the addon
Push your changes, then for ONE deploy add the variable `UPDATE_MODULES=runbot_test_runner`
(upgrades the module), and remove it afterwards.

## Using it
Open a task -> **Runbot Test** tab -> fill Runbot URL / DB / login / API key, paste the JSON
scenario, click **Run on Runbot**. See `runbot_test_runner/` for the code and the schema.
