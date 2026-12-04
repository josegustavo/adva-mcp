# AdvaMCP (`adva_mcp`)

Odoo module that lets AI assistants (Claude, ChatGPT, Grok…) work in Odoo as the
user who connects them, with OAuth login, per-user data profiles, changes a person
approves, company skills and a call log. Free on the Odoo App Store; one branch
per Odoo version (`20.0`, `19.0`, `18.0`, `17.0`, `16.0`, …), with the module at the repository root as the store
expects. This branch: Odoo 16 (Python 3.9).

- `adva_mcp/` — the module (store page in `static/description/`, manual in `doc/index.rst`).
- `dev/` — local demo and tools, not part of the module:
  - `compose.yml`: Odoo 16 Community (`odoo`, image `odoo:16.0`, port 8130) and Enterprise (`odoo-ee`, port 8131: set
    `ODOO_EE_SRC` in `dev/.env` to the `odoo` folder of the Odoo 16 Enterprise sources, mounted over the image's
    code) with demo data. First install: `docker compose run --rm odoo odoo -d mcp_demo -i adva_mcp,sale_management,crm
    --stop-after-init` (Enterprise: `odoo-ee`, `-d mcp_ee`, add `web_enterprise`), then `docker compose up -d`.
    Demo user `demo` (Marc Demo) can connect an assistant.
  - `i18n.sh`: re-exports the translation template and merges every language; exits 1 while
    a text is untranslated. Run it after changing any visible text.
  - `icon.svg`: source of the app icon (drawn in the style of the Odoo version).

Tests (run on both editions before a release):

    cd dev
    docker compose run --rm odoo odoo -d mcp_demo -u adva_mcp --test-tags /adva_mcp --stop-after-init --http-port=8095
    docker compose run --rm odoo-ee odoo -d mcp_ee --db-filter '^mcp_ee$' --addons-path /mnt/extra-addons,/usr/lib/python3/dist-packages/odoo/addons -u adva_mcp --test-tags /adva_mcp --stop-after-init --http-port=8095

Every change adds a line to `adva_mcp/CHANGELOG.md` under the manifest version.
