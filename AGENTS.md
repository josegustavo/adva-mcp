# Working on adva_mcp

Author: Jose Quilca (support josegustavo@outlook.com). Commit as josegustavo@outlook.com.

Free, generic MCP server for the Odoo App Store (Community + Enterprise). Paid work is services on top
(custom skills + custom modules per client), not paid add-ons.

- Generic: never name app models or company modules; decide by permissions, field names and settings.
  `depends: ['web']`, no pip libraries (own schema validator in `models/schema.py`).
- Writes are drafts a person approves by default; per data profile also read only or "the assistant
  decides" (direct changes need a logged `reason`). Messages that notify people are always drafts.
- Files never inline: temporary download/upload links. No MCP resources. No size caps of our own.
- Tool descriptions say what a tool does, not what it doesn't. Store page and manual: plain words, no code,
  English (store rule). `name` in the manifest: 25 characters max.
- MCP requests carry `adva_mcp=True` in the context; models may filter on it (skills do).
- `odoo_diagnose` is for the groups chosen in settings; it never returns code or literal values, and its
  error search reads only message text.
- Every visible text change: run `dev/i18n.sh` and translate the new entries (es, fr, de, it, nl, pt_BR,
  zh_CN) before committing. Python texts on pages use `_()` / `request.env._()` literally.
- Every change: a line in `adva_mcp/CHANGELOG.md` under the manifest version, and the tests on both
  editions (see README). Check new features as a non-admin user too (demo user `demo`).
- One branch per Odoo version (`20.0`…); the icon follows that version's style (`dev/icon.svg`).
- Parked ideas (do not build unasked): delete tool, buttons/actions, starter skills, pending-approval inbox.
