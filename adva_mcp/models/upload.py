"""One-shot upload slot: the file goes to a temporary link, never through the assistant's arguments.

A random token, its owner, 15 minutes;
the bytes arrive once by PUT or POST (raw body or a multipart "file") and are
claimed atomically, so a retry cannot attach twice; a SHA-256 is kept. Then the
file is attached: when the user approves the draft, or right away when the
assistant chose a direct change (with its reason).
"""
import hashlib
import os
import uuid
from datetime import timedelta

from odoo import api, fields, models
from odoo.tools.binary import BinaryBytes

SLOT_MINUTES = 15


def fmt_size(n):
    n = int(n or 0)
    if n < 1024:
        return f'{n} B'
    if n < 1024 * 1024:
        return f'{n / 1024:.1f} KB'
    return f'{n / 1024 / 1024:.1f} MB'


class AdvaMcpUpload(models.Model):
    _name = 'adva.mcp.upload'
    _description = 'MCP Upload Slot'
    _order = 'id desc'

    token = fields.Char(required=True, index=True, readonly=True, default=lambda self: uuid.uuid4().hex)
    user_id = fields.Many2one('res.users', required=True, ondelete='cascade', index=True, readonly=True)
    res_model = fields.Char(required=True, readonly=True)
    res_id = fields.Integer(readonly=True, help='Empty when the content is for a record still to be created.')
    field_name = fields.Char(readonly=True, help='When the content fills a field of odoo_create / odoo_write.')
    pending = fields.Json(readonly=True, help='The odoo_create / odoo_write call that runs when the content arrives '
                                              '(direct changes only).')
    filename = fields.Char(readonly=True)
    mimetype = fields.Char(readonly=True)
    file_size = fields.Integer(readonly=True)
    checksum = fields.Char(readonly=True, help='SHA-256 of the received bytes.')
    data = fields.Binary(attachment=True, readonly=True)
    state = fields.Selection([('empty', 'Waiting for the file'), ('received', 'Received'), ('consumed', 'Attached')],
                             default='empty', required=True, index=True, readonly=True)
    direct = fields.Boolean(readonly=True, help='Attach as soon as the file arrives (the assistant chose no draft).')
    reason = fields.Text(readonly=True)
    expires_at = fields.Datetime(required=True, index=True, readonly=True,
                                 default=lambda self: fields.Datetime.now() + timedelta(minutes=SLOT_MINUTES))

    @api.model
    def _mint(self, res_model, res_id, filename, direct=False, reason=None, field_name=None, pending=None):
        return self.sudo().create({
            'user_id': self.env.uid, 'res_model': res_model, 'res_id': res_id or 0,
            'filename': os.path.basename((filename or '').strip()) or 'upload.bin',
            'direct': direct, 'reason': reason, 'field_name': field_name, 'pending': pending})

    @api.model
    def _for_token(self, token):
        if not (isinstance(token, str) and len(token) == 32 and all(c in '0123456789abcdef' for c in token)):
            return self.browse()
        return self.sudo().search([('token', '=', token)], limit=1)

    def _receive(self, raw, mimetype='', filename=''):
        """Store the one upload. Returns an error text, or None."""
        self.ensure_one()
        if not raw:
            return 'Empty body.'
        now = fields.Datetime.now()
        # Atomic claim: only one request can move an empty, live slot to received.
        self.env.cr.execute(
            f"UPDATE {self._table} SET state = 'received' WHERE id = %s AND state = 'empty' AND expires_at > %s "
            "RETURNING id", (self.id, now))
        if not self.env.cr.fetchone():
            self.invalidate_recordset()
            return {'received': 'A file was already uploaded to this link.',
                    'consumed': 'This upload was already used.'}.get(self.state, 'This upload link has expired.')
        self.invalidate_recordset()
        vals = {'data': BinaryBytes(raw), 'file_size': len(raw), 'checksum': hashlib.sha256(raw).hexdigest(),
                'mimetype': (mimetype or '').split(';')[0].strip()[:128] or False}
        if os.path.basename(filename or ''):
            vals['filename'] = os.path.basename(filename)
        self.sudo().write(vals)
        return None

    def _take(self):
        """(bytes, filename, mimetype) of a received slot, consumed atomically; or an error text."""
        self.ensure_one()
        self.env.cr.execute(
            f"UPDATE {self._table} SET state = 'consumed' WHERE id = %s AND state = 'received' RETURNING id",
            (self.id,))
        if not self.env.cr.fetchone():
            self.invalidate_recordset()
            return {'empty': 'No file has been uploaded yet.',
                    'consumed': 'This upload was already used.'}.get(self.state, 'This upload is not available.')
        self.invalidate_recordset()
        raw = self.sudo().data
        raw = raw.content if hasattr(raw, 'content') else bytes(raw or b'')  # v20: a binary value
        name, mime = self.filename, self.mimetype
        self.sudo().write({'data': False})
        return raw, name, mime

    @api.autovacuum
    def _gc_old(self):
        self.sudo().search([('expires_at', '<', fields.Datetime.now() - timedelta(days=1))]).unlink()
