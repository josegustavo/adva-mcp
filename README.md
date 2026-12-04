# AdvaMCP (`adva_mcp`)

Odoo module that lets AI assistants (Claude, ChatGPT, Grok…) work in Odoo as the
user who connects them, with OAuth login, per-user data profiles, changes a person
approves, company skills and a call log. Free on the Odoo App Store; one branch
per Odoo version (`20.0`, `19.0`, `18.0`, `17.0`, `12.0`), with the module at the repository root as the store
expects. This branch is for Odoo 12 (Python 3.5).

- `adva_mcp/` — the module (store page in `static/description/`, manual in `doc/index.rst`).
- `dev/` — local demo and tools, not part of the module:
  - `compose.yml`: the Odoo 12 demo: Community (`odoo:12.0`, amd64 only, port 8128) with demo data and
    this module (install Sales and CRM next to it to try it on real screens). No Enterprise check on 12.
  - `i18n.sh`: re-exports the translation template and merges every language; exits 1 while
    a text is untranslated. Run it after changing any visible text.
  - `icon.svg`: source of the app icon (drawn in the style of the Odoo version).

Enterprise 12 (Odoo no longer distributes it): copy `web_enterprise` from a 12 Enterprise checkout into a folder,
set `ODOO_EE_ADDONS` to it in `dev/.env`, and pass `--addons-path /mnt/extra-addons,/mnt/ee,/usr/lib/python3/dist-packages/odoo/addons`
to `odoo-ee` runs (`docker compose run` replaces the service command).

Demo and tests (Odoo 12 loads demo data by default; `--test-tags` turns the tests on):

    cd dev
    docker compose run --rm odoo odoo -d mcp_demo -i adva_mcp,sale_management,crm --stop-after-init
    docker compose run --rm odoo odoo -d mcp_demo -u adva_mcp --test-tags /adva_mcp --stop-after-init --http-port=8095

Python 3.5 syntax check (no f-strings and the like):

    docker run --rm --platform linux/amd64 -v "$PWD/../adva_mcp:/src:ro" --entrypoint sh odoo:12.0 -c 'cp -r /src /tmp/m && python3 -m compileall -q /tmp/m'

Every change adds a line to `adva_mcp/CHANGELOG.md` under the manifest version.
