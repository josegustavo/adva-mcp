"""odoo_diagnose, the parts read from the database: accesses, the layer that refuses a record, the form's
buttons as the user sees them, and the live places an error text can sit (server actions, views).

Server action code is never returned (it may hold keys): only its name, model and the method names it
calls. A text matching a credential-looking line never answers, so a key cannot be guessed.
"""
import re

from lxml import etree

from odoo import _, models
from odoo.exceptions import AccessError, UserError
from odoo.osv import expression
from odoo.tools.safe_eval import safe_eval
from .domain import Domain

from . import diagnose_code as code
from .adva_mcp import error_text

OPERATIONS = (('c', 'create'), ('r', 'read'), ('u', 'write'), ('d', 'delete'))
MAX_HITS = 8
_CALLED = re.compile(r'\.(\w+)\(')


def _cut(text, limit=400):
    text = text or ''
    return text if len(text) <= limit else text[:limit - 3] + '...'


def _like(text):
    # % and _ typed by the caller are text, not wildcards (else "%%%" lists everything)
    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


VIEW_TEXT_ATTRS = {'string', 'help', 'confirm', 'placeholder', 'title', 'aria-label', 'sum'}


class AdvaMcpTools(models.AbstractModel):
    _inherit = 'adva.mcp.tools'

    # ------------------------------------------------------------ access
    def _diagnose_access(self, name):
        """What the user may do on the model, and every access of it: access rights (by group) and record rules
        (by group, or global for everyone), with operations, filter, and whether it applies to this user."""
        Model = self.env[name]
        out = {op: Model.browse().has_access(op) for op in ('read', 'write', 'create', 'unlink')}
        mine = self.env.user.groups_id
        everyone = _('everyone')
        rows = [{
            'name': _cut(a.name, 120), 'kind': 'access_right', 'group': a.group_id.full_name or everyone,
            'applies_to_user': not a.group_id or a.group_id in mine,
            'operations': [op for op in ('read', 'write', 'create', 'unlink') if a['perm_' + op]], 'domain': None,
        } for a in self.env['ir.model.access'].sudo().search([('model_id.model', '=', name)], limit=40)]
        rows += [{
            'name': _cut(r.name, 120), 'kind': 'record_rule' if r.groups else 'global_rule',
            'group': ', '.join(r.groups.mapped('full_name')) or everyone,
            'applies_to_user': not r.groups or bool(r.groups & mine),
            'operations': [op for op in ('read', 'write', 'create', 'unlink') if r['perm_' + op]],
            'domain': _cut(r.domain_force) or None,
        } for r in self.env['ir.rule'].sudo().search([('model_id.model', '=', name)], limit=40)]
        out['accesses'] = sorted(rows, key=lambda row: not row['applies_to_user'])
        return out

    def _diagnose_blockers(self, Model, record_id):
        """Why the user cannot read this record, outermost layer first; [] when they can. Never a value of it:
        Odoo's refusal reads the same for every layer, so "why can't I see X" needs this."""
        if not Model.browse().has_access('read'):
            groups = self.env['ir.model.access'].sudo().search([
                ('model_id.model', '=', Model._name), ('perm_read', '=', True), ('group_id', '!=', False)]).group_id
            return [{'layer': 'access_rights', 'groups_with_read': groups.mapped('full_name')[:10],
                     'reason': _("No access right of this user's groups lets them read this model.")}]
        record = Model.browse(record_id)
        if not record.sudo().with_context(active_test=False).exists():
            return [{'layer': 'record', 'reason': _('No record with this id (deleted, or it never existed).')}]
        if not record.has_access('read'):
            failed = self._diagnose_failing_rules(record)
            out = [{'layer': 'record_rule', 'rule': r.name, 'id': r.id, 'global': True} for r in failed if not r.groups]
            local = failed.filtered('groups')
            if local:
                out.append({'layer': 'record_rule', 'global': False, 'rules': local.mapped('name')[:10],
                            'reason': _("None of the rules of this user's groups matches the record.")})
            return out or [{'layer': 'record_rule', 'reason': _('A parent record (inherited model) is refused.')}]
        if not Model.search_count(Domain.AND([self._owner_domain(Model), Domain('id', '=', record.id)])):
            return [{'layer': 'mcp', 'check': 'owner_record', 'reason': _(
                "It is attached to a record you cannot read, or of a model outside your MCP data profile. "
                "A check of MCP only: in Odoo the user's own access rules apply.")}]
        return []

    def _diagnose_failing_rules(self, record):
        """The read rules of this user that keep *record* out (Odoo 12 has no ir.rule._get_failing): the
        global ones it does not match, and the group ones when it matches none of them."""
        Rule, user = self.env['ir.rule'].sudo(), self.env.user
        rules = Rule.search([('model_id.model', '=', record._name), ('perm_read', '=', True)]).filtered(
            lambda r: not r.groups or r.groups & user.groups_id)
        context = Rule.sudo(user)._eval_context()  # the rule's variables (user, time...) for this user

        def matches(rule):
            domain = expression.normalize_domain(safe_eval(rule.domain_force or '[]', context))
            return bool(record.sudo().with_context(active_test=False).search_count(
                expression.AND([[('id', '=', record.id)], domain])))
        failing = rules.filtered(lambda r: not r.groups and not matches(r))
        local = rules.filtered('groups')
        if local and not any(matches(r) for r in local):
            failing |= local
        return failing

    # ------------------------------------------------------------ buttons
    def _diagnose_buttons(self, name, element=None, limit=40):
        """Buttons of the form as this user sees it (inherited views applied, other groups' buttons removed),
        plus its Action menu, each resolved to the method or action it runs. *element*: label or name filter."""
        try:
            root = etree.fromstring(self.env[name].fields_view_get(view_type='form')['arch'])
        except (AccessError, UserError, ValueError, etree.XMLSyntaxError) as e:
            return [{'error': _cut(error_text(e), 200)}]
        want = (element or '').strip().lower()
        out = []
        for node in root.iter('button'):
            label = (node.get('string') or ' '.join(node.itertext()).strip() or node.get('help')
                     or node.get('title') or '').strip()
            ref = node.get('name') or ''
            if want and want not in ref.lower() and want not in label.lower():
                continue
            button = {'label': label, 'name': ref, 'type': node.get('type') or 'object'}
            button.update({attr: _cut(node.get(attr), 300) for attr in ('invisible', 'states', 'attrs', 'context',
                                                                        'confirm') if node.get(attr)})
            if button['type'] == 'action':
                button.update(self._diagnose_action(ref))
            elif ref:
                chain = self._diagnose_chain(self.env[name], ref, limit=5)
                func = code.function_of(getattr(type(self.env[name]), ref, None))
                button['method_chain'] = chain or _('not a method of this model')
                if chain and func and not code.hidden(ref):
                    button['calls'] = code.callees(func)[:20]
            out.append(button)
        menu = []
        for binding in self.env['ir.actions.actions'].get_bindings(name).values():
            for action in binding:
                if not want or want in (action.get('name') or '').lower():
                    menu.append(dict({'label': action.get('name'), 'where': _('Action menu'), 'type': 'action'},
                                     **self._diagnose_action(action['id'])))
        return out[:limit] + menu[:limit]

    def _diagnose_action(self, ref):
        """What an action opens or runs, by id or xml id; models this user's assistant may not read unnamed."""
        Actions = self.env['ir.actions.actions'].sudo()
        action = Actions.browse(int(ref)).exists() if str(ref).isdigit() else \
            self.env.ref(str(ref), raise_if_not_found=False)
        if not action or not action._name.startswith('ir.actions.'):
            return {'error': _('Action %s not found.') % ref}
        action = self.env[action.type].sudo().browse(action.id)
        info = {'action_name': action.name, 'action_kind': action.type}
        unavailable = _('a model not available to you')

        def model(name):
            return name if name and not self._mcp_refusal(name) else unavailable
        if action.type == 'ir.actions.act_window':
            info.update(opens_model=model(action.res_model), view_mode=action.view_mode)
        elif action.type == 'ir.actions.server':
            info.update(server_kind=action.state, on_model=model(action.model_id.model))
            if action.state == 'code':  # ponytail: names only, never the stored Python; regex, not a parser
                info['calls'] = sorted({n for n in _CALLED.findall(action.code or '') if not code.hidden(n)})[:20]
        elif action.type == 'ir.actions.report':
            info.update(report_name=action.report_name)
        return info

    # ------------------------------------------------------------ live search
    def _diagnose_clean(self, content, text):
        """The phrase is in the message text of *content* (string literals with a space), not in its code."""
        return bool(re.search(code.phrase_pattern(text), code.prose(content), re.I))

    def _diagnose_view_text(self, arch):
        """What a view shows people: its text and its labels, help and confirmations; not its structure."""
        try:
            root = etree.fromstring((arch or '').encode())
        except (etree.XMLSyntaxError, ValueError):
            return ''
        texts = [t for t in root.itertext() if t.strip()]
        texts += [v for el in root.iter() if isinstance(el.tag, str)
                  for k, v in el.attrib.items() if k in VIEW_TEXT_ATTRS]
        return '\n'.join(texts)

    def _diagnose_for_user(self, record):
        """Views (and server actions, where they have groups) restricted to groups show only to their members.
        Odoo 12 server actions have no groups."""
        groups = record.groups_id if 'groups_id' in record._fields else None
        return not groups or bool(groups & self.env.user.groups_id)

    def _diagnose_phrase_domain(self, fields, text):
        variants = {text, '_'.join(text.split())}
        leaves = [(f, 'ilike', _like(v)) for f in fields for v in variants]
        return ['|'] * (len(leaves) - 1) + leaves

    def _diagnose_server_actions(self, text):
        """Python server actions holding the text in their name or code (also ones made in the interface)."""
        found = self.env['ir.actions.server'].sudo().search(
            [('state', '=', 'code')] + self._diagnose_phrase_domain(('code', 'name'), text), limit=MAX_HITS)
        needle = re.compile(code.phrase_pattern(text), re.I)
        out = []
        for action in found:
            if self._mcp_refusal(action.model_id.model) or not self._diagnose_for_user(action) or not (
                    needle.search(action.name or '') or self._diagnose_clean(action.code, text)):
                continue
            info = self._diagnose_action(action.id)
            info['in_action_menu_of'] = action.binding_model_id.model or None
            info['xml_id'] = action.get_external_id().get(action.id) or _('made in the interface (no file)')
            out.append(info)
        return out

    def _diagnose_views(self, text):
        """Views as they are in the database (inherited ones and ones edited or made in the interface)."""
        found = self.env['ir.ui.view'].sudo().search(self._diagnose_phrase_domain(('arch_db',), text),
                                                     limit=MAX_HITS)
        return [{
            'view_id': v.id, 'name': v.name, 'type': v.type, 'model': v.model or None,
            'xml_id': v.get_external_id().get(v.id) or _('made in the interface (no file)'),
            'inherits': v.inherit_id.get_external_id().get(v.inherit_id.id) if v.inherit_id else None,
        } for v in found if not (v.model and self._mcp_refusal(v.model)) and self._diagnose_for_user(v)
            and re.search(code.phrase_pattern(text), self._diagnose_view_text(v.arch_db), re.I)]
