#!/bin/sh
# Build step for Glama's automated checks (https://glama.ai/mcp/servers/josegustavo/adva-mcp):
# Postgres + Odoo 20 + this module and Discuss, with demo data, and an MCP key for the demo admin.
# Throwaway image: the key only opens this demo database, which holds no real data.
set -e
ADDONS=/usr/lib/python3/dist-packages/odoo/addons,/app
apt-get update
apt-get install -y --no-install-recommends postgresql
curl -fsSL -o /tmp/odoo.deb https://nightly.odoo.com/20.0/nightly/deb/odoo_20.0.latest_all.deb
apt-get install -y --no-install-recommends /tmp/odoo.deb
rm -rf /tmp/odoo.deb /var/lib/apt/lists/*
service postgresql start
su postgres -c "createuser -s odoo" || true
runuser -u odoo -- odoo -d glama --addons-path "$ADDONS" -i adva_mcp,mail --with-demo --stop-after-init --no-http
echo "print(env['res.users.apikeys'].with_user(env.ref('base.user_admin')).sudo()._generate('adva_mcp', 'glama', None)); env.cr.commit()" \
  | runuser -u odoo -- odoo shell -d glama --addons-path "$ADDONS" --no-http 2>/dev/null | tail -n 1 > /app/.glama_key
test -s /app/.glama_key
service postgresql stop
