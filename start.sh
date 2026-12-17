#!/bin/sh
# Railway start script for Odoo 19.
#   $PORT        injected by Railway: the HTTP port Odoo must listen on.
#   $PG*         from Railway's Postgres service (PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE).
set -e

CONF=/tmp/odoo.conf
cat > "$CONF" <<CONFEOF
[options]
admin_passwd = ${MASTER_PASSWORD:-admin}
db_host = ${PGHOST}
db_port = ${PGPORT:-5432}
db_user = ${PGUSER}
db_password = ${PGPASSWORD}
db_name = ${PGDATABASE}
addons_path = /mnt/extra-addons,/usr/lib/python3/dist-packages/odoo/addons
workers = ${ODOO_WORKERS:-2}
max_cron_threads = 1
; Runbot scenarios can take a while; default real-time limit (120s) is too tight
limit_time_real = 300
list_db = False
CONFEOF

# Demo data only matters when the database is first created. Default: none.
DEMO_FLAG="--without-demo=all"
[ "${LOAD_DEMO:-false}" = "true" ] && DEMO_FLAG=""

# 1) Install base apps + our addon. If this fails, still start Odoo so you can read the logs/UI.
echo ">>> Installing project + runbot_test_runner (no-op if already installed)..."
odoo --config="$CONF" --stop-after-init -i project,runbot_test_runner $DEMO_FLAG \
  || echo ">>> WARNING: module install step failed, starting Odoo anyway. Check the log above."

# 2) Optional: after pushing new addon code, set UPDATE_MODULES=runbot_test_runner for one deploy
#    to upgrade it, then remove the variable.
if [ -n "$UPDATE_MODULES" ]; then
  echo ">>> Upgrading: $UPDATE_MODULES"
  odoo --config="$CONF" --stop-after-init -u "$UPDATE_MODULES" \
    || echo ">>> WARNING: module upgrade failed, starting Odoo anyway."
fi

# 3) Runtime settings, applied every boot. Values are read from the environment inside
#    Python, so passwords may contain any character.
cat > /tmp/runtime_settings.py <<'PYEOF'
import os
pw = os.environ.get("ADMIN_PASSWORD")
if pw:
    env['res.users'].search([('login', '=', 'admin')]).write({'password': pw})
dom = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
if dom:
    env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://' + dom)
env.cr.commit()
PYEOF
if [ -n "$ADMIN_PASSWORD" ] || [ -n "$RAILWAY_PUBLIC_DOMAIN" ]; then
  echo ">>> Applying runtime settings (admin password / web.base.url)..."
  odoo shell --config="$CONF" -d "$PGDATABASE" --no-http < /tmp/runtime_settings.py \
    || echo ">>> WARNING: runtime settings step failed."
fi

exec odoo --config="$CONF" --http-port="${PORT:-8069}" "$@"
