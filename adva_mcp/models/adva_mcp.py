import hashlib
import json
import re
import secrets
from datetime import timedelta

from werkzeug.datastructures import WWWAuthenticate
from werkzeug.exceptions import Unauthorized

from odoo import _, api, fields, models
from odoo.exceptions import AccessError
from odoo.fields import Command
from odoo.http import request
from odoo.addons.base.models.res_users import INDEX_SIZE, KEY_CRYPT_CONTEXT

SCOPE = 'adva_mcp'  # API key scope: OAuth tokens and manual MCP keys


def _record_name(env, model, res_id):
    """A record's name as the viewer may read it; '#id' when they may not (no sudo: an MCP administrator
    sees the log, not every record named in it)."""
    if not (model and res_id and model in env):
        return ''
    record = env[model].browse(res_id)
    try:
        return record.exists().display_name if record.has_access('read') else f'#{res_id}'
    except AccessError:
        return f'#{res_id}'


def _model_label(env, model):
    """A model as users read it ("Contact"), in their language; the technical name if unknown."""
    if not model:
        return ''
    found = env['ir.model'].sudo()._get(model)
    return found.name if found else model

PARAM = 'adva_mcp.'  # ir.config_parameter prefix
# Old tool names, still accepted in calls; tools/list shows only the new ones.
TOOL_ALIASES = {'attachment': 'odoo_attachment', 'chatter': 'odoo_chatter'}
WRITE_MODES = [
    ('read', 'Read only'),
    ('draft', 'Always as a draft'),
    ('model', 'The assistant decides'),
]


def sha256(value):
    return hashlib.sha256(value.encode()).hexdigest()


class AdvaMcpProfile(models.Model):
    _name = 'adva.mcp.profile'
    _description = 'MCP Data Profile'
    _order = 'name'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    model_mode = fields.Selection([
        ('listed', 'Only the listed models'),
        ('except', 'All except the listed models'),
        ('all', 'All models'),
    ], string='Models', default='all', required=True,
        help='What the assistant may read. Never more than the user can see in Odoo.')
    model_ids = fields.Many2many(
        'ir.model', 'adva_mcp_profile_model_rel', 'profile_id', 'model_id',
        string='Listed Models', domain=[('transient', '=', False)],
        help='With "Only the listed", links to other models show just the record name. Users, companies, '
             'currencies, countries and languages stay readable as in Odoo.')
    user_ids = fields.One2many('res.users', 'adva_mcp_profile_id', string='Users')
    write_mode = fields.Selection(
        WRITE_MODES, string='Changes', default='draft', required=True,
        help='Always as a draft: the user approves each change in Odoo. The assistant decides: '
             'it saves what it is sure of and drafts the rest. Messages to people are always drafts.')


class ResUsers(models.Model):
    _inherit = 'res.users'

    adva_mcp_profile_id = fields.Many2one(
        'adva.mcp.profile', string='MCP Data Profile', ondelete='set null', index='btree_not_null',
        help='What this user\'s AI assistant may read and change. Empty: the default in MCP settings.')

    def _adva_mcp_profile(self):
        self.ensure_one()
        if self.adva_mcp_profile_id:
            return self.adva_mcp_profile_id
        default_id = int(self.env['ir.config_parameter'].sudo().get_param(PARAM + 'default_profile_id') or 0)
        return self.env['adva.mcp.profile'].sudo().browse(default_id).exists()

    def _adva_mcp_write_mode(self):
        profile = self._adva_mcp_profile()
        if profile:
            return profile.write_mode
        mode = self.env['ir.config_parameter'].sudo().get_param(PARAM + 'write_mode')
        return mode if mode in dict(WRITE_MODES) else 'draft'


class AdvaMcpLog(models.Model):
    _name = 'adva.mcp.log'
    _description = 'MCP Call Log'
    _order = 'id desc'
    _log_access = False

    create_date = fields.Datetime(readonly=True, default=fields.Datetime.now, index=True)
    user_id = fields.Many2one('res.users', readonly=True, index=True, ondelete='cascade')
    method = fields.Char(readonly=True)
    tool = fields.Char(readonly=True, index=True)
    model = fields.Char(readonly=True)
    status = fields.Selection([('ok', 'Done'), ('denied', 'Refused'), ('error', 'Failed')], readonly=True)
    is_draft = fields.Boolean('Draft', readonly=True)
    summary = fields.Char('What Happened', compute='_compute_summary')
    duration_ms = fields.Integer('Duration (ms)', readonly=True)
    ip = fields.Char('IP', readonly=True)
    client = fields.Char(readonly=True)
    arguments = fields.Text(readonly=True)
    message = fields.Text(readonly=True)
    reason = fields.Text(readonly=True, help='Why the assistant said a direct change was safe without approval.')
    res_model = fields.Char('Record Model', readonly=True)
    res_id = fields.Integer('Record ID', readonly=True)
    effects = fields.Json(readonly=True, help='What the change set off, as recorded: records created, '
                                              'changed or deleted, emails queued and external calls.')
    effects_text = fields.Text('What Changed', compute='_compute_effects_text')

    @api.depends('method', 'tool', 'model', 'res_model', 'res_id', 'is_draft', 'client')
    def _compute_summary(self):
        for log in self:
            log.summary = log._summary()

    def _summary(self):
        """One line an administrator reads without knowing MCP or Odoo's technical names."""
        what = _model_label(self.env, self.res_model or self.model)
        name = _record_name(self.env, self.res_model, self.res_id)
        if name:
            what = f'{what}: {name}'
        if self.method == 'initialize':
            return _('Connected (%s)', self.client) if self.client else _('Connected')
        if self.method == 'prompts/get':
            return _('Used the skill "%s" as a command', self.tool)
        if self.method == 'upload/saved':
            return _('Saved %(record)s with uploaded content', record=what)
        if self.method == 'upload/attached':
            return _('Attached "%(file)s" to %(record)s', file=self.message, record=what)
        if self.method == 'file/download' and self.status != 'ok':
            return _('Could not download a file of %s', what)
        if self.method == 'file/download':
            return _('Downloaded "%(file)s" (%(record)s)', file=self.message, record=what)
        if self.method == 'draft/approve':
            return _('Approved a draft: %s', what)
        if self.method == 'draft/reject':
            return _('Rejected a draft: %s', what)
        verbs = {
            'odoo_models': _('Looked for what it can read'),
            'odoo_browse': _('Read %s', what),
            'odoo_create': _('Prepared a new %s (draft)', what) if self.is_draft else _('Created %s', what),
            'odoo_write': _('Prepared a change to %s (draft)', what) if self.is_draft else _('Changed %s', what),
            'skill': _('Looked at the skills'),
            'odoo_diagnose': _('Looked into how Odoo works: %s', what) if what else _('Looked into how Odoo works'),
            'odoo_attachment': self._attachment_summary(what),
            'odoo_chatter': self._chatter_summary(what),
        }
        return verbs.get(TOOL_ALIASES.get(self.tool, self.tool)) or self.tool or self.method

    def _argument(self, key):
        try:
            return json.loads(self.arguments or '{}').get(key)
        except (ValueError, AttributeError):
            return None

    def _attachment_summary(self, what):
        action, res_id = self._argument('action'), self._argument('id')
        if self.model and not self.res_id and isinstance(res_id, int) and action in ('list', 'report'):
            what = f'{what}: {_record_name(self.env, self.model, res_id)}'
        if action == 'upload':
            return _('Prepared a file for %s (draft)', what) if self.is_draft else _('Attached a file to %s', what)
        if action == 'report':
            return _('Printed a report of %s', what)
        if action == 'download':
            return _('Asked for a file')
        return _('Listed the files of %s', what) if self.model else _('Searched the files')

    def _chatter_summary(self, what):
        kind = self._argument('kind')
        if kind == 'direct':
            to = _record_name(self.env, 'res.users', self.res_id) if self.res_id else ''
            return _('Prepared a message to %s (draft)', to) if self.is_draft else _('Sent a message to %s', to)
        label = {'message': _('a message'), 'note': _('a note'), 'activity': _('an activity')}.get(kind, _('a message'))
        if self.is_draft:
            return _('Prepared %(what)s on %(record)s (draft)', what=label, record=what)
        return _('Wrote %(what)s on %(record)s', what=label, record=what)

    @api.depends('effects')
    def _compute_effects_text(self):
        for log in self:
            log.effects_text = self.env['adva.mcp.tools']._effects_text(log.effects) if log.effects else False

    @api.autovacuum
    def _gc_old_logs(self):
        days = int(self.env['ir.config_parameter'].sudo().get_param(PARAM + 'log_days') or 0) or 90
        self.sudo().search([('create_date', '<', fields.Datetime.now() - timedelta(days=days))]).unlink()
        # Each OAuth login is an API key; drop the expired ones so the user's list stays short.
        expired = self.env['adva.mcp.key.expiry'].sudo().search([('expires_at', '<', fields.Datetime.now())])
        if expired:
            self.env.cr.execute('DELETE FROM res_users_apikeys WHERE id IN %s', [tuple(expired.mapped('key_id'))])
            expired.unlink()


class AdvaMcpKeyExpiry(models.Model):
    """Odoo 16 API keys never expire (expiry came in 18): when each OAuth login key ends, kept here."""
    _name = 'adva.mcp.key.expiry'
    _description = 'MCP Login Expiry'

    key_id = fields.Integer(required=True, index=True)
    expires_at = fields.Datetime(required=True)

    @api.model
    def _generate(self, user, name, expires_at):
        Keys = self.env['res.users.apikeys'].with_user(user).sudo()
        key = Keys._generate(SCOPE, name)
        self.env.cr.execute('SELECT id FROM res_users_apikeys WHERE user_id = %s AND scope = %s ORDER BY id DESC LIMIT 1',
                            [user.id, SCOPE])
        self.sudo().create({'key_id': self.env.cr.fetchone()[0], 'expires_at': expires_at})
        return key

    @api.model
    def _check(self, key):
        """The user id of a valid key of scope adva_mcp or a general key, as Odoo checks it; an expired login is
        refused. Mirrors res.users.apikeys._check_credentials, which does not say which key matched."""
        self.env.cr.execute('''
            SELECT k.id, k.user_id, k.key FROM res_users_apikeys k JOIN res_users u ON u.id = k.user_id
            WHERE u.active AND k.index = %s AND (k.scope IS NULL OR k.scope = %s)''', [key[:INDEX_SIZE], SCOPE])
        for key_id, user_id, stored in self.env.cr.fetchall():
            if KEY_CRYPT_CONTEXT.verify(key, stored):
                ends = self.sudo().search([('key_id', '=', key_id)], limit=1).expires_at
                return None if ends and ends < fields.Datetime.now() else user_id
        return None


class AdvaMcpOauthClient(models.Model):
    _name = 'adva.mcp.oauth.client'
    _description = 'MCP OAuth Client'
    _order = 'id desc'

    name = fields.Char(required=True)
    client_id = fields.Char(required=True, readonly=True, index=True, copy=False,
                            default=lambda self: secrets.token_urlsafe(24))
    redirect_uris = fields.Text(required=True, help='One URL per line.')
    active = fields.Boolean(default=True, help='Archive to stop this client from logging in.')
    last_login = fields.Datetime(readonly=True)
    registration_ip = fields.Char('Registered From', readonly=True)

    _sql_constraints = [('client_id_uniq', 'unique(client_id)', 'Client ID must be unique.')]

    @api.autovacuum
    def _gc_unused_clients(self):
        # Dynamic registration is public: drop clients nobody logged in with.
        self.sudo().with_context(active_test=False).search([
            ('last_login', '=', False), ('create_date', '<', fields.Datetime.now() - timedelta(days=7)),
        ]).unlink()


class AdvaMcpOauthCode(models.Model):
    _name = 'adva.mcp.oauth.code'
    _description = 'MCP OAuth Authorization Code'
    _log_access = False

    code_hash = fields.Char(required=True, index=True)
    client_id = fields.Many2one('adva.mcp.oauth.client', required=True, ondelete='cascade')
    user_id = fields.Many2one('res.users', required=True, ondelete='cascade')
    redirect_uri = fields.Char(required=True)
    code_challenge = fields.Char(required=True)
    expires_at = fields.Datetime(required=True)

    @api.model
    def _issue(self, client, user, redirect_uri, code_challenge):
        code = secrets.token_urlsafe(32)
        self.sudo().create({
            'code_hash': sha256(code), 'client_id': client.id, 'user_id': user.id,
            'redirect_uri': redirect_uri, 'code_challenge': code_challenge,
            'expires_at': fields.Datetime.now() + timedelta(minutes=5),
        })
        return code

    @api.model
    def _consume(self, code):
        """The live code record for *code*, deleted so it works only once."""
        rec = self.sudo().search([('code_hash', '=', sha256(code or ''))], limit=1)
        if not rec:
            return None
        data = {
            'client': rec.client_id, 'user': rec.user_id, 'redirect_uri': rec.redirect_uri,
            'code_challenge': rec.code_challenge, 'expires_at': rec.expires_at,
        }
        rec.unlink()
        return data if data['expires_at'] > fields.Datetime.now() else None

    @api.autovacuum
    def _gc_expired(self):
        self.sudo().search([('expires_at', '<', fields.Datetime.now())]).unlink()


class AdvaMcpDraft(models.Model):
    _name = 'adva.mcp.draft'
    _description = 'MCP Draft Change'
    _order = 'id desc'

    token = fields.Char(required=True, index=True, readonly=True, copy=False,
                        default=lambda self: secrets.token_urlsafe(24))
    user_id = fields.Many2one('res.users', required=True, readonly=True, ondelete='cascade', index=True)
    res_model = fields.Char(required=True, readonly=True)
    res_id = fields.Integer(readonly=True, help='Empty for a new record; after approval, the record.')
    operation = fields.Selection([('create', 'New'), ('write', 'Change'), ('attach', 'Attach a file'),
                                  ('message', 'Message'), ('note', 'Note'), ('activity', 'Activity'),
                                  ('direct', 'Direct message')],
                                 required=True, readonly=True)
    model_name = fields.Char('Of', compute='_compute_names')
    record_name = fields.Char('Record', compute='_compute_names')
    values = fields.Json(required=True, readonly=True)
    old_values = fields.Json(readonly=True, help='The record when the draft was made, to show what changed since.')
    state = fields.Selection([('pending', 'Waiting for approval'), ('done', 'Approved'),
                              ('rejected', 'Rejected')], default='pending', required=True, readonly=True)
    effects = fields.Json(readonly=True)

    _sql_constraints = [('token_uniq', 'unique(token)', 'Draft token must be unique.')]

    @api.depends('res_model', 'res_id')
    def _compute_names(self):
        for draft in self:
            draft.model_name = _model_label(self.env, draft.res_model)
            draft.record_name = _record_name(self.env, draft.res_model, draft.res_id) or ''

    @api.autovacuum
    def _gc_old_drafts(self):
        self.sudo().search([('state', '=', 'pending'),
                            ('create_date', '<', fields.Datetime.now() - timedelta(days=7))]).unlink()


class AdvaMcpDownload(models.Model):
    """A short-lived link to one file or report, for MCP clients to download with any HTTP tool.

    The token is the only key, so it is random, expires in minutes and serves only what its user may read at
    the moment of the download (checked again then).
    """
    _name = 'adva.mcp.download'
    _description = 'MCP Download Link'
    _log_access = False

    token = fields.Char(required=True, index=True, default=lambda self: secrets.token_urlsafe(32))
    user_id = fields.Many2one('res.users', required=True, ondelete='cascade')
    attachment_id = fields.Many2one('ir.attachment', ondelete='cascade')
    res_model = fields.Char()
    res_id = fields.Integer()
    report_name = fields.Char()
    expires_at = fields.Datetime(required=True, default=lambda self: fields.Datetime.now() + timedelta(minutes=15))

    @api.autovacuum
    def _gc_expired(self):
        self.sudo().search([('expires_at', '<', fields.Datetime.now())]).unlink()


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    adva_mcp_default_profile_id = fields.Many2one(
        'adva.mcp.profile', string='Default MCP Data Profile',
        config_parameter=PARAM + 'default_profile_id',
        help='Applies to MCP users without their own profile. Empty: no limit '
             'beyond Odoo access rights.')
    adva_mcp_token_days = fields.Integer(
        'MCP Login Lasts (days)', config_parameter=PARAM + 'token_days', default=30,
        help='How long an OAuth login stays valid before the assistant must log in again.')
    adva_mcp_write_mode = fields.Selection(
        WRITE_MODES, string='Default MCP Changes', config_parameter=PARAM + 'write_mode', default='draft',
        help='For MCP users without a data profile. A profile sets its own.')
    adva_mcp_excluded_model_ids = fields.Many2many(
        'ir.model', 'adva_mcp_settings_excluded_model_rel', string='Models Never Served',
        help='Models no assistant reads or changes over MCP, for any user (e.g. payroll of a custom app).')
    adva_mcp_excluded_field_ids = fields.Many2many(
        'ir.model.fields', 'adva_mcp_settings_excluded_field_rel', string='Fields Never Served',
        help='Fields no assistant reads, searches or changes over MCP, for any user (e.g. a product cost).')
    adva_mcp_diagnose_group_ids = fields.Many2many(
        'res.groups', 'adva_mcp_settings_diagnose_group_rel', string='Diagnose Tool: Groups',
        help='Users of these groups get the odoo_diagnose tool: their assistant can explain how Odoo behaves '
             '(what a field computes, what a button or method does, where an error comes from, why a record '
             'cannot be opened) from the code of installed modules, without showing the code. Empty: nobody.')
    adva_mcp_log_days = fields.Integer(
        'Keep MCP Logs (days)', config_parameter=PARAM + 'log_days', default=90)
    adva_mcp_dcr = fields.Boolean(
        'Self-registration of AI clients', config_parameter=PARAM + 'dcr',
        help='Let AI clients (Claude, ChatGPT...) register themselves when a user '
             'connects. Off: an administrator creates each client in MCP > OAuth Clients.')


    def get_values(self):
        res = super().get_values()
        Tools = self.env['adva.mcp.tools']
        res['adva_mcp_excluded_model_ids'] = [Command.set(
            self.env['ir.model'].search([('model', 'in', Tools._setting_list('excluded_models'))]).ids)]
        found = self.env['ir.model.fields']
        for path in Tools._setting_list('excluded_fields'):
            model, _sep, name = path.rpartition('.')
            found |= found._get(model, name)
        res['adva_mcp_excluded_field_ids'] = [Command.set(found.ids)]
        group_ids = [int(i) for i in Tools._setting_list('diagnose_groups') if i.isdigit()]
        res['adva_mcp_diagnose_group_ids'] = [Command.set(self.env['res.groups'].browse(group_ids).exists().ids)]
        return res

    def set_values(self):
        super().set_values()
        # Stored by technical name, not id: survives reinstalling the app that owns the model.
        params = self.env['ir.config_parameter'].sudo()
        params.set_param(PARAM + 'excluded_models', ','.join(self.adva_mcp_excluded_model_ids.mapped('model')))
        params.set_param(PARAM + 'excluded_fields',
                       ','.join(f'{f.model}.{f.name}' for f in self.adva_mcp_excluded_field_ids))
        params.set_param(PARAM + 'diagnose_groups', ','.join(map(str, self.adva_mcp_diagnose_group_ids.ids)))


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    @classmethod
    def _auth_method_adva_mcp(cls):
        """auth='adva_mcp': a bearer API key of scope adva_mcp (what OAuth gives) or a general API key, checked
        by Odoo; else 401 telling the client where to log in (RFC 9728). Odoo 16 has no bearer auth method of
        its own; it dispatches ``auth='<name>'`` to ``_auth_method_<name>``."""
        header = request.httprequest.headers.get('Authorization') or ''
        match = re.match(r'^bearer\s+(\S+)$', header.strip(), re.I)
        uid = match and request.env['adva.mcp.key.expiry']._check(match.group(1))
        if not uid:
            base = request.env['ir.config_parameter'].sudo().get_param('web.base.url', '').rstrip('/')
            params = {'resource_metadata': f'{base}/.well-known/oauth-protected-resource/adva_mcp'}
            if match:
                params['error'] = 'invalid_token'
            raise Unauthorized(www_authenticate=WWWAuthenticate('Bearer', params))
        request.update_env(user=uid)
