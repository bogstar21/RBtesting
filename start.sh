#!/bin/sh
# Railway start script for Odoo 19.
# Odoo refuses to run as the Postgres "postgres" superuser, so on every boot this script
# (idempotently) creates a normal role + database for Odoo using the superuser password.
#
# Variables to set on the Odoo service:
#   PGHOST, PGPORT      -> references to your Postgres service
#   DB_ADMIN_PASSWORD   -> the Postgres service's superuser password (reference its PGPASSWORD)
#   ODOO_DB_PASSWORD    -> any password you choose for the new "odoo" DB user (letters+digits)
#   ADMIN_PASSWORD      -> password for the Odoo "admin" login
#   MASTER_PASSWORD     -> Odoo database-manager password
set -e

DB_USER=odoo
DB_NAME=odoo

# ---- 1) Create role + database if missing ----
cat > /tmp/bootstrap_db.py <<'PYEOF'
import os, psycopg2
from psycopg2 import sql
user, db = os.environ["DB_USER"], os.environ["DB_NAME"]
pw = os.environ["ODOO_DB_PASSWORD"]
conn = psycopg2.connect(host=os.environ["PGHOST"], port=os.environ.get("PGPORT", "5432"),
                        user="postgres", password=os.environ["DB_ADMIN_PASSWORD"], dbname="postgres")
conn.autocommit = True
cur = conn.cursor()
cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (user,))
if cur.fetchone():
    cur.execute(sql.SQL("ALTER ROLE {} LOGIN CREATEDB PASSWORD %s").format(sql.Identifier(user)), (pw,))
else:
    cur.execute(sql.SQL("CREATE ROLE {} LOGIN CREATEDB PASSWORD %s").format(sql.Identifier(user)), (pw,))
    print(">>> created DB role", user)
cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db,))
if not cur.fetchone():
    cur.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(db), sql.Identifier(user)))
    print(">>> created database", db)
conn.close()
PYEOF
echo ">>> Preparing Postgres role/database..."
DB_USER="$DB_USER" DB_NAME="$DB_NAME" python3 /tmp/bootstrap_db.py \
  || { echo ">>> ERROR: could not prepare the database. Check PGHOST, PGPORT, DB_ADMIN_PASSWORD, ODOO_DB_PASSWORD."; exit 1; }

# ---- 2) Odoo config ----
CONF=/tmp/odoo.conf
cat > "$CONF" <<CONFEOF
[options]
admin_passwd = ${MASTER_PASSWORD:-admin}
db_host = ${PGHOST}
db_port = ${PGPORT:-5432}
db_user = ${DB_USER}
db_password = ${ODOO_DB_PASSWORD}
db_name = ${DB_NAME}
data_dir = /var/lib/odoo
addons_path = /mnt/extra-addons,/usr/lib/python3/dist-packages/odoo/addons
workers = ${ODOO_WORKERS:-2}
max_cron_threads = 1
limit_time_real = 300
list_db = False
CONFEOF

DEMO_FLAG="--without-demo=True"
[ "${LOAD_DEMO:-false}" = "true" ] && DEMO_FLAG=""

# ---- 3) Install apps + our addon only if not already installed ----
NEEDS_INSTALL=$(python3 - <<'PYEOF'
import os, psycopg2
try:
    conn = psycopg2.connect(
        host=os.environ["PGHOST"], port=os.environ.get("PGPORT", "5432"),
        user="odoo", password=os.environ["ODOO_DB_PASSWORD"], dbname="odoo",
    )
    cur = conn.cursor()
    cur.execute("SELECT state FROM ir_module_module WHERE name = 'runbot_test_runner'")
    row = cur.fetchone()
    conn.close()
    print("0" if (row and row[0] == "installed") else "1")
except Exception:
    print("1")
PYEOF
)

if [ "$NEEDS_INSTALL" = "1" ]; then
  echo ">>> Installing project + runbot_test_runner..."
  odoo --config="$CONF" --stop-after-init -i project,runbot_test_runner $DEMO_FLAG \
    || echo ">>> WARNING: module install step failed, starting Odoo anyway. Check the log above."
else
  echo ">>> runbot_test_runner already installed; skipping init."
fi

# Optional: UPDATE_MODULES=runbot_test_runner for ONE deploy after pushing new addon code.
if [ -n "$UPDATE_MODULES" ]; then
  echo ">>> Upgrading: $UPDATE_MODULES"
  odoo --config="$CONF" --stop-after-init -u "$UPDATE_MODULES" \
    || echo ">>> WARNING: module upgrade failed, starting Odoo anyway."
fi

# ---- 4) Runtime settings (every boot) ----
cat > /tmp/runtime_settings.py <<'PYEOF'
import os
pw = os.environ.get("ADMIN_PASSWORD")
if pw:
    env['res.users'].search([('login', '=', 'admin')]).write({'password': pw})
dom = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
if dom:
    env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://' + dom)
if os.environ.get("REGEN_ASSETS") == "1":
    env['ir.attachment'].sudo().search([('url', '=like', '/web/assets/%')]).unlink()
env.cr.commit()
PYEOF
if [ -n "$ADMIN_PASSWORD" ] || [ -n "$RAILWAY_PUBLIC_DOMAIN" ] || [ "$REGEN_ASSETS" = "1" ]; then
  echo ">>> Applying runtime settings..."
  odoo shell --config="$CONF" -d "$DB_NAME" --no-http < /tmp/runtime_settings.py \
    || echo ">>> WARNING: runtime settings step failed."
fi

exec odoo --config="$CONF" --http-port="${PORT:-8069}" "$@"
