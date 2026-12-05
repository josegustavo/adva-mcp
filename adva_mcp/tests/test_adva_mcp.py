import base64

import requests
import re
import hashlib
import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import HOST
from odoo.tools import config

from ..models.adva_mcp import token_urlsafe
from ..models.effects import capture
from ..models.form_rules import _Unknown, domain_true


class McpCase(HttpCase):
    """Odoo 12's HttpCase has no class-level environment, and its url_open takes no headers and always
    follows redirects; MCP clients need both."""

    def login(self, user):
        """A live OAuth login for *user*, as the token endpoint gives it."""
        client = self.env['adva.mcp.oauth.client'].create({'name': 'Test AI', 'redirect_uris': 'http://127.0.0.1/cb'})
        return self.env['adva.mcp.token']._issue(user, client, 30)

    @staticmethod
    def server(path):
        """The test server's URL of *path* (Odoo 12's tests.common.PORT is read before --http-port applies)."""
        return 'http://%s:%s%s' % (HOST, config['http_port'], path)

    def url_open(self, url, data=None, headers=None, allow_redirects=True, timeout=30):
        if url.startswith('/'):
            url = self.server(url)
        if data:
            return self.opener.post(url, data=data, headers=headers, allow_redirects=allow_redirects, timeout=timeout)
        return self.opener.get(url, headers=headers, allow_redirects=allow_redirects, timeout=timeout)

    def path(self, url):
        """The path of a link the module gave (its base URL is web.base.url, not the test server)."""
        return '/adva_mcp' + url.split('/adva_mcp', 1)[1]


@tagged('post_install', '-at_install')
class TestAdvaMcp(McpCase):

    def setUp(self):
        super().setUp()
        self.user = new_test_user(self.env, 'mcp_tester', lang='en_US', password='mcp_tester',
                                  groups='base.group_user,base.group_partner_manager,adva_mcp.group_adva_mcp_user')
        self.key = self.login(self.user)
        self.partner = self.env['res.partner'].create({'name': 'MCP Test Partner'})

    def rpc(self, method, params=None, key=None):
        res = self.url_open('/adva_mcp', data=json.dumps(
            {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}}),
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer %s' % (key or self.key)})
        return res

    def call(self, tool, **arguments):
        result = self.rpc('tools/call', {'name': tool, 'arguments': arguments}).json()['result']
        return result['isError'], result['content'][0]['text']

    def browse(self, **arguments):
        error, text = self.call('odoo_browse', **arguments)
        self.assertFalse(error, text)
        return json.loads(text)

    def test_protocol_and_tools(self):
        init = self.rpc('initialize', {'protocolVersion': '2025-06-18', 'clientInfo': {'name': 't'}}).json()
        self.assertEqual(init['result']['protocolVersion'], '2025-06-18')
        names = {t['name'] for t in self.rpc('tools/list').json()['result']['tools']}
        self.assertEqual(names, {'odoo_models', 'odoo_browse', 'odoo_create', 'odoo_write', 'skill',
                                 'odoo_attachment', 'odoo_chatter'})
        self.assertFalse(self.call('attachment', action='list', query='x')[0], 'the old name still works')
        one = [['id', '=', self.partner.id]]
        out = self.browse(model='res.partner', domain=one, fields=['name'])
        self.assertEqual((out['count'], out['rows'][0]['name']), (1, 'MCP Test Partner'))
        self.assertNotIn('rows', self.browse(model='res.partner', domain=one, limit=0))
        groups = self.browse(model='res.partner', domain=one, groupby=['is_company'], orderby='__count desc')['groups']
        self.assertEqual(groups, [{'is_company': False, 'count': 1}])
        by_creator = self.browse(model='res.partner', domain=one, groupby=['create_uid'], aggregates=['id:count'])
        self.assertEqual(by_creator['groups'][0]['create_uid']['id'], self.env.uid, 'a link groups as id and name')
        self.assertEqual(by_creator['groups'][0]['id:count'], 1)
        self.assertIn('name', self.browse(model='res.partner', describe=True, limit=0)['describe'])
        self.partner.message_post(body='Hello from the chatter', message_type='comment')
        record = self.browse(model='res.partner', record=self.partner.id, thread=True, fields=['name'], limit=0)['record']
        self.assertIn('Hello from the chatter', record['thread'][0]['body'])
        self.assertTrue(self.env['adva.mcp.log'].with_context(lang='en_US').search([('user_id', '=', self.user.id), ('tool', '=', 'odoo_browse')]))

    def test_never_served(self):
        self.assertTrue(self.call('odoo_browse', model='ir.config_parameter')[0])
        self.assertTrue(self.call('odoo_browse', model='mail.followers')[0])
        self.assertTrue(self.call('odoo_browse', model='res.users', fields=['password'])[0])
        self.assertNotIn('password', self.browse(model='res.users', describe=True, limit=0)['describe'])
        self.assertTrue(self.call('odoo_browse', model='res.users', domain=[['password', '!=', False]])[0])
        # searches that skip the user's access rules (Odoo 12 has no 'any' operators: the ORM refuses them)
        self.assertTrue(self.call('odoo_browse', model='res.partner', domain=[['message_ids', 'any!', []]])[0])
        self.assertTrue(self.call('odoo_browse', model='res.partner', domain=[['message_ids.body', 'ilike', 'x']])[0])
        # activity_ids skips access rules on activities (auto_join): end there, never go through
        self.browse(model='res.partner', domain=[['activity_ids', '!=', False]], limit=0)
        self.assertTrue(self.call('odoo_browse', model='res.partner', domain=[['activity_ids.summary', '=', 'x']])[0])

    def admin_browse(self, **arguments):
        admin = self.env.ref('base.user_admin')
        admin.groups_id |= self.env.ref('adva_mcp.group_adva_mcp_user')
        result = self.rpc('tools/call', {'name': 'odoo_browse', 'arguments': arguments},
                          key=self.login(admin)).json()['result']
        return result['isError'], None if result['isError'] else json.loads(result['content'][0]['text'])

    def test_admin_fields_never_served(self):
        # as any app declares a setting in code: fields.Char(groups='base.group_system')
        self.patch(self.env['res.partner']._fields['ref'], 'groups', 'base.group_system')
        self.assertNotIn('ref', self.admin_browse(model='res.partner', describe=True, limit=0)[1]['describe'])
        self.assertTrue(self.admin_browse(model='res.partner', fields=['ref'])[0])

    def test_any_model_by_its_permissions(self):
        """Models of any app or custom ones are served by their permissions, never by name."""
        def custom_model(model, group):
            ir_model = self.env['ir.model'].create({'name': model, 'model': model})
            self.addCleanup(ir_model.unlink)  # custom models stay in the registry after rollback
            self.env['ir.model.access'].create({'name': model, 'model_id': ir_model.id,
                                                'group_id': self.env.ref(group).id, 'perm_read': True,
                                                'perm_write': True, 'perm_create': True, 'perm_unlink': True})
            return ir_model
        gadget = custom_model('x_gadget', 'base.group_user')
        self.env['x_gadget'].create({'x_name': 'Widget'})
        custom_model('x_vault', 'base.group_system')
        self.env['x_vault'].create({'x_name': 'Config'})
        call = self.admin_browse
        error, out = call(model='x_gadget', fields=['x_name'])
        self.assertFalse(error)
        self.assertEqual(out['rows'][0]['x_name'], 'Widget')
        self.assertTrue(call(model='x_vault')[0], 'admin-only models are configuration, even for an admin')

    def test_profile_limits_models(self):
        profile = self.env['adva.mcp.profile'].create({
            'name': 'Contacts only', 'model_mode': 'listed',
            'model_ids': [(6, 0, self.env['ir.model']._get('res.partner').ids)],
            'user_ids': [(6, 0, self.user.ids)]})
        self.browse(model='res.partner', limit=0)
        error, text = self.call('odoo_browse', model='res.partner.bank', limit=0)
        self.assertTrue(error)
        self.assertIn('not available', text)
        # a path through a blocked model is refused too
        self.assertTrue(self.call('odoo_browse', model='res.partner', limit=0,
                                  domain=[['bank_ids.acc_number', '=', 'x']])[0])
        # a related field through a blocked model is hidden too
        bank_number = self.env['ir.model.fields'].create({
            'model_id': self.env['ir.model']._get('res.partner').id, 'name': 'x_bank_number',
            'ttype': 'char', 'related': 'bank_ids.acc_number', 'field_description': 'Bank number'})
        self.addCleanup(bank_number.unlink)  # custom fields stay in the registry after rollback
        self.assertNotIn('x_bank_number', self.browse(model='res.partner', describe=True, limit=0)['describe'])
        profile.model_mode = 'except'
        self.assertTrue(self.call('odoo_browse', model='res.partner', limit=0)[0])

    def test_unauthorized_points_to_oauth(self):
        res = self.rpc('ping', key='wrong')
        self.assertEqual(res.status_code, 401)
        self.assertIn('/.well-known/oauth-protected-resource/adva_mcp', res.headers['WWW-Authenticate'])
        outsider = new_test_user(self.env, 'no_mcp', lang='en_US', groups='base.group_user')
        self.assertEqual(self.rpc('ping', key=self.login(outsider)).status_code, 403)

    def test_record_links_open_in_odoo_12(self):
        """Odoo 12 has no /odoo/<model>/<id>: links the assistant gives use the web client's own format."""
        self.set_mode('model')
        out = json.loads(self.call('odoo_write', model='res.partner', id=self.partner.id, values={'website': 'https://l.example'},
                                   draft=False, reason='The user asked to set this website on this contact.')[1])
        self.assertIn('/web#id=%s&model=res.partner' % self.partner.id, out['url'])
        self.assertNotIn('/odoo/', out['url'])

    def test_login_expiry_and_refusal(self):
        """Odoo 12 has no API keys: our own logins end on their date, can be deleted, and only the hash is kept."""
        Token = self.env['adva.mcp.token']
        live, old = self.login(self.user), self.login(self.user)
        stored = Token.search([('user_id', '=', self.user.id)])
        self.assertNotIn(live, stored.mapped('token_hash'), 'only the hash of a token is stored')
        Token.search([('token_hash', '=', hashlib.sha256(old.encode()).hexdigest())]).expires_at = \
            fields.Datetime.now() - timedelta(days=1)
        self.assertEqual(self.rpc('ping', key=live).status_code, 200)
        res = self.rpc('ping', key=old)
        self.assertEqual(res.status_code, 401, 'an expired login is refused')
        self.assertIn('error="invalid_token"', res.headers.get('WWW-Authenticate', ''))
        self.assertIn('resource_metadata=', res.headers['WWW-Authenticate'])
        self.assertNotIn('invalid_token', self.url_open('/adva_mcp', data='{}', headers={
            'Content-Type': 'application/json'}).headers['WWW-Authenticate'], 'no token sent: no token error')
        Token._gc_expired()
        self.assertFalse(Token.search([('expires_at', '<', fields.Datetime.now())]), 'expired logins removed')
        # the user sees only their own logins and disconnects an assistant by deleting its login
        other = new_test_user(self.env, 'mcp_other', lang='en_US',
                              groups='base.group_user,adva_mcp.group_adva_mcp_user')
        self.login(other)
        mine = Token.sudo(self.user).search([])
        self.assertEqual(mine.mapped('user_id'), self.user)
        Token.sudo(self.user).search([]).unlink()
        self.assertEqual(self.rpc('ping', key=live).status_code, 401, 'a deleted login no longer works')
        self.assertEqual(self.rpc('ping', key=self.key).status_code, 401)
        # an archived user's logins stop working too
        key = self.login(other)
        other.active = False
        self.assertEqual(self.rpc('ping', key=key).status_code, 401)

    def test_oauth_flow(self):
        meta = self.url_open('/.well-known/oauth-authorization-server/adva_mcp').json()
        redirect = 'http://127.0.0.1/callback'
        reg = self.url_open(self.path(meta['registration_endpoint']), data=json.dumps(
            {'client_name': 'Test AI', 'redirect_uris': [redirect]}),
            headers={'Content-Type': 'application/json'})
        self.assertEqual(reg.status_code, 201)
        client_id = reg.json()['client_id']
        verifier = token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        self.authenticate('mcp_tester', 'mcp_tester')
        params = {'client_id': client_id, 'redirect_uri': 'http://127.0.0.1:5555/callback',
                  'response_type': 'code', 'state': 'xyz', 'code_challenge': challenge,
                  'code_challenge_method': 'S256'}
        page = self.url_open('/adva_mcp/oauth/authorize?' + urlencode(params))
        self.assertIn('Test AI', page.text)
        params['csrf_token'] = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        res = self.url_open('/adva_mcp/oauth/authorize', data=dict(params, decision='allow'),
                            allow_redirects=False)
        query = parse_qs(urlsplit(res.headers['Location']).query)
        self.assertEqual(query['state'], ['xyz'])
        token_args = {'grant_type': 'authorization_code', 'code': query['code'][0], 'client_id': client_id,
                      'redirect_uri': params['redirect_uri'], 'code_verifier': 'wrong'}
        self.assertEqual(self.url_open(self.path(meta['token_endpoint']), data=token_args).status_code, 400)
        # a failed exchange burns the code, so ask for a new one
        res = self.url_open('/adva_mcp/oauth/authorize', data=dict(params, decision='allow'),
                            allow_redirects=False)
        token_args['code'] = parse_qs(urlsplit(res.headers['Location']).query)['code'][0]
        token_args['code_verifier'] = verifier
        # an unregistered redirect never leaves the server
        bad = self.url_open('/adva_mcp/oauth/authorize?' + urlencode(dict(params, redirect_uri='https://evil.test/cb')),
                            allow_redirects=False)
        self.assertEqual(bad.status_code, 400)
        self.opener.cookies.clear()  # the token endpoint needs no session
        token = self.url_open(self.path(meta['token_endpoint']), data=token_args).json()['access_token']
        self.assertEqual(self.rpc('ping', key=token).json()['result'], {})

    # ------------------------------------------------------------ writes
    def set_mode(self, mode):
        self.env['adva.mcp.profile'].create({'name': mode, 'model_mode': 'all', 'write_mode': mode,
                                             'user_ids': [(6, 0, self.user.ids)]})

    def approve(self, url, decision='approve'):
        self.authenticate('mcp_tester', 'mcp_tester')
        page = self.url_open(url)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        return self.url_open(url, data={'csrf_token': token, 'decision': decision}, allow_redirects=False)

    def test_draft_by_default(self):
        # no profile: the default mode is draft, even when the assistant asks for a direct change
        out = json.loads(self.call('odoo_write', model='res.partner', id=self.partner.id,
                                   values={'name': 'Renamed'}, draft=False)[1])
        self.assertTrue(out['draft'])
        self.assertEqual(self.partner.name, 'MCP Test Partner', 'nothing is saved before approval')
        again = json.loads(self.call('odoo_write', model='res.partner', id=self.partner.id,
                                     values={'name': 'Renamed'})[1])
        self.assertEqual(again['approve_url'], out['approve_url'], 'the same ask is one draft, not two')
        url = self.path(out['approve_url'])
        res = self.approve(url)
        self.assertEqual(res.status_code, 303)
        self.partner.invalidate_cache()
        self.assertEqual(self.partner.name, 'Renamed')
        log = self.env['adva.mcp.log'].with_context(lang='en_US').search([('method', '=', 'draft/approve'), ('res_id', '=', self.partner.id)])
        self.assertIn('res.partner', [u['model'] for u in log.effects['updated']])
        self.assertIn('Contact', log.effects_text)

    def test_read_only_mode(self):
        self.set_mode('read')
        tools = {t['name']: t for t in self.rpc('tools/list').json()['result']['tools']}
        self.assertIn('Changes are turned off for this user', tools['odoo_write']['description'])
        error, text = self.call('odoo_write', model='res.partner', id=self.partner.id, values={'name': 'X'})
        self.assertTrue(error)
        self.assertIn('off', text)

    def test_model_decides(self):
        self.set_mode('model')
        error, text = self.call('odoo_create', model='res.partner', values={'name': 'Nope'}, draft=False)
        self.assertTrue(error, 'a direct change without a reason is refused')
        self.assertIn('reason', text)
        why = 'The user asked to add this new supplier and gave its exact name and email.'
        error, text = self.call('odoo_create', model='res.partner', values={'name': 'Direct Co', 'email': 'direct@example.com'},
                                draft=False, reason=why)
        self.assertFalse(error, text)
        out = json.loads(text)
        partner = self.env['res.partner'].browse(out['id'])
        self.assertEqual((partner.name, out['saved']['name']), ('Direct Co', 'Direct Co'))
        self.assertIn(partner.id, next(c for c in out['effects']['created'] if c['model'] == 'res.partner')['ids'])
        log = self.env['adva.mcp.log'].with_context(lang='en_US').search([('tool', '=', 'odoo_create'), ('res_id', '=', partner.id)])
        self.assertIn('res.partner', [c['model'] for c in log.effects['created']])
        self.assertEqual(log.reason, why)
        # active goes through the archive action, like the button (toggle_active in Odoo 12)
        called = []
        orig = type(self.env['res.partner']).toggle_active
        self.patch(type(self.env['res.partner']), 'toggle_active',
                   lambda recs: called.append(recs.ids) or orig(recs))
        error, text = self.call('odoo_write', model='res.partner', id=partner.id, values={'active': False},
                                draft=False, reason=why)
        self.assertFalse(error, text)
        self.assertEqual(called, [partner.ids])
        partner.invalidate_cache()  # Odoo 12: the test's cache does not see what the request saved
        self.assertFalse(partner.active)
        # still never: accounts, computed or one2many fields, unknown ids
        self.assertTrue(self.call('odoo_write', model='res.users', id=self.user.id, values={'name': 'X'}, draft=False, reason=why)[0])
        self.assertTrue(self.call('odoo_write', model='res.partner', id=partner.id,
                                  values={'commercial_partner_id': partner.id}, draft=False, reason=why)[0])
        self.assertTrue(self.call('odoo_write', model='res.partner', id=partner.id, values={'child_ids': []},
                                  draft=False, reason=why)[0])
        self.assertTrue(self.call('odoo_write', model='res.partner', id=partner.id, values={'parent_id': 999999},
                                  draft=False, reason=why)[0])

    def test_effects_capture(self):
        with capture() as effects:
            partner = self.env['res.partner'].create({'name': 'Captured'})
            partner.write({'phone': '123'})
            try:
                requests.Session().request('GET', 'http://127.0.0.1:9/ping', timeout=0.2)
            except requests.RequestException:
                pass
        out = effects.as_dict()
        self.assertEqual(next(c for c in out['created'] if c['model'] == 'res.partner')['ids'], partner.ids)
        self.assertIn('phone', next(u for u in out['updated'] if u['model'] == 'res.partner')['fields'])
        self.assertEqual(out['http'][0]['host'], '127.0.0.1')
        self.assertIn('coverage', out)

    def test_arguments_checked_against_schema(self):
        error, text = self.call('odoo_browse', model='res.partner', feilds=['name'], limit='5')
        self.assertTrue(error)
        self.assertIn('unknown argument feilds (did you mean fields?)', text)
        self.assertIn('limit must be an integer', text)
        error, text = self.call('odoo_browse', model='res.partner', limit=999)
        self.assertIn('limit must be at most 200', text)
        self.assertIn('Give model or url', self.call('odoo_browse')[1])
        self.assertFalse(self.call('odoo_browse', model='res.partner', limit=None)[0], 'null means the default')

    def test_follows_the_form(self):
        self.set_mode('model')
        why = 'The user asked for exactly this change on this contact.'
        Partner = self.env['res.partner']
        nodes = self.env['adva.mcp.tools']._form_nodes(Partner)
        off_form = next(n for n, f in Partner._fields.items()
                        if f.type in ('char', 'text', 'integer', 'float') and f.store and not f.readonly and n not in nodes and not n.startswith('x_')
                        and n in self.env['adva.mcp.tools']._readable_fields(Partner))
        error, text = self.call('odoo_write', model='res.partner', id=self.partner.id, values={off_form: 'x'},
                                draft=False, reason=why)
        self.assertTrue(error)
        self.assertIn('not on the form', text)
        # a field the form locks with attrs is refused only on the records where it is locked
        self.env['ir.ui.view'].create({
            'name': 'lock website', 'model': 'res.partner', 'inherit_id': self.env.ref('base.view_partner_form').id,
            'arch': """<xpath expr="//field[@name='website']" position="attributes">
                         <attribute name="attrs">{'readonly': [('name', '=', 'Locked Co')]}</attribute></xpath>"""})
        locked = Partner.create({'name': 'Locked Co'})
        error, text = self.call('odoo_write', model='res.partner', id=locked.id,
                                values={'website': 'https://a.example'}, draft=False, reason=why)
        self.assertTrue(error)
        self.assertIn("read-only when [['name', '=', 'Locked Co']]", text)
        self.assertFalse(self.call('odoo_write', model='res.partner', id=self.partner.id,
                                   values={'website': 'https://b.example'}, draft=False, reason=why)[0])
        # a draft made before the record got locked is checked again when approved
        out = json.loads(self.call('odoo_write', model='res.partner', id=self.partner.id,
                                   values={'website': 'https://c.example'})[1])
        self.partner.name = 'Locked Co'
        self.approve(self.path(out['approve_url']))
        self.assertEqual(self.partner.website, 'https://b.example')

    def test_attrs_and_states_as_the_web_client(self):
        """Odoo 12 folds attrs, states and invisible/readonly into modifier domains: evaluated like the client."""
        values = {'state': 'sale', 'name': 'A', 'tag_ids': [3, 4], 'user_id': False}
        self.assertTrue(domain_true([('state', 'not in', ['draft', 'sent'])], values), 'states="draft,sent"')
        self.assertFalse(domain_true(['|', ('name', '=', 'B'), '!', ('state', '=', 'sale')], values))
        self.assertTrue(domain_true([('tag_ids', '=', 4), ('user_id', '=', False)], values), 'implicit and')
        self.assertTrue(domain_true([('name', 'ilike', 'a')], values))
        with self.assertRaises(_Unknown):
            domain_true([('parent_id.state', '=', 'x')], values)  # unknown here: the form check locks it

    def test_skills(self):
        Skill = self.env['adva.mcp.skill']
        Skill.create({'name': 'Quote from email', 'slug': 'quote-from-email', 'description': 'Turn a customer email '
                      'into a quotation draft.', 'instruction': 'Step 1: find the customer.',
                      'document_ids': [(0, 0, {'name': 'Price rules', 'body': 'Use list.'}),
                                       (0, 0, {'name': 'Milestones', 'path': 'Refs/Milestone Map', 'body': 'M1, M2'})]})
        Skill.create({'name': 'Board only', 'slug': 'board-only', 'description': 'For the board.', 'instruction': 'x',
                      'scope': 'groups', 'group_ids': [(6, 0, self.env.ref('base.group_system').ids)]})
        Skill.sudo(self.env.ref('base.user_admin')).create({
            'name': 'Mine', 'slug': 'admin-mine', 'description': 'Personal.', 'instruction': 'y', 'scope': 'personal'})
        tools = {t['name']: t for t in self.rpc('tools/list').json()['result']['tools']}
        self.assertIn('- quote-from-email: Turn a customer email', tools['skill']['description'])
        self.assertNotIn('board-only', tools['skill']['description'], 'group skills only for their groups')
        self.assertNotIn('admin-mine', tools['skill']['description'], 'personal skills only for their owner')
        loaded = json.loads(self.call('skill', slug='quote-from-email')[1])
        self.assertEqual(loaded['documents'][0]['slug'], 'quote-from-email/price-rules')
        self.assertEqual(json.loads(self.call('skill', slug='quote-from-email/price-rules')[1])['instruction'], 'Use list.')
        self.assertEqual([d['slug'] for d in loaded['documents']],
                         ['quote-from-email/price-rules', 'quote-from-email/refs/milestone-map'])
        self.assertEqual(json.loads(self.call('skill', slug='quote-from-email/refs/milestone-map')[1])['instruction'],
                         'M1, M2')
        self.assertEqual(json.loads(self.call('skill', query='customer email quotation')[1])['matches'][0]['slug'],
                         'quote-from-email')
        self.assertTrue(self.call('skill', slug='board-only')[0])
        # the same skills as MCP prompts the user picks in their assistant
        prompts = self.rpc('prompts/list').json()['result']['prompts']
        names = [p['name'] for p in prompts]
        self.assertIn('quote-from-email', names)
        self.assertNotIn('board-only', names)
        self.assertNotIn('admin-mine', names)
        got = self.rpc('prompts/get', {'name': 'quote-from-email', 'arguments': {'details': 'ACME, 500 boxes'}}).json()
        text = got['result']['messages'][0]['content']['text']
        self.assertIn('Step 1: find the customer.', text)
        self.assertIn('ACME, 500 boxes', text)
        self.assertIn('error', self.rpc('prompts/get', {'name': 'board-only'}).json())

    def test_skills_over_mcp_follow_their_audience_and_needs(self):
        """An administrator sees every shared skill in Odoo, but over MCP only those meant for and doable by them."""
        Skill = self.env['adva.mcp.skill']
        other_group = self.env['res.groups'].create({'name': 'Skill audience'})
        base = {'description': 'd', 'instruction': 'i'}
        Skill.create(dict(base, name='Group', slug='for-a-group', scope='groups', group_ids=[(6, 0, other_group.ids)]))
        Skill.create(dict(base, name='Theirs', slug='someone-elses', scope='personal', user_id=self.user.id))
        Skill.create(dict(base, name='Writes', slug='needs-write', needs_write=True))
        Skill.create(dict(base, name='Banks', slug='uses-banks',
                          model_ids=[(6, 0, self.env['ir.model']._get('res.partner.bank').ids)]))
        admin = self.env.ref('base.user_admin')
        in_odoo = Skill.sudo(admin).search([]).mapped('slug')
        self.assertIn('for-a-group', in_odoo, 'MCP admins manage every skill in Odoo')
        self.assertIn('someone-elses', in_odoo, 'MCP admins also see personal skills in Odoo')
        editor = new_test_user(self.env, 'skill_editor', lang='en_US', groups='base.group_user,adva_mcp.group_adva_mcp_skill_editor')
        self.assertNotIn('someone-elses', Skill.sudo(editor).search([]).mapped('slug'),
                         "editors do not see another user's personal skills")
        over_mcp = self.admin_browse_skills()
        self.assertNotIn('for-a-group', over_mcp, 'over MCP, only the skills meant for this user')
        self.assertNotIn('someone-elses', over_mcp)
        self.assertIn('needs-write', over_mcp)
        # the tester: read-only changes hide skills that write; a profile without bank accounts hides that one
        self.env['adva.mcp.profile'].create({'name': 'p', 'model_mode': 'listed', 'write_mode': 'read',
                                             'model_ids': [(6, 0, self.env['ir.model']._get('res.partner').ids)],
                                             'user_ids': [(6, 0, self.user.ids)]})
        slugs = [s['slug'] for s in json.loads(self.call('skill')[1])['skills']]
        self.assertIn('someone-elses', slugs)
        self.assertNotIn('needs-write', slugs)
        self.assertNotIn('uses-banks', slugs)
        self.assertTrue(self.call('skill', slug='uses-banks')[0])

    def admin_browse_skills(self):
        admin = self.env.ref('base.user_admin')
        admin.groups_id |= self.env.ref('adva_mcp.group_adva_mcp_user')
        result = self.rpc('tools/call', {'name': 'skill', 'arguments': {}}, key=self.login(admin)).json()['result']
        return [s['slug'] for s in json.loads(result['content'][0]['text'])['skills']]

    def declare(self, cls, name, value):
        """As an addon declares a class attribute on its model."""
        setattr(cls, name, value)
        self.addCleanup(delattr, cls, name)

    def test_extension_points(self):
        """Other addons and administrators exclude models and fields without touching this module."""
        # an addon marks its model (no dependency on adva_mcp needed)
        self.declare(type(self.env['res.partner.category']), '_mcp_exclude', True)
        self.assertTrue(self.call('odoo_browse', model='res.partner.category', limit=0)[0])
        # an addon hides some fields of a model it extends
        self.declare(type(self.env['res.partner']), '_mcp_exclude_fields', {'website'})
        describe = self.browse(model='res.partner', describe=True, limit=0)['describe']
        self.assertNotIn('website', describe)
        self.assertIn('email', describe)
        # the administrator, in MCP settings
        settings = self.env['res.config.settings'].create({
            'adva_mcp_excluded_model_ids': [(6, 0, self.env['ir.model']._get('res.country').ids)],
            'adva_mcp_excluded_field_ids': [(6, 0, self.env['ir.model.fields']._get('res.partner', 'phone').ids)]})
        settings.execute()
        self.assertTrue(self.call('odoo_browse', model='res.country', limit=0)[0])
        self.assertTrue(self.call('odoo_browse', model='res.partner', fields=['phone'])[0])
        again = self.env['res.config.settings'].create({})
        self.assertEqual(again.adva_mcp_excluded_field_ids.mapped('name'), ['phone'])

    def test_friendly_defaults(self):
        # a new profile reaches every model the user can read; it narrows only when the admin chooses
        self.assertEqual(self.env['adva.mcp.profile'].create({'name': 'New'}).model_mode, 'all')
        # outside a "listed" profile, links still show the record's name, but its data stays closed
        self.env['adva.mcp.profile'].create({
            'name': 'Partners only', 'model_mode': 'listed', 'user_ids': [(6, 0, self.user.ids)],
            'model_ids': [(6, 0, self.env['ir.model']._get('res.partner').ids)]})
        industry = self.env['res.partner.industry'].create({'name': 'Pharma'})
        self.partner.industry_id = industry
        row = self.browse(model='res.partner', domain=[['id', '=', self.partner.id]], fields=['industry_id'])['rows'][0]
        self.assertEqual(row['industry_id'], [industry.id, 'Pharma'])
        self.assertTrue(self.call('odoo_browse', model='res.partner.industry', limit=0)[0])
        self.assertTrue(self.call('odoo_browse', model='res.partner', limit=0,
                                  domain=[['industry_id.name', '=', 'Pharma']])[0])
        self.assertFalse(self.call('odoo_browse', model='res.partner', limit=0,
                                   domain=[['industry_id', '=', industry.id]])[0])
        # skills get their short name from the name; the log reads in plain words
        skill = self.env['adva.mcp.skill'].create({'name': 'Quote from Email!', 'description': 'd', 'instruction': 'i'})
        twin = self.env['adva.mcp.skill'].create({'name': 'Quote from email', 'description': 'd', 'instruction': 'i'})
        self.assertEqual((skill.slug, twin.slug), ('quote-from-email', 'quote-from-email-2'))
        log = self.env['adva.mcp.log'].with_context(lang='en_US').search([('user_id', '=', self.user.id), ('tool', '=', 'odoo_browse')], limit=1)
        self.assertTrue(log.summary.startswith('Read '), log.summary)

    # ------------------------------------------------------------ files, chatter, links
    def blocks(self, tool, **arguments):
        result = self.rpc('tools/call', {'name': tool, 'arguments': arguments}).json()['result']
        self.assertFalse(result['isError'], result['content'])
        return result['content']

    def attach(self, name, raw, **values):
        """Odoo 12 attachments hold base64 in datas (no raw field)."""
        return self.env['ir.attachment'].create(dict(values, name=name, datas_fname=name,
                                                     datas=base64.b64encode(raw)))

    def test_attachments_follow_their_record(self):
        Att = self.env['ir.attachment']
        mine = self.attach('mcpt-offer.txt', b'Price: 10', res_model='res.partner', res_id=self.partner.id)
        bank = self.env['res.partner.bank'].create({'acc_number': 'X1', 'partner_id': self.partner.id})
        self.attach('mcpt-bank.txt', b'secret', res_model='res.partner.bank', res_id=bank.id)
        Att.sudo(self.env.ref('base.user_admin')).create({'name': 'mcpt-loose.txt', 'datas': base64.b64encode(b'x')})
        self.env['adva.mcp.profile'].create({'name': 'Contacts', 'model_mode': 'listed', 'user_ids': [(6, 0, self.user.ids)],
                                             'model_ids': [(6, 0, self.env['ir.model']._get('res.partner').ids)]})
        out = json.loads(self.call('odoo_attachment', action='list', query='mcpt-')[1])
        self.assertEqual((out['count'], [f['name'] for f in out['files']]), (1, ['mcpt-offer.txt']),
                         'only files of records the assistant may read; the count agrees')
        self.assertEqual(json.loads(self.call('odoo_attachment', action='list', model='res.partner',
                                              id=self.partner.id)[1])['count'], 1)
        error, text = self.call('odoo_browse', model='ir.attachment', limit=0)
        self.assertTrue(error)
        self.assertIn('attachment tool', text)
        link = json.loads(self.call('odoo_attachment', action='download', id=mine.id)[1])
        self.assertNotIn('Price', json.dumps(link), 'the file is not inline: it comes from a link')
        self.assertEqual(self.url_open(self.path(link['download_url'])).content, b'Price: 10')
        self.env['adva.mcp.download'].search([]).expires_at = '2000-01-01'
        self.assertEqual(self.url_open(self.path(link['download_url'])).status_code, 404,
                         'an expired link serves nothing')
        self.assertTrue(self.call('odoo_attachment', action='download', id=Att.search([('name', '=', 'mcpt-bank.txt')]).id)[0])
        error, text = self.call('odoo_attachment', action='report', model='res.partner', id=self.partner.id)
        expected = ('no printable report', 'cannot print') if error else ('download_url', 'choose_report')
        self.assertTrue(any(word in text for word in expected), text)

    def test_report_the_user_cannot_print(self):
        """A report the user may see but not print (its template reads fields they lack) says why, at once."""
        self.env['ir.actions.report'].create({'name': 'Restricted letter', 'model': 'res.partner',
                                              'report_type': 'qweb-pdf', 'report_name': 'adva_mcp.no_such_letter'})
        Report = type(self.env['ir.actions.report'])
        def denied(*args, **kwargs):
            raise AccessError('You do not have enough rights to access the field "credit" on Contact.')
        with patch.object(Report, 'render_qweb_html', denied):
            error, text = self.call('odoo_attachment', action='report', model='res.partner', id=self.partner.id,
                                    report='adva_mcp.no_such_letter')
        self.assertTrue(error)
        self.assertIn('cannot print "Restricted letter"', text)
        with patch.object(Report, 'render_qweb_html', lambda *a, **k: (b'<html/>', 'html')):
            link = json.loads(self.call('odoo_attachment', action='report', model='res.partner', id=self.partner.id,
                                        report='adva_mcp.no_such_letter')[1])
        with patch.object(Report, 'render_qweb_pdf', denied):
            res = self.url_open(self.path(link['download_url']))
        self.assertEqual(res.status_code, 403)
        self.assertIn('enough rights', res.text, 'the link says why instead of a bare "not found"')
        log = self.env['adva.mcp.log'].with_context(lang='en_US').search([('method', '=', 'file/download')], limit=1)
        self.assertEqual((log.status, log.summary), ('denied', 'Could not download a file of Contact: MCP Test Partner'))

    def test_files_of_apps_the_user_cannot_open(self):
        """A file on a record of an app the user has no access to is left out, not an error for every list."""
        # an app of a group the user is not in (Odoo 12 lets every employee read ir.exports)
        ir_model = self.env['ir.model'].create({'name': 'x_private', 'model': 'x_private'})
        self.addCleanup(ir_model.unlink)
        self.env['ir.model.access'].create({'name': 'x_private', 'model_id': ir_model.id, 'perm_read': True,
                                            'group_id': self.env['res.groups'].create({'name': 'Private app'}).id})
        private = self.env['x_private'].create({'x_name': 'Not yours'})
        self.assertFalse(self.env['x_private'].sudo(self.user).has_access('read'))
        self.attach('mcpt-export.txt', b'x', res_model='x_private', res_id=private.id)
        self.attach('mcpt-offer2.txt', b'y', res_model='res.partner', res_id=self.partner.id)
        error, text = self.call('odoo_attachment', action='list', query='mcpt-')
        self.assertFalse(error, text)
        self.assertEqual([f['name'] for f in json.loads(text)['files']], ['mcpt-offer2.txt'])

    def put(self, url, data):
        return self.opener.put(self.server(self.path(url)), data=data, timeout=30)

    def test_upload_through_a_link(self):
        # draft (default): the file goes to the link, then the user approves; nothing in the arguments
        out = json.loads(self.call('odoo_attachment', action='upload', model='res.partner', id=self.partner.id,
                                   name='contract.pdf')[1])
        self.assertTrue(out['draft'] and out['upload_url'])
        approve_url = self.path(out['approve_url'])
        self.authenticate('mcp_tester', 'mcp_tester')
        self.assertIn('disabled', self.url_open(approve_url).text, 'no approving before the file arrives')
        self.assertEqual(self.put(out['upload_url'], b'%PDF-1.4 demo').json()['status'], 'received')
        self.assertEqual(self.put(out['upload_url'], b'again').status_code, 409, 'one upload per link')
        self.approve(approve_url)
        att = self.env['ir.attachment'].search([('name', '=', 'contract.pdf'), ('res_id', '=', self.partner.id)])
        self.assertEqual(base64.b64decode(att.datas), b'%PDF-1.4 demo')
        # a small text file may come inline
        out = json.loads(self.call('odoo_attachment', action='upload', model='res.partner', id=self.partner.id,
                                   name='notes.txt', text='hello')[1])
        self.approve(self.path(out['approve_url']))
        self.assertTrue(self.env['ir.attachment'].search([('name', '=', 'notes.txt'), ('res_id', '=', self.partner.id)]))

    def test_upload_direct(self):
        self.set_mode('model')
        why = 'The user sent this signed contract to file on the contact.'
        out = json.loads(self.call('odoo_attachment', action='upload', model='res.partner', id=self.partner.id,
                                   name='signed.pdf', draft=False, reason=why)[1])
        res = self.opener.post(self.server(self.path(out['upload_url'])),
                               files={'file': ('signed.pdf', b'%PDF signed', 'application/pdf')}, timeout=30).json()
        self.assertEqual(res['status'], 'attached')
        att = self.env['ir.attachment'].browse(res['attachment_id'])
        self.assertEqual((att.res_id, base64.b64decode(att.datas)), (self.partner.id, b'%PDF signed'))
        log = self.env['adva.mcp.log'].with_context(lang='en_US').search([('method', '=', 'upload/attached'), ('res_id', '=', self.partner.id)])
        self.assertEqual(log.reason, why)
        self.assertEqual(self.put(out['upload_url'], b'x').status_code, 409)

    def test_chatter(self):
        self.set_mode('model')
        why = 'The user dictated this note word for word.'
        # a message notifies people: always a draft, and asking twice is one draft
        first = json.loads(self.call('odoo_chatter', model='res.partner', id=self.partner.id, kind='message',
                                     body='Your order ships Monday.', draft=False, reason=why)[1])
        again = json.loads(self.call('odoo_chatter', model='res.partner', id=self.partner.id, kind='message',
                                     body='Your order ships Monday.')[1])
        self.assertTrue(first['draft'])
        self.assertEqual(first['approve_url'], again['approve_url'])
        before = len(self.partner.message_ids)
        url = self.path(first['approve_url'])
        self.approve(url)
        self.assertIn('Approved', self.url_open(url).text, 'once sent, the link only shows it was sent')
        self.partner.invalidate_cache()
        self.assertEqual(len(self.partner.message_ids), before + 1)
        # a note notifies nobody: the assistant may write it directly
        note = json.loads(self.call('odoo_chatter', model='res.partner', id=self.partner.id, kind='note',
                                    body='Called, no answer.', draft=False, reason=why)[1])
        self.assertIn('Called, no answer.', self.env['mail.message'].browse(note['message_id']).body)
        # an activity for the user: direct; for someone else: a draft
        mine = json.loads(self.call('odoo_chatter', model='res.partner', id=self.partner.id, kind='activity',
                                    summary='Call back', draft=False, reason=why)[1])
        self.assertEqual(self.env['mail.activity'].browse(mine['activity_id']).summary, 'Call back')
        other = json.loads(self.call('odoo_chatter', model='res.partner', id=self.partner.id, kind='activity',
                                     summary='Check', user_id=self.env.ref('base.user_admin').id,
                                     draft=False, reason=why)[1])
        self.assertTrue(other['draft'])

    def call_as(self, key, tool, **arguments):
        result = self.rpc('tools/call', {'name': tool, 'arguments': arguments}, key=key).json()['result']
        return result['isError'], result['content'][0]['text']

    def test_direct_message(self):
        """A message to a colleague is always a draft; approved, it goes to their chat, the same chat every time."""
        self.set_mode('model')
        admin = self.env.ref('base.user_admin')
        out = json.loads(self.call('odoo_chatter', kind='direct', user_id=admin.id, body='Can you check S00002?',
                                   draft=False, reason='The user asked to message Mitchell about the order.')[1])
        self.assertTrue(out['draft'], 'a message to someone always waits for the user')
        url = self.path(out['approve_url'])
        self.authenticate('mcp_tester', 'mcp_tester')
        self.assertIn(admin.name, self.url_open(url).text, 'the page says who gets it')
        res = self.approve(url)
        self.assertIn('mail.action_discuss', res.headers['Location'])
        Channel = self.env['mail.channel']
        chats = Channel.search([('channel_type', '=', 'chat'),
                                ('channel_partner_ids', 'in', self.user.partner_id.id),
                                ('channel_partner_ids', 'in', admin.partner_id.id)])
        self.assertEqual(len(chats), 1)
        self.assertIn('Can you check S00002?', chats.message_ids[:1].body)
        again = json.loads(self.call('odoo_chatter', kind='direct', user_id=admin.id, body='And S00003?')[1])
        self.approve(self.path(again['approve_url']))
        Channel.invalidate_cache()
        self.assertEqual(len(Channel.search([('id', 'in', chats.ids)]).message_ids.filtered(
            lambda m: m.message_type == 'comment')), 2, 'the same chat, not a new one')
        self.assertTrue(self.call('odoo_chatter', kind='direct', user_id=self.user.id, body='me')[0])

    def test_skills_written_by_editors(self):
        """Editors write skills from their assistant; other users cannot; over MCP reads keep to the audience."""
        values = {'name': 'Weekly pipeline', 'description': 'When the user asks about the pipeline.',
                  'instruction': '1. Read open opportunities.', 'scope': 'all'}
        error, text = self.call('odoo_create', model='adva.mcp.skill', values=values)
        self.assertTrue(error, 'only skill editors write skills')
        editor = new_test_user(self.env, 'skill_writer', lang='en_US',
                               groups='base.group_user,adva_mcp.group_adva_mcp_skill_editor')
        self.env['adva.mcp.profile'].create({'name': 'w', 'model_mode': 'all', 'write_mode': 'model',
                                             'user_ids': [(6, 0, editor.ids)]})
        key = self.login(editor)
        error, text = self.call_as(key, 'odoo_create', model='adva.mcp.skill', values=values, draft=False,
                                   reason='The user dictated this procedure to share with the team.')
        self.assertFalse(error, text)
        skill = self.env['adva.mcp.skill'].browse(json.loads(text)['id'])
        self.assertEqual(skill.slug, 'weekly-pipeline')
        self.env['adva.mcp.skill'].create({'name': 'Board', 'slug': 'board-mcp', 'description': 'd',
                                           'instruction': 'i', 'scope': 'groups',
                                           'group_ids': [(6, 0, self.env.ref('base.group_system').ids)]})
        error, text = self.call_as(key, 'odoo_browse', model='adva.mcp.skill', fields=['slug'])
        slugs = [r['slug'] for r in json.loads(text)['rows']]
        self.assertIn('weekly-pipeline', slugs)
        self.assertNotIn('board-mcp', slugs, 'over MCP an editor reads only the skills meant for them')
        self.assertIn('board-mcp', self.env['adva.mcp.skill'].sudo(editor).search([]).mapped('slug'),
                      'in Odoo the editor still manages it')
        self.assertTrue(self.call_as(key, 'odoo_browse', model='adva.mcp.log', limit=1)[0],
                        "MCP's own plumbing stays out")

    def test_links_the_user_pastes(self):
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url')
        out = self.browse(url='%s/web#id=%s&model=res.partner&view_type=form' % (base, self.partner.id),
                          fields=['name'], limit=0)
        self.assertEqual(out['record']['name'], 'MCP Test Partner')
        self.assertNotIn('count', out, 'opening one record does not count the whole model')
        out = self.browse(url='%s/odoo/res.partner/%s' % (base, self.partner.id), fields=['name'], limit=0)
        self.assertEqual(out['record']['id'], self.partner.id, 'a link of a newer Odoo works too')
        action = self.env.ref('base.action_partner_form')
        out = self.browse(url='%s/web#action=%s' % (base, action.id), limit=0)
        self.assertEqual((out['model'], out['from_url']['action']), ('res.partner', action.name))
        self.assertTrue(self.call('odoo_browse', url='https://elsewhere.example/odoo/res.partner/1')[0])

    def test_log_reads_well(self):
        why = 'The user asked to set this website on this contact.'
        self.call('odoo_write', model='res.partner', id=self.partner.id, values={'website': 'https://x.example'},
                  draft=False, reason=why)
        self.call('odoo_chatter', model='res.partner', id=self.partner.id, kind='note', body='Hi')
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url')
        self.browse(url='%s/web#id=%s&model=res.partner' % (base, self.partner.id), limit=0)
        logs = self.env['adva.mcp.log'].with_context(lang='en_US').search([('user_id', '=', self.user.id)], limit=3)
        self.assertEqual(logs[2].reason, why, 'a reason is kept even when the change became a draft')
        self.assertIn('a note', logs[1].summary)
        self.assertTrue(logs[0].summary.startswith('Read Contact'), logs[0].summary)
        self.call('odoo_attachment', action='list', model='res.partner', id=self.partner.id)
        self.call('odoo_attachment', action='list', query='offer')
        newest = self.env['adva.mcp.log'].with_context(lang='en_US').search([('user_id', '=', self.user.id)], limit=2).mapped('summary')
        self.assertEqual(newest[0], 'Searched the files')
        self.assertEqual(newest[1], 'Listed the files of Contact: MCP Test Partner')

    def test_large_values_through_an_upload(self):
        body = '<h1>Guide</h1>' + '<p>%s</p>' % ('x' * 200000)  # ~200 KB, as a long knowledge article
        # draft: the change waits for its content, then the user approves
        out = json.loads(self.call('odoo_write', model='res.partner', id=self.partner.id,
                                   values={'comment': {'upload': True}})[1])
        self.assertEqual(out['field'], 'comment')
        approve_url = self.path(out['approve_url'])
        self.authenticate('mcp_tester', 'mcp_tester')
        self.assertIn('disabled', self.url_open(approve_url).text)
        self.assertEqual(self.put(out['upload_url'], body.encode()).json()['status'], 'received')
        self.assertIn('received', self.url_open(approve_url).text)
        self.approve(approve_url)
        self.partner.invalidate_cache()
        self.assertIn('<h1>Guide</h1>', str(self.partner.comment))
        # direct: the record is created when the content arrives; the big value is not echoed back
        self.set_mode('model')
        out = json.loads(self.call('odoo_create', model='res.partner', draft=False,
                                   reason='The user asked to create this contact with the notes they wrote.',
                                   values={'name': 'Big Notes Co', 'comment': {'upload': True}})[1])
        self.assertNotIn('approve_url', out)
        res = self.put(out['upload_url'], body.encode()).json()
        self.assertEqual(res['status'], 'saved')
        self.assertNotIn('comment', res['saved'])
        self.assertIn('comment', res['uploaded'])
        self.assertIn('<h1>Guide</h1>', str(self.env['res.partner'].browse(res['id']).comment))
        # one field per call
        self.assertTrue(self.call('odoo_write', model='res.partner', id=self.partner.id, draft=False, reason='x' * 20,
                                  values={'comment': {'upload': True}, 'name': {'upload': True}})[0])

    def test_review_fixes(self):
        self.set_mode('model')
        why = 'The user asked for exactly this change on this contact.'
        partner_form = self.env.ref('base.view_partner_form')
        # a field inside a hidden container is not editable there
        self.env['ir.ui.view'].create({
            'name': 'hide website group', 'model': 'res.partner', 'inherit_id': partner_form.id,
            'arch': """<xpath expr="//field[@name='website']" position="replace">
                         <group attrs="{'invisible': [('name', '=', 'Hidden Co')]}"><field name="website"/></group></xpath>"""})
        hidden = self.env['res.partner'].create({'name': 'Hidden Co'})
        error, text = self.call('odoo_write', model='res.partner', id=hidden.id, values={'website': 'https://h.example'},
                                draft=False, reason=why)
        self.assertTrue(error)
        self.assertIn('in a hidden group', text)
        # a form that cannot create
        self.env['ir.ui.view'].create({
            'name': 'no create', 'model': 'res.partner', 'inherit_id': partner_form.id,
            'arch': """<xpath expr="/form" position="attributes"><attribute name="create">0</attribute></xpath>"""})
        error, text = self.call('odoo_create', model='res.partner', values={'name': 'Nope'}, draft=False, reason=why)
        self.assertTrue(error)
        self.assertIn('cannot be created from its form', text)
        # a row that belongs to a record cannot be moved to another record
        activity = self.partner.activity_schedule('mail.mail_activity_data_todo', summary='Call', user_id=self.user.id)
        error, text = self.call('odoo_write', model='mail.activity', id=activity.id, values={'res_id': hidden.id},
                                draft=False, reason=why)
        self.assertTrue(error)

    def test_approval_rechecks_the_mode(self):
        out = json.loads(self.call('odoo_write', model='res.partner', id=self.partner.id, values={'name': 'Later'})[1])
        self.set_mode('read')  # the administrator turns changes off before the user approves
        self.approve(self.path(out['approve_url']))
        self.partner.invalidate_cache()
        self.assertEqual(self.partner.name, 'MCP Test Partner')
