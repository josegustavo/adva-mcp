"""Changes over MCP follow the form the user sees: a field must be on it, visible and editable there.

Many apps lock fields only in the view (``attrs="{'readonly': [('state', '!=', 'draft')]}"``,
``states="draft"``), so the ORM alone would let an assistant change a confirmed order.
This reads the model's form view as the user gets it from ``get_view``: fields of
groups they lack are already removed, and Odoo 16 has folded ``attrs``, ``states``,
``invisible`` / ``readonly`` (context-dependent ones already evaluated) and the field's
own read-only states into each node's ``modifiers`` (a domain or a boolean). Those domains are evaluated on the record as the
web client does: for a change, on the record as it is; for a new record, on its defaults
plus the given values. A domain that cannot be evaluated here (an unknown field or
operator) counts as locked.
ponytail: the model's default form view, not the one of a specific action/menu.
"""
import json

from lxml import etree

from odoo import _, api, models
from odoo.exceptions import AccessError

FALSE = ('0', 'False', 'false')


class _Unknown(Exception):
    """A modifier domain names something the form values do not have."""


def _leaf_true(leaf, values):
    name, op, wanted = leaf
    if name not in values:
        raise _Unknown(name)
    value = values[name]
    if isinstance(value, list) and op in ('=', '!=') and not isinstance(wanted, list):
        found = wanted in value if wanted is not False else not value  # x2many against one id, or empty
        return found if op == '=' else not found
    if op in ('=', '=='):
        return value == wanted
    if op in ('!=', '<>'):
        return value != wanted
    if op in ('in', 'not in'):
        wanted = wanted if isinstance(wanted, (list, tuple)) else [wanted]
        found = bool(set(value) & set(wanted)) if isinstance(value, list) else value in wanted
        return found if op == 'in' else not found
    if op in ('like', 'ilike', 'not like', 'not ilike'):
        found = str(wanted).lower() in str(value or '').lower()
        return not found if op.startswith('not') else found
    if op in ('<', '>', '<=', '>='):
        if value is False or value is None:
            return False
        return {'<': value < wanted, '>': value > wanted, '<=': value <= wanted, '>=': value >= wanted}[op]
    raise _Unknown(op)


def domain_true(domain, values):
    """A modifier domain (Polish notation, implicit '&') evaluated on field values, as the Odoo 16 web client
    does. Raises _Unknown for a field or operator it cannot evaluate."""
    stack = []
    for token in reversed(list(domain)):
        if token == '!':
            stack.append(not stack.pop())
        elif token in ('&', '|'):
            first, second = stack.pop(), stack.pop()
            stack.append(first and second if token == '&' else first or second)
        elif isinstance(token, (list, tuple)) and len(token) == 3:
            stack.append(_leaf_true(token, values))
        else:
            raise _Unknown(token)
    return all(stack)


class AdvaMcpTools(models.AbstractModel):
    _inherit = 'adva.mcp.tools'

    def _check_form(self, Model, vals, record=None):
        """AccessError naming each field the form does not let this user change on this record."""
        root = self._form_root(Model)
        flag = 'edit' if record else 'create'
        if (root.get(flag) or '').strip() in FALSE:
            raise AccessError(_("%(model)s cannot be %(what)s from its form, so not over MCP either.",
                                model=Model._description or Model._name,
                                what=_('changed') if record else _('created')))
        nodes = self._form_nodes(Model)
        active = Model._active_name
        scope = self._form_values(Model, vals, record, nodes)
        problems = []
        for name in vals:
            if name == active:
                continue  # archived through the app's own Archive action, which lives outside the form
            occurrences = nodes.get(name)
            if not occurrences:
                problems.append(_('%s (not on the form)', name))
                continue
            reasons = [self._locked(node, scope) for node in occurrences]
            if all(reasons):
                problems.append(f'{name} ({reasons[0]})')
        if problems:
            raise AccessError(_(
                "On this %(model)s the form does not let the user change: %(fields)s. Over MCP the assistant can "
                "only change what the user could change on screen; tell the user.",
                model=Model._description or Model._name, fields='; '.join(problems)))

    @api.model
    def _form_root(self, Model):
        return etree.fromstring(Model.get_view(view_type='form')['arch'])

    @api.model
    def _form_nodes(self, Model):
        """{field name: [field nodes]} of the form's own fields (not those inside one2many sub-views)."""
        arch = self._form_root(Model)
        nodes = {}
        for node in arch.iter('field'):
            if any(parent.tag == 'field' for parent in node.iterancestors()):
                continue
            nodes.setdefault(node.get('name'), []).append(node)
        return nodes

    def _form_values(self, Model, vals, record, nodes):
        """What the modifier domains see: the record's values, many2one as an id, x2many as a list of ids."""
        names = [n for n in nodes if n in Model._fields]
        if record:
            data = record.read(names, load=None)[0]
        else:
            data = Model.default_get(names)
            data.update(vals)
        for name in names:
            field = Model._fields[name]
            value = data.setdefault(name, False)
            if field.type == 'many2one' and isinstance(value, (list, tuple)):
                data[name] = value[0] if value else False
            elif field.type in ('one2many', 'many2many'):
                if isinstance(value, list) and value and isinstance(value[0], (list, tuple)):  # default commands
                    value = [i for cmd in value if cmd[0] == 6 for i in cmd[2]] + [cmd[1] for cmd in value
                                                                                  if cmd[0] == 4]
                data[name] = value if isinstance(value, list) else []
        data['id'] = record.id if record else False
        return data

    def _locked(self, node, scope):
        """Why this occurrence of a field cannot be changed, or '' when it can: its own invisible / readonly,
        and the invisible of every container around it (a hidden page or group hides its fields)."""
        if node.get('widget') == 'statusbar' and 'clickable' not in (node.get('options') or ''):
            return _('changed only by the buttons of the form')
        checks = [(node, 'invisible', _('hidden')), (node, 'readonly', _('read-only'))]
        checks += [(parent, 'invisible', _('in a hidden %s', parent.tag)) for parent in node.iterancestors()]
        for element, attr, word in checks:
            try:
                rule = json.loads(element.get('modifiers') or '{}').get(attr)
            except ValueError:
                rule = True  # unreadable: the safe side
            if not rule:
                continue
            if not isinstance(rule, list):
                return word
            try:
                if domain_true(rule, scope):
                    return _('%(word)s when %(expr)s', word=word, expr=rule)
            except (_Unknown, TypeError, IndexError):  # parent.*, client-only values: fail on the safe side
                return _('%(word)s when %(expr)s (cannot be checked outside the screen)', word=word, expr=rule)
        return ''
