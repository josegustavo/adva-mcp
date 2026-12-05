"""attachment: download a file, print a report as PDF, or attach a file to a record.

Listing and searching files is the list action (the owner-record rule applies there).
Downloads and reports come back as a temporary link any HTTP client can fetch.
Attaching a file is a change: it follows the user's write mode (draft by default).
"""
import base64

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from .domain import Domain

from .adva_mcp import error_text
from .effects import capture
from .upload import SLOT_MINUTES, fmt_size

LINK_MINUTES = 15


class _DryRun(Exception):
    """Raised to undo a trial render."""


class AdvaMcpTools(models.AbstractModel):
    _inherit = 'adva.mcp.tools'

    @api.model
    def _tool_specs(self):
        spec = {
            'name': 'odoo_attachment', 'title': 'odoo_attachment',
            'description': (
                "Files of records. action=list: a record's files (model, id) or files by name (query). "
                "action=download: a file by its id. "
                "action=report: a record's report as PDF; when the record has several, the first call lists them. "
                "Both return a temporary download_url: fetch it with any HTTP client (curl, wget, fetch). "
                "action=upload: attach a file to a record: short text in text; any file by the temporary "
                "upload_url you get back (PUT or multipart POST, e.g. curl -T file URL). " + self._write_mode_text()),
            'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False,
                            'openWorldHint': False},
            'inputSchema': {'type': 'object', 'required': ['action'], 'properties': {
                'action': {'type': 'string', 'enum': ['list', 'download', 'report', 'upload'],
                           'description': 'list files, download one, print a report, or upload a file.'},
                'query': {'type': 'string', 'description': 'list: words in the file name.'},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'default': 80,
                          'description': 'list: how many files.'},
                'id': {'type': 'integer', 'minimum': 1,
                       'description': 'download: the file\'s id. report and upload: the record\'s id.'},
                'model': {'type': 'string', 'description': 'report and upload: the record\'s model, e.g. "sale.order".'},
                'report': {'type': 'string', 'description': 'report: which one, when the record has several.'},
                'name': {'type': 'string', 'description': 'upload: file name with extension.'},
                'text': {'type': 'string', 'description': 'upload of a small text file: its content. Without it, '
                                                          'you get an upload_url to send the file to.'},
                'draft': {'type': 'boolean', 'default': True,
                          'description': 'upload: true returns a link where the user approves it; false attaches now.'},
                'reason': {'type': 'string', 'description': 'upload with draft=false: why it is right without approval.'},
            }},
        }
        return super()._tool_specs() + [spec]

    def _tool_odoo_attachment(self, action, id=None, model=None, report=None, name=None, text=None, draft=True,
                         reason=None, query=None, limit=80):
        if action == 'list':
            return self._list_files(model, id, query, limit)
        if action == 'download':
            return self._download(self._need(id, 'id'))
        if action == 'report':
            return self._report(self._need(model, 'model'), self._need(id, 'id'), report)
        return self._upload(self._need(model, 'model'), self._need(id, 'id'), self._need(name, 'name'),
                            text, draft, reason)

    @staticmethod
    def _need(value, name):
        if not value:
            raise UserError(_('%s is required for this action.') % name)
        return value

    # ------------------------------------------------------------ download (a temporary link, never inline)
    def _find_attachment(self, attachment_id):
        Attachment = self._check_model('ir.attachment', via='odoo_attachment')
        att = Attachment.search(Domain.AND([self._owner_domain(Attachment), Domain('id', '=', int(attachment_id))]))
        if not att:
            raise UserError(_('File %s does not exist or is not available to you.') % attachment_id)
        return att

    def _list_files(self, model, record_id, query, limit):
        Attachment = self._check_model('ir.attachment', via='odoo_attachment')
        domain = [self._owner_domain(Attachment)]
        if model or record_id:
            record = self._get_record(self._check_model(self._need(model, 'model')), self._need(record_id, 'id'))
            domain.append(Domain('res_model', '=', record._name) & Domain('res_id', '=', record.id))
        elif not query:
            raise UserError(_('Give model and id (a record\'s files) or query (words in the file name).'))
        if query:
            domain.append(Domain('name', 'ilike', query))
        files = Attachment.search(Domain.AND(domain), limit=limit, order='create_date desc')
        return {'count': Attachment.search_count(Domain.AND(domain)), 'files': [{
            'id': f.id, 'name': f.name, 'mimetype': f.mimetype, 'size': f.file_size, 'date': f.create_date,
            'record': {'model': f.res_model, 'id': f.res_id} if f.res_model else None} for f in files]}

    def _download(self, attachment_id):
        att = self._find_attachment(attachment_id)
        out = {'id': att.id, 'name': att.name, 'mimetype': att.mimetype, 'size': att.file_size,
               'record': {'model': att.res_model, 'id': att.res_id} if att.res_model else None}
        if att.type == 'url':
            return dict(out, url=att.url)
        return dict(out, **self._link(attachment_id=att.id))

    def _link(self, **target):
        link = self.env['adva.mcp.download'].sudo().create(dict(target, user_id=self.env.uid))
        return {'download_url': '%s/adva_mcp/file/%s' % (self._base_url(), link.token),
                'expires_in_minutes': LINK_MINUTES,
                'how': 'Download it with any HTTP client (curl, wget, fetch); the link needs no login and expires.'}

    # ------------------------------------------------------------ report
    def _reports(self, model):
        user_groups = self.env.user.groups_id
        return self.env['ir.actions.report'].sudo().search([('model', '=', model)]).filtered(
            lambda r: not r.groups_id or r.groups_id & user_groups)

    def _report_record(self, model, record_id):
        record = self._get_record(self._check_model(model), record_id)
        record.check_access('read')
        return record

    def _report(self, model, record_id, report=None):
        record = self._report_record(model, record_id)
        reports = self._reports(model)
        if report:
            chosen = reports.filtered(lambda r: report in (str(r.id), r.report_name, r.name))[:1]
        else:
            chosen = reports if len(reports) == 1 else reports.browse()
        if not reports:
            raise UserError(_('%(model)s has no printable report for this user.')
                            % {'model': self.env[model]._description or model})
        if not chosen:
            if report:
                raise UserError(_('No report "%(report)s" for %(model)s.') % {'report': report, 'model': model})
            return {'choose_report': [{'report': r.report_name, 'name': r.name} for r in reports],
                    'note': 'This record has several reports: call again with report set to one of them.'}
        self._check_printable(chosen, record)
        return dict({'name': self._report_filename(chosen, record), 'mimetype': 'application/pdf',
                     'record': {'model': model, 'id': record.id}},
                    **self._link(res_model=model, res_id=record.id, report_name=chosen.report_name))

    def _check_printable(self, report, record):
        """Odoo offers a report to everyone who may read the record, but its template may read more (a
        reminder letter reads accounting fields). Render it once as HTML, undone afterwards, so the assistant
        hears why now instead of getting a link that fails."""
        try:
            with self.env.cr.savepoint():
                report.with_env(self.env).render_qweb_html(record.ids)  # as the user
                raise _DryRun
        except _DryRun:
            pass
        except (AccessError, UserError) as e:  # Odoo 12 also refuses some reports with a UserError
            raise type(e)(_('The user cannot print "%(report)s": %(reason)s') % {'report': report.name,
                                                                                 'reason': error_text(e)}) from None

    def _render_report(self, model, record_id, report_name):
        """The PDF, rendered as the user when the link is opened (their access applies then)."""
        record = self._report_record(model, record_id)
        if report_name not in self._reports(model).mapped('report_name'):
            raise UserError(_('This report is no longer available to you.'))
        report = self._reports(model).filtered(lambda r: r.report_name == report_name)[:1]
        pdf, _kind = report.with_env(self.env).render_qweb_pdf(record.ids)  # as the user: their access applies
        return pdf, self._report_filename(report, record)

    @staticmethod
    def _report_filename(report, record):
        return ('%s - %s.pdf' % (report.name, record.display_name)).replace('/', '-')

    # ------------------------------------------------------------ upload (a temporary link)
    def _upload(self, model, record_id, name, text, draft, reason):
        draft = self._use_draft(draft)
        reason = self._check_reason(draft, reason)
        Model = self._check_writable(model)
        record = self._get_record(Model, record_id)
        record.check_access('write')
        if text is not None:  # a small text file: its content may come inline
            vals = {'name': name, 'text': text}
            if draft:
                return dict(self._draft(Model, 'attach', vals, record, old_values=False), reason=reason)
            return dict(self._attach(record, name, text.encode()), reason=reason)
        slot = self.env['adva.mcp.upload']._mint(record._name, record.id, name, direct=not draft, reason=reason)
        out = {'upload_url': '%s/adva_mcp/upload/%s' % (self._base_url(), slot.token), 'expires_in_minutes': SLOT_MINUTES,
               'how': 'Send the file once: PUT the bytes (curl -T <file> <upload_url>) or POST it as the multipart '
                      'field "file" (curl -F file=@<file> <upload_url>).'}
        if draft:
            out.update(self._draft(Model, 'attach', {'name': name, 'upload': slot.token}, record, old_values=False),
                       note='Upload the file to upload_url, then the user approves it at approve_url (they can '
                            'also pick the file there).')
        else:
            out['note'] = 'The file is attached as soon as it is uploaded; the upload answer says what was attached.'
        return dict(out, reason=reason)

    def _attach(self, record, name, raw, mimetype=None):
        with capture() as effects:
            att = self.env['ir.attachment'].create(dict({
                'name': name, 'datas_fname': name, 'datas': base64.b64encode(raw), 'res_model': record._name,
                'res_id': record.id}, **({'mimetype': mimetype} if mimetype else {})))
        return {'model': record._name, 'id': record.id, 'attachment_id': att.id, 'name': att.name,
                'mimetype': att.mimetype, 'size': att.file_size, 'effects': effects.as_dict(),
                'url': self._base_url() + self._record_path(record._name, record.id)}

    def _attach_slot(self, slot):
        """Attach a received slot to its record, as its owner (the current user)."""
        record = self._get_record(self._check_writable(slot.res_model), slot.res_id)
        record.check_access('write')
        taken = slot._take()
        if isinstance(taken, str):
            raise UserError(taken)
        raw, name, mime = taken
        return self._attach(record, name, raw, mime)

    def _draft_slot(self, draft):
        values = draft.values or {}
        token = values.get('upload') if isinstance(values.get('upload'), str) else next(
            (v['upload'] for v in values.values() if isinstance(v, dict) and 'upload' in v), None)
        return self.env['adva.mcp.upload']._for_token(token) if token else None

    @api.model
    def _apply_draft_attach(self, draft):
        slot = self._draft_slot(draft)
        if slot is not None:
            if not slot or slot.user_id != self.env.user:
                raise UserError(_('This upload is not available.'))
            return self._attach_slot(slot)
        record = self._get_record(self._check_writable(draft.res_model), draft.res_id)
        record.check_access('write')
        return self._attach(record, draft.values['name'], draft.values['text'].encode())

    @api.model
    def _draft_waiting_upload(self, draft):
        """The upload link when this draft still waits for its file (the page then offers to pick it)."""
        slot = self._draft_slot(draft) if draft.operation in ('attach', 'create', 'write') else None
        if slot and slot.state == 'empty' and slot.expires_at > fields.Datetime.now():
            return '/adva_mcp/upload/' + slot.token
        return None

    @api.model
    def _draft_lines_attach(self, draft):
        slot = self._draft_slot(draft)
        if slot is None:
            size = len((draft.values.get('text') or '').encode())
            state = fmt_size(size)
        elif not slot:
            state = _('Not available')
        elif slot.state == 'empty':
            state = _('Waiting for the file')
        else:
            state = _('%(size)s received (SHA-256 %(sum)s)') % {'size': fmt_size(slot.file_size), 'sum': slot.checksum[:12]}
        name = slot.filename if slot else draft.values.get('name')
        return [{'label': _('File'), 'current': '', 'proposed': name, 'changed_since': False},
                {'label': _('Content'), 'current': '', 'proposed': state, 'changed_since': False}]
