"""odoo_create / odoo_write: change records as the user, as a draft a person approves or directly.

The user's write mode (data profile, else MCP settings) decides what is allowed:
'read' refuses, 'draft' always makes a draft, 'model' lets the assistant choose.
Only fields of allowed models, by id, never delete, never run methods or send
messages. A direct change re-reads what was saved and returns it with its
effects (models/effects.py); the same goes to the call log.
"""
import base64
import json

from odoo import _, api, fields as odoo_fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import html2plaintext
from odoo.tools.date_utils import json_default


from .effects import capture
from .upload import SLOT_MINUTES, fmt_size
from .tools import _MODEL

# Fields whose (possibly large) value may come from an upload link instead of the arguments.
UPLOAD_TYPES = frozenset({'char', 'text', 'html', 'binary'})
MAGIC_FIELDS = frozenset({'id', 'display_name', 'create_uid', 'create_date', 'write_uid', 'write_date'})
# ponytail: no one2many commands; lines are created with odoo_create on the line model.
UNWRITABLE_TYPES = frozenset({'one2many', 'binary', 'serialized', 'reference'})
WRITE_ANNOTATIONS = {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False,
                     'openWorldHint': False}


def is_upload(value):
    """A value asked as {"upload": true}, or its link once minted ({"upload": "<token>"})."""
    return isinstance(value, dict) and 'upload' in value


def jsonable(value):
    return json.loads(json.dumps(value, default=json_default))


_VALUES_TEXT = ('Field name -> value, as on the form (odoo_browse describe=true lists them). many2one: an id; '
                'many2many: the full list of ids; dates "YYYY-MM-DD", datetimes "YYYY-MM-DD HH:MM:SS" in UTC. '
                'Lines (one2many) are records of their own: create each with odoo_create, pointing to its parent. '
                'A long text, HTML or file value: give {"upload": true} for that one field and send it to the '
                'returned upload_url.')
_VALUES = {'type': 'object', 'description': _VALUES_TEXT}
_VALUES_WRITE = {'type': 'object', 'description': _VALUES_TEXT + ' active=false archives the record and '
                                                                 'active=true restores it.'}
_REASON = {'type': 'string', 'description': (
    'With draft=false: why it is right to save without the user approving it (what they asked and why the '
    'values are correct). Kept in the call log.')}
MIN_REASON = 15
_DRAFT = {'type': 'boolean', 'default': True, 'description': (
    'true: returns a link where the user reviews and approves the change in Odoo. false: saves now.')}

_MODE_TEXT = {
    'read': ('Changes are turned off for this user. If they ask for one, tell them an administrator can turn '
             'changes on in their MCP data profile.'),
    'draft': ('Every change is a draft: it is saved when the user opens the returned link in Odoo and approves it. '
              'Give them the link.'),
    'model': ('Choose with draft. draft=false saves now, with a reason: use it when you are sure the values are '
              'right and the change stays within this record. Otherwise keep draft=true and give the user the link. '
              'A saved change returns what was saved and what it set off (other records, emails, external calls): '
              'tell the user.'),
}


class AdvaMcpTools(models.AbstractModel):
    _inherit = 'adva.mcp.tools'

    # ------------------------------------------------------------ catalog
    @api.model
    def _tool_specs(self):
        mode_text = _MODE_TEXT[self.env.user._adva_mcp_write_mode()]
        record_id = {'type': 'integer', 'minimum': 1, 'description': 'The record\'s id.'}
        specs = [
            ('odoo_create', 'Create a record, filling the fields the user could fill on its form. ' + mode_text,
             {'type': 'object', 'required': ['model', 'values'],
              'properties': {'model': _MODEL, 'values': _VALUES, 'draft': _DRAFT, 'reason': _REASON}}),
            ('odoo_write', 'Change fields of a record, as the user could on its form. ' + mode_text,
             {'type': 'object', 'required': ['model', 'id', 'values'],
              'properties': {'model': _MODEL, 'id': record_id, 'values': _VALUES_WRITE, 'draft': _DRAFT,
                             'reason': _REASON}}),
        ]
        return super()._tool_specs() + [
            {'name': n, 'title': n, 'description': d, 'inputSchema': s, 'annotations': WRITE_ANNOTATIONS}
            for n, d, s in specs]

    # ------------------------------------------------------------ tools
    def _tool_odoo_create(self, model, values, draft=True, reason=None):
        draft = self._use_draft(draft)
        reason = self._check_reason(draft, reason)
        Model = self._check_writable(model)
        Model.check_access('create')  # say it now, not when the user approves the draft
        vals = self._check_values(Model, values)
        self._check_form(Model, vals)
        if self._upload_field(Model, vals):
            return self._via_upload(Model, 'create', vals, None, draft, reason)
        if draft:
            return dict(self._draft(Model, 'create', vals), reason=reason)
        return dict(self._apply(Model, 'create', vals), reason=reason)

    def _tool_odoo_write(self, model, id, values, draft=True, reason=None):
        draft = self._use_draft(draft)
        reason = self._check_reason(draft, reason)
        Model = self._check_writable(model)
        record = self._get_record(Model, id)
        record.check_access('write')
        vals = self._check_values(Model, values)
        self._check_form(Model, vals, record)
        if self._upload_field(Model, vals):
            return self._via_upload(Model, 'write', vals, record, draft, reason)
        if draft:
            return dict(self._draft(Model, 'write', vals, record), reason=reason)
        return dict(self._apply(Model, 'write', vals, record), reason=reason)

    @api.model
    def _write_mode_text(self):
        return _MODE_TEXT[self.env.user._adva_mcp_write_mode()]

    # ------------------------------------------------------------ checks
    @staticmethod
    def _check_reason(draft, reason):
        """A direct change states why it skips approval: the assistant's own record of its judgement."""
        reason = (reason or '').strip()[:1000] if isinstance(reason, str) else ''
        if not draft and len(reason) < MIN_REASON:
            raise UserError(_("A direct change (draft=false) needs a reason: why it is safe to save without a "
                              "person approving it. Add reason, or use draft=true."))
        return reason or None
    def _use_draft(self, draft):
        mode = self.env.user._adva_mcp_write_mode()
        if mode == 'read':
            raise AccessError(_("Changes over MCP are off for this user. An administrator can allow them in "
                                "the user's MCP data profile (Changes). Tell the user; do not try another way."))
        return mode == 'draft' or draft is not False

    def _check_writable(self, model, via=None):
        Model = self._check_model(model, via=via)
        if model in self._mcp_no_write_models():
            raise AccessError(_("User accounts and permissions cannot be changed over MCP."))
        return Model

    def _check_values(self, Model, values):
        """JSON-safe values the user may write: allowed, writable fields; linked records they can read."""
        if not isinstance(values, dict) or not values:
            raise UserError(_("values must be an object of field names and values."))
        readable = self._readable_fields(Model)
        pair = self._owner_pair(Model) or ()
        bad = [name for name in values if name not in readable or name in MAGIC_FIELDS or name in pair
               or self._always_readonly(Model._fields[name])
               or (Model._fields[name].type in UNWRITABLE_TYPES
                   and not (is_upload(values[name]) and Model._fields[name].type in UPLOAD_TYPES))]
        if bad:
            raise AccessError(_("These fields of %(model)s cannot be written over MCP: %(fields)s. Use "
                                "odoo_browse describe=true to see the fields; one2many lines are created "
                                "with odoo_create on the line model.") % {'model': Model._name, 'fields': ', '.join(bad)})
        vals = {}
        for name, value in values.items():
            field = Model._fields[name]
            if is_upload(value):
                if field.type not in UPLOAD_TYPES:
                    raise UserError(_("Only text, HTML and file fields can come from an upload (%s).") % name)
            elif field.type == 'many2one' and value:
                value = self._linked_ids(field, [value])[0]
            elif field.type == 'many2many':
                value = self._linked_ids(field, value or [])
            vals[name] = value
        return vals

    @staticmethod
    def _always_readonly(field):
        """Read-only in every state. Odoo 12 fields may be read-only except in some states
        (``states={'draft': [('readonly', False)]}``): the form check decides those for the record."""
        return field.readonly and not any(('readonly', False) in rules for rules in (field.states or {}).values())

    def _linked_ids(self, field, ids):
        if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise UserError(_("%s takes record ids (integers).") % field.name)
        linked = self.env[field.comodel_name].browse(ids).exists()
        if len(linked) != len(set(ids)):
            raise UserError(_("Some ids given for %(field)s do not exist in %(model)s.")
                            % {'field': field.name, 'model': field.comodel_name})
        linked.check_access('read')
        return ids

    @staticmethod
    def _keep_hidden_links(record, vals):
        """A many2many is sent as the full list the user sees; links they cannot see stay as they are."""
        out = dict(vals)
        for name, value in vals.items():
            if record._fields[name].type == 'many2many' and isinstance(value, list):
                hidden = set(record.sudo()[name].ids) - set(record[name].ids)
                out[name] = list(value) + sorted(hidden - set(value))
        return out

    @staticmethod
    def _to_orm(Model, vals):
        return {name: [(6, 0, value)] if Model._fields[name].type == 'many2many' else value
                for name, value in vals.items()}

    # ------------------------------------------------------------ direct change
    def _apply(self, Model, operation, vals, record=None):
        uploaded = {name: v for name, v in vals.items() if is_upload(v)}
        vals = self._resolve_uploads(Model, vals)
        with capture() as effects:
            if operation == 'create':
                record = Model.create(self._to_orm(Model, vals))
            else:
                orm_vals = self._to_orm(Model, self._keep_hidden_links(record, vals))
                active = orm_vals.pop('active', None) if 'active' in Model._fields else None
                if orm_vals:
                    record.write(orm_vals)
                if active is not None:
                    self._archive(record, bool(active))
            record.recompute()  # stored computed fields left pending run now, inside capture
        record.invalidate_cache(ids=record.ids)
        shown = [k for k in vals if k not in uploaded]  # a large uploaded value is not echoed back
        saved = record.read(shown)[0] if shown else {}
        result = {'model': Model._name, 'id': record.id, 'saved': {k: saved[k] for k in shown},
                  'url': self._base_url() + self._record_path(Model._name, record.id), 'effects': effects.as_dict()}
        if uploaded:
            result['uploaded'] = {k: len(vals[k]) if isinstance(vals[k], str) else len(bytes(vals[k]))
                                  for k in uploaded}
        differs = self._differs(Model, {k: v for k, v in vals.items() if k in shown}, saved)
        if differs:
            result['not_as_requested'] = differs  # saved, but Odoo changed or ignored these values
        return result

    def _archive(self, record, active):
        """(Un)archive like the button in Odoo: the app's own action runs, not a bare write of the field.

        Odoo 12's button is toggle_active, which apps override (e.g. a departure wizard). When the action
        opens a dialog, a person must finish it in Odoo: refuse, so nothing is half done.
        """
        if bool(record.active) == active:
            return
        action = record.toggle_active()
        if isinstance(action, dict):
            link = self._base_url() + self._record_path(record._name, record.id)
            raise UserError(_("Odoo asks a person to finish this (it opens a dialog). Nothing was changed. "
                              "Give the user the record link: %(url)s") % {'url': link})

    # ------------------------------------------------------------ large values through an upload link
    def _upload_field(self, Model, vals):
        names = [name for name, value in vals.items() if is_upload(value)]
        if len(names) > 1:
            raise UserError(_("Only one field per call can come from an upload."))
        return names[0] if names else None

    def _via_upload(self, Model, operation, vals, record, draft, reason):
        """Mint an upload link for the one field asked as {"upload": true}; the change waits for its content."""
        field = self._upload_field(Model, vals)
        pending = None if draft else {'operation': operation, 'model': Model._name,
                                      'res_id': record.id if record else 0, 'values': vals}
        slot = self.env['adva.mcp.upload']._mint(Model._name, record.id if record else 0, field,
                                                 direct=not draft, reason=reason, field_name=field, pending=pending)
        vals = dict(vals, **{field: {'upload': slot.token}})
        out = {'upload_url': '%s/adva_mcp/upload/%s' % (self._base_url(), slot.token), 'field': field,
               'expires_in_minutes': SLOT_MINUTES,
               'how': 'Send the value of %s once, as UTF-8 text (or the file for a file field): '
                      'PUT it (curl -T <file> <upload_url>) or POST it as the multipart field "file".' % field}
        if draft:
            out.update(self._draft(Model, operation, vals, record),
                       note='Send the content to upload_url; then the user approves at approve_url.')
        else:
            out['note'] = 'The change is saved when the content arrives; the upload answer says what was saved.'
        return dict(out, reason=reason)

    def _resolve_uploads(self, Model, vals):
        """Replace each {"upload": token} by the content received at that link (consumed once)."""
        out = dict(vals)
        for name, value in vals.items():
            if not is_upload(value):
                continue
            slot = self.env['adva.mcp.upload']._for_token(value.get('upload'))
            if not slot or slot.user_id != self.env.user:
                raise UserError(_("The content of %s is not available.") % name)
            taken = slot._take()
            if isinstance(taken, str):
                raise UserError(_("%(field)s: %(error)s") % {'field': name, 'error': taken})
            raw = taken[0]
            if Model._fields[name].type == 'binary':
                out[name] = base64.b64encode(raw)
            else:
                try:
                    out[name] = raw.decode('utf-8')
                except UnicodeDecodeError:
                    raise UserError(_("The content of %s must be UTF-8 text.") % name) from None
        return out

    @api.model
    def _apply_pending(self, slot):
        """Run the direct odoo_create / odoo_write that waited for this slot's content, as its owner."""
        pending = slot.pending
        Model = self._check_writable(pending['model'])
        record = None
        if pending['operation'] == 'write':
            record = self._get_record(Model, pending['res_id'])
            record.check_access('write')
        vals = dict(self._check_values(Model, pending['values']), **{slot.field_name: {'upload': slot.token}})
        self._check_form(Model, vals, record)
        return self._apply(Model, pending['operation'], vals, record)

    def _differs(self, Model, vals, saved):
        out = {}
        for name, wanted in vals.items():
            got = saved[name]
            ftype = Model._fields[name].type
            if ftype == 'many2one':
                got = got[0] if got else False
                wanted = wanted or False
            elif ftype == 'many2many':
                got, wanted = sorted(got), sorted(wanted)
            elif ftype in ('float', 'monetary') and isinstance(got, (int, float)) and isinstance(wanted, (int, float)):
                if abs(got - wanted) < 1e-6:
                    continue
            elif ftype in ('date', 'datetime') and got:
                got = odoo_fields.Datetime.to_string(got) if ftype == 'datetime' else odoo_fields.Date.to_string(got)
            if got != wanted:
                out[name] = {'requested': wanted, 'saved': got}
        return out

    def _base_url(self):
        return self.env['ir.config_parameter'].sudo().get_param('web.base.url', '').rstrip('/')

    # ------------------------------------------------------------ drafts
    def _draft(self, Model, operation, vals, record=None, old_values=None):
        Draft = self.env['adva.mcp.draft'].sudo()
        res_id = record.id if record else 0
        same = Draft.search([('user_id', '=', self.env.uid), ('res_model', '=', Model._name),
                             ('res_id', '=', res_id), ('operation', '=', operation), ('state', '=', 'pending')])
        draft = same.filtered(lambda d: d.values == vals)[:1]  # the same ask twice is one draft, never two
        if not draft:
            draft = Draft.create({
                'user_id': self.env.uid, 'res_model': Model._name, 'res_id': res_id, 'operation': operation,
                'values': vals,
                'old_values': old_values if old_values is not None else (
                    jsonable(record.read(list(vals))[0]) if record and operation == 'write' else False)})
        return {'draft': True, 'model': Model._name, 'id': res_id or None, 'status': 'waiting for approval',
                'approve_url': '%s/adva_mcp/draft/%s' % (self._base_url(), draft.token),
                'note': 'Nothing is saved until the user opens approve_url in Odoo and approves.'}

    @api.model
    def _apply_draft(self, draft):
        """Approve *draft* as its owner (the current user): the same checks as a direct change, now."""
        if draft.user_id != self.env.user or draft.state != 'pending':
            raise AccessError(_("This draft is not yours or was already handled."))
        if self.env.user._adva_mcp_write_mode() == 'read':  # the administrator may have turned changes off since
            raise AccessError(_("Changes over MCP are turned off for you now; this draft can no longer be applied."))
        if draft.operation not in ('create', 'write'):  # attach, message, note, activity
            result = getattr(self, '_apply_draft_' + draft.operation)(draft)
            draft.sudo().write({'state': 'done', 'effects': result['effects']})
            return result
        Model = self._check_writable(draft.res_model)
        vals = self._check_values(Model, draft.values)
        record = None
        if draft.operation == 'write':
            record = self._get_record(Model, draft.res_id)
        self._check_form(Model, vals, record)  # the record may have moved on (e.g. confirmed) since the draft
        result = self._apply(Model, draft.operation, vals, record)
        draft.sudo().write({'state': 'done', 'res_id': result['id'], 'effects': result['effects']})
        return result

    @api.model
    def _draft_lines(self, draft):
        """[{label, current, proposed, changed_since}] for the approval page, in the user's words."""
        if draft.operation not in ('create', 'write'):
            return getattr(self, '_draft_lines_' + draft.operation)(draft)
        Model = self.env[draft.res_model]
        record = Model.browse(draft.res_id).exists() if draft.res_id else Model.browse()
        current = record.read(list(draft.values))[0] if record else {}
        labels = Model.fields_get(list(draft.values), ['string'])  # in the user's language
        lines = []
        for name, value in draft.values.items():
            field = Model._fields.get(name)
            if not field:
                continue
            now = current.get(name)
            then = (draft.old_values or {}).get(name)
            if is_upload(value):
                lines.append({'label': labels.get(name, {}).get('string') or field.string,
                              'current': self._show(field, now) if record and field.type != 'binary' else '',
                              'proposed': self._upload_state(value), 'changed_since': False})
                continue
            lines.append({
                'label': labels.get(name, {}).get('string') or field.string,
                'current': self._show(field, now) if record else '',
                'proposed': self._show(field, value, raw=True),
                'changed_since': bool(record) and draft.operation == 'write' and jsonable(now) != then,
            })
        return lines

    @api.model
    def _draft_title(self, draft):
        what = draft.model_name
        if draft.record_name:
            what = '%s: %s' % (what, draft.record_name)
        return {
            'create': _('New %s') % what, 'write': _('Change %s') % what, 'attach': _('Attach a file to %s') % what,
            'message': _('Send a message on %s') % what, 'note': _('Log a note on %s') % what,
            'activity': _('Schedule an activity on %s') % what,
            'direct': _('Send a message to %s') % draft.record_name,
        }.get(draft.operation, what)

    def _upload_state(self, value):
        slot = self.env['adva.mcp.upload']._for_token(value.get('upload'))
        if not slot:
            return _('Not available')
        if slot.state == 'empty':
            return _('Waiting for the content')
        preview = ''
        if slot.state == 'received':
            raw = base64.b64decode(slot.sudo().data or b'')
            text = raw[:400].decode('utf-8', 'ignore')
            preview = '\n' + html2plaintext(text)[:300] if text else ''
        return _('%(size)s received') % {'size': fmt_size(slot.file_size)} + preview

    def _show(self, field, value, raw=False):
        """A value as the user reads it in Odoo."""
        if value in (False, None, [], ''):
            return '' if field.type != 'boolean' else _('No')
        if field.type == 'boolean':
            return _('Yes')
        if field.type == 'many2one':
            rid = value if raw else value[0]
            return self.env[field.comodel_name].browse(rid).display_name
        if field.type == 'many2many':
            return ', '.join(self.env[field.comodel_name].browse(value).mapped('display_name'))
        if field.type == 'selection':
            return dict(field._description_selection(self.env)).get(value, value)
        return str(value)

    # ------------------------------------------------------------ effects in plain words
    @api.model
    def _effects_text(self, effects):
        """The effects JSON as a person reads it: model and field labels, no technical names."""
        words = {'created': _('Created'), 'updated': _('Changed'), 'deleted': _('Deleted')}
        lines = []
        for operation, label in words.items():
            for item in effects.get(operation, []):
                model = self.env['ir.model'].sudo()._get(item['model'])
                name = model.name if model else item['model']
                line = '%s: %s × %s' % (label, item['count'], name)
                if item.get('fields') and item['model'] in self.env:
                    labels = self.env[item['model']].sudo().fields_get(item['fields'], ['string'])
                    line += ' (' + ', '.join(labels[f]['string'] for f in item['fields'] if f in labels) + ')'
                lines.append(line)
        for mail in effects.get('emails', []):
            lines.append(_('Email queued to %(to)s: "%(subject)s"') % {'to': mail.get('to') or '?',
                                                                      'subject': mail.get('subject') or ''})
        for call in effects.get('http', []):
            lines.append(_('Called an external service: %(host)s (%(method)s)') % {'host': call.get('host'),
                                                                                   'method': call.get('method')})
        if effects.get('coverage'):
            lines.append(_('Recorded: changes made through Odoo and web calls; other channels are not seen.'))
        return '\n'.join(lines)
