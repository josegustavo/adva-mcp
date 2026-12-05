# Changelog

## 12.0.1.1.0 - 2026-12-04
- Store page: a short animation of a change being approved, with a link to the full demo video.
- The attachment and chatter tools are now odoo_attachment and odoo_chatter, like the other Odoo tools; assistants set up with the old names keep working.

## 12.0.1.0.0 - 2026-12-04
- For Odoo 12: the same features as 20.0.1.0.0 (all lines below), with these differences.
- Assistants connect only by signing in (OAuth): Odoo 12 has no API keys. Each login lasts the days set in MCP settings; users disconnect an assistant by deleting it under MCP > Connected Assistants, where administrators see everyone's. Expired logins are removed every day.
- The diagnose tool names what a method does without conditions or values: the methods it calls, the fields it writes, the records it creates or looks up, the action it opens, its decorators, and the errors it raises with their message when it is plain text.
- The diagnose error search covers Python, server actions and views, not the app's JavaScript.
- Changes follow the form as Odoo 12 shows it: fields hidden or read-only through attrs, states or a hidden page or group are refused on the records where they apply.
- Archiving and restoring run the app's own Archive action (toggle active in Odoo 12).
- MCP domains have no sub-searches ('any'), as in Odoo 12 itself.
- First release: read-only MCP server on /adva_mcp with OAuth 2.1 login (PKCE, self-registration of AI clients), MCP API keys, data profiles per user, and a call log. Two tools: odoo_models to find a model and odoo_browse to read it (rows, counts, totals, fields, a record and its chatter). Works with any installed or custom model; models and fields reserved to administrators are never served.
- Changes over MCP (odoo_create, odoo_write): per data profile read only, always as a draft a person approves in Odoo (default), or the assistant decides. A direct change returns what was saved and everything it set off (records, emails queued, external calls), also kept in the call log. A direct change must state why it is safe without approval; the reason is kept in the log.
- Tool arguments are checked against each tool's schema before it runs, with plain errors the assistant can fix from (missing, wrong type, out of range, unknown names with a suggestion).
- Archiving and restoring over MCP (active false/true in odoo_write) runs the app's own Archive action, like the button; when Odoo needs a person to finish it, nothing is changed.
- Changes over MCP follow the form the user sees: only fields on the form, visible and editable for that record (e.g. not on a confirmed order), checked again when a draft is approved.
- Skills: the company's procedures kept in Odoo (for everyone, some groups or only their owner), served by the skill tool and as prompts users pick in their assistant (e.g. typing / in Claude).
- Over MCP each user gets only the skills meant for them and that they can carry out (models in their data profile; changes allowed when the skill changes data), whatever their rights in Odoo. Personal skills are private from other users and editors; MCP administrators manage all skills in Odoo but get only their own over MCP.
- Keep data out without code: models and fields never served, in MCP settings. Other addons can mark their models with _mcp_exclude / _mcp_exclude_fields without depending on this module, and modules built on it can override what is served.
- Friendlier: new data profiles reach every model until narrowed; with "only the listed models", links to other records show their name; skills get their short name from the title; the call log and drafts read in plain words.
- Files: list them with odoo_browse on attachments (only those of records the assistant may read, for any model that points to a record), download them (or a record's report as PDF) through a temporary link any HTTP client can fetch, streamed whole, and attach files through a one-use upload link (PUT or multipart; small text inline), a change: draft by default, where the user can also pick the file.
- chatter tool (when Discuss is installed): messages are always drafts the user sends, sent once even if asked twice; notes and the user's own activities follow the write mode.
- odoo_browse opens links the user pastes from this Odoo (records, menus with their filter); the server announces its address.
- Skill documents nest by path (e.g. my-skill/refs/milestones), as in large skills split into parts.
- Long values (a knowledge article, a big HTML or a file field) in odoo_create / odoo_write come through a one-use upload link instead of the arguments; a draft waits for the content before it can be approved.
- Security review fixes: fields in hidden form sections and forms that cannot create or edit are respected; records reached by id follow the same rules as searches; rows linked to another record cannot be moved; records linked to nothing (e.g. meetings) follow Odoo's rules; attachments only through the attachment tool (new list action); approval and uploads recheck the user's mode and group; login errors before consent stay on the page; self-registration limited per address; menu links respect the menu's groups; many2many changes keep links the user cannot see; more secret field names; consent page states what the assistant may do.
- Tested as a regular user: listing files no longer fails when some files belong to apps the user cannot open (they are left out); a record with no printable report says so; the call log names what was done with files (listed, printed, attached).
- Store package: demo data (Marc Demo can connect, a "Contacts only" profile, a sample skill), banner and screenshots, store name "AdvaMCP".
- In Spanish, French, German, Italian, Dutch, Brazilian Portuguese and Simplified Chinese, including the login and approval pages.
- Tested on Enterprise next to Odoo's own AI MCP server (both work, each with its own login). A report the user may see but not print (e.g. a reminder letter that reads accounting data) now says why when asked, instead of giving a link that fails; a download that fails says why and shows in the call log.
- New app icon in the Odoo 20 style.
- Direct messages: the assistant can write privately to a colleague in Discuss; always a draft the user approves, sent in their existing chat (opened if there is none). Message drafts show who really receives them, chat members included.
- Skills can be written from the assistant (create and change, like any record) by MCP Skill Editors; only they create and change skills, in Odoo too. Over MCP everyone, administrators included, reads only the skills meant for them.
- A new record the user may not create is refused when asked, not when the draft is approved.
- odoo_diagnose tool, for the groups chosen in MCP settings (MCP Administrators by default): the assistant explains how Odoo behaves from the code of installed modules without showing the code: what a field computes or who writes it, what a method or a button does (found by its label), where an error message comes from (Python, server actions, views, the app's JavaScript), the accesses of a model, and which layer keeps the user from a record (an access right, an access rule by name, or an MCP check). Lines that look like keys or passwords never answer a search, and models the user's assistant may not read are not described.
- odoo_diagnose after a security review: its error search reads only message text (never code, keys or the layout of views), views and server actions of groups the user is not in stay out, method facts show names but never literal values, files and images stay with the attachment tool, and a search can no longer take the server down.
- Store name AdvaMCP; listing card shows the banner; login screenshot as a real Claude connection.
- Store page invites users of other Odoo versions or with custom needs to get in touch; summary names what the module does (approvals, skills, audit log).
