# AdvaMCP

[![AdvaMCP MCP server](https://glama.ai/mcp/servers/josegustavo/adva-mcp/badges/score.svg)](https://glama.ai/mcp/servers/josegustavo/adva-mcp)

A free Odoo module that turns your own Odoo into an MCP server. Claude, ChatGPT and Grok
connect with OAuth and work as the person who signs in, with that person's Odoo rights.

- By default every create, change, chatter message or direct message is a draft: the assistant
  gives a link, the person checks it in Odoo and saves it. Per data profile it can instead be
  read only, or save changes directly with a logged reason; messages that notify people always wait.
- Data profiles limit which models each user can reach.
- Company procedures live in Odoo as skills the assistant follows.
- A call log records who asked what.
- Diagnose explains why a record, field or error behaves the way it does, for the groups you choose.

Odoo 12, 16, 17, 18, 19 and 20, Community and Enterprise. One branch per version.
There is no hosted endpoint: after installing, the server is `https://<your-odoo>/adva_mcp`.

## Demo

![The assistant prepares a change and the person approves it in Odoo](adva_mcp/static/description/demo.webp)

Full demo, 43 seconds, with sound:

https://github.com/user-attachments/assets/8263e928-f28a-4726-8990-643bb4d87c51

**Install:** [Odoo App Store](https://apps.odoo.com/apps/modules/20.0/adva_mcp), or copy
`adva_mcp/` from the branch of your version into your addons path. The manual is the
Documentation tab of the store page (`adva_mcp/doc/index.rst`).

Questions, or a skill or module made for your company: josegustavo@outlook.com.
License: LGPL-3.

## Development

- `adva_mcp/` — the module (store page in `static/description/`, manual in `doc/index.rst`).
- `dev/` — local demo and tools, not part of the module:
  - `compose.yml`: Odoo Community (`odoo`, port 8120) and
    Enterprise (`odoo-ee`, port 8121: set `ODOO_EE_IMAGE` in `dev/.env` to a local Enterprise image) with demo data and only this module.
  - `i18n.sh`: re-exports the translation template and merges every language; exits 1 while
    a text is untranslated. Run it after changing any visible text.
  - `glama/`: the image Glama builds for its automated checks (Odoo 20 + demo data + a stdio bridge).
  - `icon.svg`: source of the app icon (drawn in the style of the Odoo version).

Tests (run on both editions before a release):

    cd dev
    docker compose run --rm odoo odoo -d mcp_demo -u adva_mcp --test-tags /adva_mcp --stop-after-init --http-port=8095
    docker compose run --rm odoo-ee odoo -d mcp_ee --db-filter '^mcp_ee$' --addons-path /mnt/extra-addons -u adva_mcp --test-tags /adva_mcp --stop-after-init --http-port=8095

Every change adds a line to `adva_mcp/CHANGELOG.md` under the manifest version.
