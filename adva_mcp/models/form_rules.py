"""Changes over MCP follow the form the user sees: a field must be on it, visible and editable there.

Many apps lock fields only in the view (``readonly="state != 'draft'"``), so the
ORM alone would let an assistant change a confirmed order. This reads the
model's form view as the user gets it (fields of groups they lack are already
removed) and evaluates ``invisible`` / ``readonly`` on the record as the web
client does: for a change, on the record as it is; for a new record, on its
defaults plus the given values. An expression that cannot be evaluated here
(it needs the parent record or a client-only value) counts as locked.
ponytail: the model's default form view, not the one of a specific action/menu.
"""
from lxml import etree

from odoo import _, api, fields, models
from odoo.exceptions import AccessError
from odoo.tools.safe_eval import datetime as safe_datetime, safe_eval

TRUE = ('1', 'True', 'true')
FALSE = ('0', 'False', 'false')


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
        """What the view expressions see: the record's values (many2one as id) and client variables."""
        names = [n for n in nodes if n in Model._fields]
        if record:
            data = record.read(names, load=None)[0]
        else:
            data = Model.default_get(names)
            data.update(vals)
        for name in names:
            field = Model._fields[name]
            data.setdefault(name, False)
            if field.type == 'many2one' and isinstance(data[name], (list, tuple)):
                data[name] = data[name][0] if data[name] else False
            elif field.type in ('one2many', 'many2many') and not isinstance(data[name], list):
                data[name] = []
        user = self.env.user
        data.update({
            'id': record.id if record else False,
            'uid': self.env.uid, 'context': dict(self.env.context),
            'current_company_id': self.env.company.id, 'allowed_company_ids': user.company_ids.ids,
            'today': fields.Date.context_today(user).isoformat(), 'now': fields.Datetime.now().isoformat(),
            'context_today': lambda: fields.Date.context_today(user), 'datetime': safe_datetime,
        })
        return data

    def _locked(self, node, scope):
        """Why this occurrence of a field cannot be changed, or '' when it can: its own invisible / readonly,
        and the invisible of every container around it (a hidden page or group hides its fields)."""
        if node.get('widget') == 'statusbar' and 'clickable' not in (node.get('options') or ''):
            return _('changed only by the buttons of the form')
        checks = [(node, 'invisible', _('hidden')), (node, 'readonly', _('read-only'))]
        checks += [(parent, 'invisible', _('in a hidden %s', parent.tag)) for parent in node.iterancestors()]
        for element, attr, word in checks:
            expr = (element.get(attr) or '').strip()
            if not expr or expr in FALSE:
                continue
            if expr in TRUE:
                return word
            try:
                if safe_eval(expr, dict(scope)):
                    return _('%(word)s when %(expr)s', word=word, expr=expr)
            except Exception:  # noqa: BLE001 - parent.*, client-only values: fail on the safe side
                return _('%(word)s when %(expr)s (cannot be checked outside the screen)', word=word, expr=expr)
        return ''
