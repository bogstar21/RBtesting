#!/bin/sh
# Railway start script for Odoo 19.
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
data_dir = /var/lib/odoo
addons_path = /mnt/extra-addons,/usr/lib/python3/dist-packages/odoo/addons
workers = ${ODOO_WORKERS:-2}
max_cron_threads = 1
limit_time_real = 300
list_db = False
CONFEOF

DEMO_FLAG="--without-demo=all"
[ "${LOAD_DEMO:-false}" = "true" ] && DEMO_FLAG=""

echo ">>> Installing project + runbot_test_runner (no-op if already installed)..."
odoo --config="$CONF" --stop-after-init -i project,runbot_test_runner $DEMO_FLAG \
  || echo ">>> WARNING: module install step failed, starting Odoo anyway. Check the log above."

if [ -n "$UPDATE_MODULES" ]; then
  echo ">>> Upgrading: $UPDATE_MODULES"
  odoo --config="$CONF" --stop-after-init -u "$UPDATE_MODULES" \
    || echo ">>> WARNING: module upgrade failed, starting Odoo anyway."
fi

cat > /tmp/runtime_settings.py <<'PYEOF'
import os
pw = os.environ.get("ADMIN_PASSWORD")
if pw:
    env['res.users'].search([('login', '=', 'admin')]).write({'password': pw})
dom = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
if dom:
    env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://' + dom)
if os.environ.get("REGEN_ASSETS") == "1":
    # drop cached JS/CSS bundles so Odoo rebuilds them (fixes missing-filestore 500s)
    env['ir.attachment'].sudo().search([('url', '=like', '/web/assets/%')]).unlink()
env.cr.commit()
PYEOF
if [ -n "$ADMIN_PASSWORD" ] || [ -n "$RAILWAY_PUBLIC_DOMAIN" ] || [ "$REGEN_ASSETS" = "1" ]; then
  echo ">>> Applying runtime settings..."
  odoo shell --config="$CONF" -d "$PGDATABASE" --no-http < /tmp/runtime_settings.py \
    || echo ">>> WARNING: runtime settings step failed."
fi

exec odoo --config="$CONF" --http-port="${PORT:-8069}" "$@"
