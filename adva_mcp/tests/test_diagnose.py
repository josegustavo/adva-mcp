import json
import time

from odoo.exceptions import UserError
from odoo.tests import HttpCase, new_test_user, tagged

from ..models import diagnose_code
from ..models import diagnose_code as code
from .test_adva_mcp import McpCase


def _probe(self, url):
    """Stands for a custom module's method that handles a credential."""
    self._post(url, auth=('svc', 'hunter2!'))
    self.x = 'p4ss'
    self.env['ir.config_parameter'].set_param('x.k', 'sk_live_abcdef12')
    if self.state == 'draft':
        raise UserError('ZZ probe order is locked')


@tagged('post_install', '-at_install')
class TestDiagnose(McpCase):

    def setUp(self):
        super().setUp()
        self.user = new_test_user(self.env, 'mcp_diagnoser', lang='en_US',
                                  groups='base.group_user,base.group_partner_manager,adva_mcp.group_adva_mcp_user')
        self.key = self.login(self.user)
        self.settings(self.env, self.env.ref('adva_mcp.group_adva_mcp_user'))

    @staticmethod
    def settings(env, groups):
        env['res.config.settings'].create({'adva_mcp_diagnose_group_ids': [(6, 0, groups.ids)]}).execute()

    def rpc(self, method, params=None):
        return self.url_open('/adva_mcp', data=json.dumps(
            {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}}),
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.key}).json()['result']

    def call(self, **arguments):
        result = self.rpc('tools/call', {'name': 'odoo_diagnose', 'arguments': arguments})
        return result['isError'], result['content'][0]['text']

    def diagnose(self, **arguments):
        error, text = self.call(**arguments)
        self.assertFalse(error, text)
        return json.loads(text)

    def test_only_for_the_groups_in_settings(self):
        self.settings(self.env, self.env.ref('adva_mcp.group_adva_mcp_manager'))
        self.assertNotIn('odoo_diagnose', [t['name'] for t in self.rpc('tools/list')['tools']])
        error, text = self.call(focus={'kind': 'method', 'model': 'res.partner', 'method': 'write'})
        self.assertTrue(error)
        self.assertIn('Unknown tool', text)
        self.settings(self.env, self.env.ref('adva_mcp.group_adva_mcp_user'))
        self.assertIn('odoo_diagnose', [t['name'] for t in self.rpc('tools/list')['tools']])
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings.adva_mcp_diagnose_group_ids, self.env.ref('adva_mcp.group_adva_mcp_user'))

    def test_method_facts_not_code(self):
        out = self.diagnose(focus={'kind': 'method', 'model': 'res.partner', 'method': '_check_parent_id'})
        raised = [f for c in out['method_chain'] for f in c['facts'] if 'raises' in f]
        self.assertEqual(raised[0]['message'], 'You cannot create recursive Partner hierarchies.')
        self.assertNotIn('when', raised[0], 'Odoo 12: names only, no conditions')
        facts = [f for c in out['method_chain'] for f in c['facts']]
        self.assertIn({'constrains': ['parent_id']}, facts, 'decorators are facts too')
        self.assertTrue(out['method_chain'][-1]['location'].startswith('base/models/res_partner.py:'))
        text = json.dumps(out)
        self.assertNotIn('def _check_parent_id', text)
        self.assertNotIn('raise ValidationError', text)
        wrong = self.diagnose(focus={'kind': 'method', 'model': 'res.partner', 'method': '_check_parent_idd'})
        self.assertIn('_check_parent_id', [s['name'] for s in wrong['did_you_mean']])
        secret = self.diagnose(focus={'kind': 'method', 'model': 'res.users', 'method': '_check_credentials'})
        self.assertTrue(all(isinstance(c['facts'], str) for c in secret['method_chain'] if 'facts' in c))

    def test_error_text_lands_on_method(self):
        out = self.diagnose(focus={'kind': 'error', 'error_message': 'CANNOT create recursive partner hierarchies'})
        place = next(p for p in out['places'] if p.get('method') == '_check_parent_id')
        self.assertEqual(place['model'], 'res.partner')
        self.assertTrue(any(f.get('raises') == 'ValidationError' for f in place['facts']))
        self.assertNotIn('_has_cycle():', json.dumps(out))

    def test_error_text_outside_models(self):
        """Errors raised in a web controller or a mixin's method are found too, where they sit."""
        out = self.diagnose(focus={'kind': 'error', 'error_message': 'may not connect AI assistants'})
        self.assertIn('controllers/main.py', json.dumps(out['places']), 'a web controller')
        out = self.diagnose(focus={'kind': 'error', 'error_message': 'The user cannot print'})
        self.assertIn('adva.mcp.tools', json.dumps(out['places']), "an abstract model's method")
        self.assertNotIn('raise ', json.dumps(out), 'places, not code')
        out = self.diagnose(focus={'kind': 'error', 'error_message': 'two users with the same login'})
        self.assertIn('res.users', json.dumps(out['places']), 'a text that mentions a login is not a credential')

    def test_secret_line_never_answers(self):
        self.env['ir.actions.server'].create({
            'name': 'ZZ webhook probe', 'model_id': self.env.ref('base.model_res_partner').id, 'state': 'code',
            'code': "headers = {'Authorization': 'Bearer abc123zz'}\nKEY = 'sk_live_abcdef1234567890abcdef12'\n"
                    "records.zz_ping()"})
        for guess in ('Bearer abc123zz', 'sk_live_abcdef12'):
            out = self.diagnose(focus={'kind': 'error', 'error_message': guess})
            self.assertFalse(out['server_actions'], guess)
        out = self.diagnose(focus={'kind': 'error', 'error_message': 'zz webhook probe'})
        self.assertEqual(out['server_actions'][0]['calls'], ['zz_ping'])
        self.assertIn('interface', out['server_actions'][0]['xml_id'])
        self.assertNotIn('Bearer', json.dumps(out))
        self.assertNotIn('sk_live', json.dumps(out))
        self.assertFalse(self.diagnose(focus={'kind': 'error', 'error_message': '%%%%%%%%%%'})['server_actions'])
        for line in ('TOKEN = "64c3afdd-b352"', "url = 'https://user:pass@host.example.com/x'",
                     "headers = {'Authorization': 'Bearer x'}"):
            self.assertTrue(diagnose_code.secret_line(line), line)
        self.assertFalse(diagnose_code.secret_line("raise UserError(_('Set a customer first'))"))

    def test_record_layer_odoo_rule(self):
        tag = self.env['res.partner.category'].create({'name': 'ZZ diagnose hidden'})
        self.env['ir.rule'].create({'name': 'ZZ diagnose rule', 'perm_read': True, 'perm_write': False,
                                    'perm_create': False, 'perm_unlink': False,
                                    'model_id': self.env.ref('base.model_res_partner_category').id,
                                    'domain_force': "[('id', '!=', %s)]" % tag.id})
        out = self.diagnose(focus={'kind': 'record', 'model': 'res.partner.category'}, context={'record_id': tag.id})
        self.assertEqual([(b['layer'], b.get('rule')) for b in out['not_readable']],
                         [('record_rule', 'ZZ diagnose rule')])
        self.assertNotIn('case', out)
        self.assertNotIn('ZZ diagnose hidden', json.dumps(out))
        self.assertTrue(any(a['applies_to_user'] and a['domain'] for a in out['access']['accesses']))
        gone = self.diagnose(focus={'kind': 'record', 'model': 'res.partner.category'},
                             context={'record_id': 999999999})
        self.assertEqual(gone['not_readable'][0]['layer'], 'record')

    def test_record_layer_mcp_check(self):
        tag = self.env['res.partner.industry'].create({'name': 'ZZ outside profile'})
        self.env['adva.mcp.profile'].create({
            'name': 'Contacts only', 'model_mode': 'listed', 'user_ids': [(6, 0, self.user.ids)],
            'model_ids': [(6, 0, self.env['ir.model']._get('res.partner').ids)]})
        out = self.diagnose(focus={'kind': 'record', 'model': 'res.partner.industry'}, context={'record_id': tag.id})
        self.assertEqual([(b['layer'], b['check']) for b in out['not_readable']], [('mcp', 'data_profile')])
        self.assertNotIn('ZZ outside profile', json.dumps(out))
        error, _text = self.call(focus={'kind': 'field', 'model': 'res.partner.industry', 'field': 'name'})
        self.assertTrue(error, 'a model outside the profile is not described')

    def test_button_label_and_field(self):
        self.env['ir.ui.view'].create({
            'name': 'zz button', 'model': 'res.partner', 'inherit_id': self.env.ref('base.view_partner_form').id,
            'arch': '<xpath expr="//sheet" position="inside">'
                    '<button name="open_commercial_entity" type="object" string="ZZ Open Company"/></xpath>'})
        self.env['ir.actions.server'].create({
            'name': 'ZZ Bound Probe', 'model_id': self.env.ref('base.model_res_partner').id, 'state': 'code',
            'binding_model_id': self.env.ref('base.model_res_partner').id, 'code': 'records.zz_bound()'})
        out = self.diagnose(focus={'kind': 'record', 'model': 'res.partner', 'element': 'zz open company'})
        button = next(b for b in out['buttons'] if b['name'] == 'open_commercial_entity')
        self.assertEqual(button['method_chain'][-1]['module'], 'base')
        self.assertIn({'returns_action': {'type': 'ir.actions.act_window', 'res_model': 'res.partner'}},
                      button['method_chain'][-1]['facts'])
        menu = self.diagnose(focus={'kind': 'record', 'model': 'res.partner', 'element': 'zz bound'})['buttons']
        self.assertEqual([(b['where'], b['calls']) for b in menu], [('Action menu', ['zz_bound'])])
        field = self.diagnose(focus={'kind': 'field', 'model': 'res.partner', 'field': 'commercial_partner_id'})
        self.assertEqual(field['field']['compute'], '_compute_commercial_partner')
        self.assertTrue(field['method_chain'])
        self.assertIn('did_you_mean', self.diagnose(focus={'kind': 'field', 'model': 'res.users', 'field': 'pasword'}))
        writers = self.diagnose(focus={'kind': 'field', 'model': 'res.partner', 'field': 'type'})
        self.assertNotIn('snippet', json.dumps(writers))



    def test_no_regex_blow_up(self):
        start = time.monotonic()
        self.diagnose(focus={'kind': 'error', 'error_message': '_ _ _ _ _ _ _ _ _ _ _ _ _ _ Q'})
        self.assertLess(time.monotonic() - start, 3, 'underscores in the text cannot make the search explode')

    def test_search_reads_messages_not_code(self):
        """A guess at a line of code answers exactly like a wrong guess: no oracle on code or keys."""
        right = self.diagnose(focus={'kind': 'error',
                                     'error_message': "'token_endpoint_auth_method': 'none', 'g"})
        wrong = self.diagnose(focus={'kind': 'error',
                                     'error_message': "'token_endpoint_auth_method': 'none', 'Q"})
        self.assertEqual((right['matched_by'], right['places']), (wrong['matched_by'], wrong['places']))
        self.env['ir.actions.server'].create({
            'name': 'ZZ review probe', 'model_id': self.env.ref('base.model_res_partner').id, 'state': 'code',
            'code': "pwd = 'hunter2!'\nrecords.zz_review_call()\nraise UserError('ZZ review order is locked')"})
        for guess in ("pwd = 'hunter2", 'records.zz_review_c'):
            self.assertFalse(self.diagnose(focus={'kind': 'error', 'error_message': guess})['server_actions'], guess)
        found = self.diagnose(focus={'kind': 'error', 'error_message': 'ZZ review order is locked'})
        self.assertEqual(found['server_actions'][0]['calls'], ['zz_review_call'], 'its message is still found')

    def test_views_answer_with_their_text(self):
        self.env['ir.ui.view'].create({'name': 'zz review view', 'model': 'res.partner', 'type': 'form', 'arch':
            '<form><field name="name" string="ZZ Review Label"/><div class="zz_review_layout"/></form>'})
        self.assertTrue(self.diagnose(focus={'kind': 'error', 'error_message': 'ZZ Review Label'})['views'])
        self.assertFalse(self.diagnose(focus={'kind': 'error', 'error_message': 'zz_review_layout'})['views'],
                         "a view's structure is not searchable, only what it shows")
        hidden = self.env['res.groups'].create({'name': 'zz review group'})
        self.env['ir.ui.view'].create({'name': 'zz review view 2', 'model': 'res.partner', 'type': 'form',
                                       'groups_id': [(6, 0, hidden.ids)],
                                       'arch': '<form><field name="name" string="ZZ Members Only"/></form>'})
        self.assertFalse(self.diagnose(focus={'kind': 'error', 'error_message': 'ZZ Members Only'})['views'],
                         "a view of a group the user is not in")

    def test_facts_without_values(self):
        """Odoo 12: facts are names only (methods, fields, models, errors with their literal message)."""
        facts = code.method_facts(_probe)
        text = json.dumps(facts)
        for value in ('hunter2', 'p4ss', 'sk_live', "'draft'", 'svc', 'url'):
            self.assertNotIn(value, text)
        self.assertIn({'calls': '_post'}, facts)
        self.assertIn({'sets': 'x'}, facts)
        self.assertIn({'calls': 'ir.config_parameter.set_param'}, facts, 'model and method names stay')
        self.assertIn({'raises': 'UserError', 'message': 'ZZ probe order is locked'}, facts, 'error messages stay')

    def test_record_snapshot_without_files(self):
        error, text = self.call(focus={'kind': 'record', 'model': 'ir.attachment'}, context={'record_id': 1})
        self.assertTrue(error)
        self.assertIn('attachment tool', text)
        partner = self.env['res.partner'].create({'name': 'ZZ review partner', 'image': False})
        out = self.diagnose(focus={'kind': 'record', 'model': 'res.partner'},
                            context={'record_id': partner.id, 'fields': ['name', 'image']})
        self.assertNotIn('image', out['case']['values'])
