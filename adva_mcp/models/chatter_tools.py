"""chatter: write a message, a note or an activity on a record (only when Odoo's Discuss/mail is installed).

A message notifies people (followers, by email too), so it is always a draft
the user sends from Odoo: asked twice it is still one draft, sent once. So is
a direct message to a colleague (kind=direct): its chat is found or opened
only when the user approves. A
note notifies nobody and an activity for oneself only reminds the user: both
follow the user's write mode. An activity for someone else notifies them, so
it is always a draft too.
"""
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext, plaintext2html

from .effects import capture

KINDS = ('message', 'note', 'activity', 'direct')


class AdvaMcpTools(models.AbstractModel):
    _inherit = 'adva.mcp.tools'

    @api.model
    def _tool_specs(self):
        specs = super()._tool_specs()
        if 'mail.thread' not in self.env:
            return specs  # no chatter in this database
        return specs + [{
            'name': 'odoo_chatter', 'title': 'odoo_chatter',
            'description': (
                "Write in a record's chatter. kind=message: a message to its followers, who are notified (by email "
                "too); it is always a draft the user sends from Odoo, so give them the link. kind=note: an internal "
                "note. kind=activity: a to-do with a due date; assigned to someone else it notifies them, so it is a "
                "draft too. kind=direct: a private message to a colleague (user_id) in Discuss, always a draft. " +
                self._write_mode_text() +
                " To read a chatter: odoo_browse with record=<id> and thread=true."),
            'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False,
                            'openWorldHint': True},
            'inputSchema': {'type': 'object', 'required': ['kind'], 'properties': {
                'model': {'type': 'string', 'description': 'The record\'s model, e.g. "res.partner" (not for direct).'},
                'id': {'type': 'integer', 'minimum': 1, 'description': 'The record\'s id (not for direct).'},
                'kind': {'type': 'string', 'enum': list(KINDS), 'description': 'message, note, activity or direct.'},
                'body': {'type': 'string', 'description': 'message / note / direct: plain text; line breaks kept. '
                                                          'activity: optional details.'},
                'partner_ids': {'type': 'array', 'items': {'type': 'integer'},
                                'description': 'message: contacts to notify besides the followers.'},
                'activity_type': {'type': 'string', 'description': 'activity: its type name, e.g. "Call". '
                                                                   'Default: To-Do.'},
                'summary': {'type': 'string', 'description': 'activity: short title.'},
                'date_deadline': {'type': 'string', 'description': 'activity: YYYY-MM-DD. Default: today.'},
                'user_id': {'type': 'integer', 'description': 'activity: assigned user (default: the user). '
                                                              'direct: the colleague who gets the message.'},
                'draft': {'type': 'boolean', 'default': True,
                          'description': 'Notes and own activities: true returns a link to approve; false writes now.'},
                'reason': {'type': 'string', 'description': 'With draft=false: why it is right without approval.'},
            }},
        }]

    def _tool_odoo_chatter(self, kind, model=None, id=None, body=None, partner_ids=None, activity_type=None, summary=None,
                      date_deadline=None, user_id=None, draft=True, reason=None):
        if kind == 'direct':
            return self._direct(user_id, body)
        if not (model and id):
            raise UserError(_('model and id are required for a %s.', kind))
        Model = self._check_model(model)
        if 'message_ids' not in Model._fields:
            raise UserError(_('%s has no chatter.', model))
        record = self._get_record(Model, id)
        record.check_access('read')
        if kind == 'activity':
            vals = self._activity_vals(activity_type, summary, body, date_deadline, user_id)
            always_draft = vals['user_id'] != self.env.uid
        else:
            if not (body or '').strip():
                raise UserError(_('body is required for a %s.', kind))
            vals = {'body': body.strip()}
            if kind == 'message':
                vals['partner_ids'] = self._linked_ids(self.env['mail.message']._fields['partner_ids'],
                                                       partner_ids or [])
            always_draft = kind == 'message'
        draft = self._use_draft(draft) or always_draft
        reason = self._check_reason(draft, reason)
        if draft:
            return dict(self._draft(Model, kind, vals, record, old_values=False), reason=reason, kind=kind)
        return dict(self._post(record, kind, vals), reason=reason)

    def _direct(self, user_id, body):
        """A private Discuss message to a colleague: always a draft, since it reaches someone."""
        if 'discuss.channel' not in self.env:
            raise UserError(_('Direct messages need Discuss.'))
        self._use_draft(True)  # read-only users send nothing; for everyone else it is a draft
        if not (body or '').strip():
            raise UserError(_('body is required for a %s.', 'direct'))
        Users = self.env['res.users']
        user = Users.browse(int(user_id or 0)).exists() if user_id else Users
        if not user or user.share or not user.active or user == self.env.user:
            raise UserError(_('user_id must be another active internal user.'))
        return dict(self._draft(Users, 'direct', {'body': body.strip()}, user, old_values=False), reason=None,
                    kind='direct')

    @api.model
    def _apply_draft_direct(self, draft):
        user = self.env['res.users'].browse(draft.res_id).exists()
        if not user or not user.active:
            raise UserError(_('This colleague can no longer receive messages.'))
        Channel = self.env['discuss.channel']
        channel = Channel.channel_get([user.partner_id.id])  # Odoo 18's name for _get_or_create_chat
        channel = channel if isinstance(channel, models.BaseModel) else Channel.browse(channel['id'])
        result = self._post(channel, 'message', draft.values)
        return dict(result, redirect=f'/web#action=mail.action_discuss&active_id=discuss.channel_{channel.id}')

    @api.model
    def _draft_lines_direct(self, draft):
        return [self._line(_('To'), self.env['res.users'].browse(draft.res_id).display_name),
                self._line(_('Message'), draft.values['body'])]

    def _activity_vals(self, activity_type, summary, body, date_deadline, user_id):
        Type = self.env['mail.activity.type']
        if activity_type:
            found = Type.search([('name', '=ilike', activity_type)], limit=1)
            if not found:
                raise UserError(_('No activity type "%(type)s". Types: %(types)s', type=activity_type,
                                  types=', '.join(Type.search([]).mapped('name'))))
        else:
            found = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False) or Type.search([], limit=1)
        try:
            deadline = fields.Date.to_date(date_deadline) if date_deadline else fields.Date.context_today(self)
        except ValueError:
            raise UserError(_('date_deadline must be YYYY-MM-DD.')) from None
        user = self.env['res.users'].browse(int(user_id)).exists() if user_id else self.env.user
        if not user:
            raise UserError(_('User %s does not exist.', user_id))
        return {'activity_type_id': found.id, 'summary': summary or '', 'note': (body or '').strip(),
                'date_deadline': fields.Date.to_string(deadline), 'user_id': user.id}

    def _post(self, record, kind, vals):
        with capture() as effects:
            if kind == 'activity':
                activity = record.activity_schedule(
                    date_deadline=vals['date_deadline'], summary=vals['summary'],
                    note=Markup(plaintext2html(vals['note'])) if vals['note'] else '',
                    activity_type_id=vals['activity_type_id'], user_id=vals['user_id'])
                done = {'activity_id': activity.id}
            else:
                message = record.message_post(
                    body=Markup(plaintext2html(vals['body'])), message_type='comment',
                    subtype_xmlid='mail.mt_comment' if kind == 'message' else 'mail.mt_note',
                    partner_ids=vals.get('partner_ids') or [])
                done = {'message_id': message.id}
            self.env.flush_all()
        return {'model': record._name, 'id': record.id, 'kind': kind, **done, 'effects': effects.as_dict(),
                'url': self._base_url() + self._record_path(record._name, record.id)}

    # ------------------------------------------------------------ drafts
    def _draft_record(self, draft):
        record = self._get_record(self._check_model(draft.res_model), draft.res_id)
        record.check_access('read')
        return record

    @api.model
    def _apply_draft_message(self, draft):
        return self._post(self._draft_record(draft), 'message', draft.values)

    @api.model
    def _apply_draft_note(self, draft):
        return self._post(self._draft_record(draft), 'note', draft.values)

    @api.model
    def _apply_draft_activity(self, draft):
        return self._post(self._draft_record(draft), 'activity', draft.values)

    def _line(self, label, value):
        return {'label': label, 'current': '', 'proposed': value, 'changed_since': False}

    @api.model
    def _draft_lines_message(self, draft):
        record = self.env[draft.res_model].browse(draft.res_id).exists()
        notified = record.message_partner_ids | self.env['res.partner'].browse(draft.values.get('partner_ids') or [])
        if 'channel_member_ids' in record._fields:  # a Discuss chat or channel reaches its members
            notified |= record.channel_member_ids.partner_id
        notified -= self.env.user.partner_id
        return [self._line(_('Message'), draft.values['body']),
                self._line(_('Notifies'), ', '.join(notified.mapped('display_name')) or _('Nobody'))]

    @api.model
    def _draft_lines_note(self, draft):
        return [self._line(_('Note'), draft.values['body'])]

    @api.model
    def _draft_lines_activity(self, draft):
        v = draft.values
        return [self._line(_('Activity'), self.env['mail.activity.type'].browse(v['activity_type_id']).display_name),
                self._line(_('Summary'), v.get('summary') or ''),
                self._line(_('Due'), v['date_deadline']),
                self._line(_('Assigned to'), self.env['res.users'].browse(v['user_id']).display_name),
                self._line(_('Details'), html2plaintext(v.get('note') or '') if v.get('note') else '')]
