"""Read-only MCP tools, run as the calling user.

Odoo access rights and record rules apply as in the web client. On top of
them the user's data profile limits which models are reachable, and some
things are never served: technical/credential models (BLOCKED_PREFIXES)
and secret-looking fields (SECRET_FIELD). A field that points to a model
the user cannot reach is hidden and cannot be read, searched or grouped by.

ponytail: the scope is enforced in these tools (the only way in), not in
the ORM; a new tool that reads models must go through ``_check_model``,
``_check_domain``, ``_check_fields`` and ``_check_order``.

Extend: inherit ``adva.mcp.tools``, append a spec in ``_tool_specs`` and
add ``_tool_<name>(self, **arguments)``.
"""
import re
from urllib.parse import parse_qsl, urlsplit

from odoo import _, api, models, tools
from odoo.exceptions import AccessError, UserError
from .domain import Domain
from odoo.tools import html2plaintext
from odoo.tools.safe_eval import safe_eval

from . import schema
from .adva_mcp import PARAM, TOOL_ALIASES

# Only framework plumbing is named here (base, web, mail), so nothing depends
# on which apps are installed; names of models that are not installed are
# ignored. Everything else, ir.* included, goes through the generic rules:
# admin-only models and fields, secret names, the owner record (_owner_domain),
# the data profile and Odoo's own access rights.
BLOCKED_PREFIXES = (
    'base.', 'bus.',
    # this module's own plumbing: logins, tokens, drafts, the call log, profiles (skills are ordinary records)
    'adva.mcp.oauth.', 'adva.mcp.key.', 'adva.mcp.draft', 'adva.mcp.download', 'adva.mcp.upload', 'adva.mcp.log', 'adva.mcp.profile',
    'res.users.apikeys', 'res.users.identitycheck', 'res.users.settings', 'res.users.deletion',
    # mail plumbing: who follows or was notified of records the user may not read
    'mail.followers', 'mail.notification', 'mail.mail', 'mail.tracking.value', 'mail.message',
)
# A row that points to any record by model name + id (attachments, activities, ratings, custom models...).
OWNER_PAIRS = (('res_model', 'res_id'), ('model', 'res_id'))
SECRET_FIELD = re.compile(
    r'(^|_)(password|passwd|passphrase|secrets?|tokens?|api_?keys?|private_key|credentials?|totp\w*|otp|pin'
    r'|webhook\w*)(_|$)|_keys?$', re.I)
# Groups whose models and fields are configuration (connectors, keys, servers).
ADMIN_GROUPS = ('base.group_system', 'base.group_erp_manager')
# Accounts and permissions are never changed over MCP, whatever the user's rights.
NO_WRITE_MODELS = frozenset({'res.users', 'res.groups'})
# Lookups (all in base) a listed-mode profile always reads, so links to them are not empty.
LOOKUP_MODELS = frozenset({
    'res.users', 'res.company', 'res.currency', 'res.country', 'res.country.state',
    'res.lang', 'res.partner.category',
})
DEFAULT_SKIP_TYPES = frozenset({'binary', 'one2many', 'properties', 'properties_definition'})
AGGREGATORS = frozenset({'sum', 'avg', 'min', 'max', 'count', 'count_distinct', 'bool_and', 'bool_or'})
SUBDOMAIN_OPERATORS = frozenset({'any', 'not any'})
# 'any!' searches the sub-domain without the user's access rules.
SUDO_OPERATORS = frozenset({'any!', 'not any!'})
DEFAULT_LIMIT = 80
THREAD_LIMIT = 30
MAX_LIMIT = 200
READ_ONLY = {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}

_MODEL = {'type': 'string', 'description': 'Technical model name, e.g. "sale.order".'}
_DOMAIN = {'type': 'array', 'items': {}, 'default': [],
           'description': 'Odoo domain, e.g. [["state", "=", "sale"]]. Empty: all records.'}


def _schema(required=(), **properties):
    return {'type': 'object', 'properties': properties, 'required': list(required)}


class AdvaMcpTools(models.AbstractModel):
    _name = 'adva.mcp.tools'
    _description = 'MCP Tools'

    # ------------------------------------------------------------ catalog
    @api.model
    def _tool_specs(self):
        specs = [
            ('odoo_models', 'List the Odoo models you can read, to find the model a question is about.',
             _schema(query={'type': 'string', 'description': 'Words in the model label or technical name.'})),
            ('odoo_browse',
             'Read a model the way its list screen does: rows, a count, or groups with totals, plus on '
             'request its field definitions and one record with its chatter. Examples: rows '
             '{"model": "sale.order", "domain": [["state", "=", "sale"]], "fields": ["name", "amount_total"]}; '
             'count only {"limit": 0}; totals {"groupby": ["user_id", "date_order:month"], '
             '"aggregates": ["amount_total:sum"]}; fields {"describe": true, "limit": 0}; '
             'a record and its messages {"record": 42, "thread": true, "limit": 0}.',
             _schema([], model=_MODEL, url={'type': 'string', 'description': (
                 'An Odoo link the user pasted (e.g. .../web#id=42&model=sale.order or .../web#action=123): opens that record, '
                 'or that menu\'s list with its filter. Instead of or with model.')}, domain=_DOMAIN,
                     fields={'type': 'array', 'items': {'type': 'string'},
                             'description': 'Fields of the rows (and of the record). Empty: the stored fields.'},
                     groupby={'type': 'array', 'items': {'type': 'string'}, 'maxItems': 3,
                              'description': 'Group by these fields; dates may use :day/:week/:month/'
                                             ':quarter/:year. Returns groups instead of rows.'},
                     aggregates={'type': 'array', 'items': {'type': 'string'},
                                 'description': 'With groupby: "field:sum|avg|min|max|count|count_distinct". '
                                                'The record count of each group always comes.'},
                     orderby={'type': 'string', 'description': 'e.g. "date_order desc" or, with groupby, '
                                                               '"amount_total:sum desc".'},
                     offset={'type': 'integer', 'default': 0, 'minimum': 0, 'description': 'Rows or groups to skip.'},
                     limit={'type': 'integer', 'default': DEFAULT_LIMIT, 'minimum': 0, 'maximum': MAX_LIMIT,
                            'description': 'Rows or groups to return. 0: only the count.'},
                     describe={'type': 'boolean', 'description': 'Add the fields you can read and filter by.'},
                     record={'type': 'integer', 'minimum': 1, 'description': 'Add this record (by id) with the given fields.'},
                     thread={'type': 'boolean', 'description': 'With record: add its recent chatter messages.'})),
        ]
        return [{'name': n, 'title': n, 'description': d, 'inputSchema': s, 'annotations': READ_ONLY}
                for n, d, s in specs]

    @api.model
    def _call(self, name, arguments):
        specs = {s['name']: s for s in self._tool_specs()}
        name = TOOL_ALIASES.get(name, name)
        if name not in specs:
            raise UserError(_("Unknown tool '%(name)s'. Tools: %(tools)s", name=name, tools=', '.join(specs)))
        arguments = arguments or {}
        problems = schema.errors(arguments, specs[name]['inputSchema'])
        if problems:
            raise UserError(_("Fix these arguments of %(name)s and call it again: %(problems)s",
                              name=name, problems='; '.join(problems)))
        # null means "not given": the tool's own default applies
        return getattr(self, f'_tool_{name}')(**{k: v for k, v in arguments.items() if v is not None})

    # ------------------------------------------------------------ scope
    @api.model
    def _model_allowed(self, name):
        """The user's assistant may read this model's records."""
        return self._model_visibility(name) == 'full'

    @api.model
    def _model_visibility(self, name):
        """'full', 'name' (outside a "listed" profile: links show the record's name, not its data) or None."""
        if not name or name not in self.env or self._mcp_model_excluded(name):
            return None
        Model = self.env[name]
        if Model._abstract or Model._transient or self._admin_only(name):
            return None
        profile = self.env.user.sudo()._adva_mcp_profile()
        if not profile or profile.model_mode == 'all':
            return 'full'
        listed = name in profile.model_ids.mapped('model')
        if profile.model_mode == 'listed':
            # Rows that belong to another record (files, activities...) are already limited to the records of
            # listed models by _owner_domain, so they need no listing of their own.
            owned = self._owner_pair(Model) is not None
            return 'full' if listed or owned or name in self._mcp_lookup_models() else 'name'
        return None if listed else 'full'  # "all except": the administrator chose to leave these out

    # ------------------------------------------------------------ policy: override these to extend
    @api.model
    def _mcp_blocked_prefixes(self):
        """Model name prefixes never served. Extend: ``return super()._mcp_blocked_prefixes() + ('my.model',)``."""
        return BLOCKED_PREFIXES

    @api.model
    def _mcp_lookup_models(self):
        """Models a "listed" data profile always reads, so links to them are not empty."""
        return LOOKUP_MODELS

    @api.model
    def _mcp_no_write_models(self):
        """Models never created or changed over MCP, whatever the user's rights."""
        return NO_WRITE_MODELS

    @api.model
    def _mcp_model_excluded(self, name):
        """Never served: framework models, models an addon marks ``_mcp_exclude = True`` (no dependency on this
        module needed: the attribute is ignored without it), and models listed in MCP settings."""
        if name.startswith(tuple(self._mcp_blocked_prefixes())):
            return True
        if any(cls.__dict__.get('_mcp_exclude') for cls in type(self.env[name]).__mro__):
            return True
        return name in self._setting_list('excluded_models')

    @api.model
    def _mcp_secret_field(self, Model, name):
        """Never served: secret-looking names, fields reserved to administrators, fields an addon lists in
        ``_mcp_exclude_fields`` on its model, and fields listed in MCP settings."""
        return bool(SECRET_FIELD.search(name)) or self._admin_field(Model, name) or name in self._excluded_fields(Model)

    def _excluded_fields(self, Model):
        names = set()
        for cls in type(Model).__mro__:  # every addon that extends the model may add its own
            names.update(cls.__dict__.get('_mcp_exclude_fields', ()))
        prefix = Model._name + '.'
        names.update(f[len(prefix):] for f in self._setting_list('excluded_fields') if f.startswith(prefix))
        return names

    @api.model
    def _setting_list(self, key):
        value = self.env['ir.config_parameter'].sudo().get_param(PARAM + key) or ''
        return [item.strip() for item in value.split(',') if item.strip()]

    @api.model
    @tools.ormcache('name')  # cleared by Odoo 18 when model permissions change
    def _admin_only(self, name):
        """True when only Settings/Access administrators may read *name*: configuration, never served.

        Works for any installed or custom model: it reads the model's permissions, not its name.
        """
        admins = set()
        for xmlid in ADMIN_GROUPS:
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                # Odoo 18: the groups that include this one (it has no all_implied_by_ids)
                including = self.env['res.groups'].sudo().search([]).filtered(lambda g: group in g.trans_implied_ids)
                admins |= set(including.ids) | {group.id}
        readers = self.env['ir.model.access'].sudo().search([('model_id.model', '=', name), ('perm_read', '=', True)])
        if not readers or not all(r.group_id for r in readers):  # mapped() drops accesses without a group
            return False  # nobody, or everyone (an access without a group), may read it
        return set(readers.group_id.ids) <= admins

    # ------------------------------------------------------------ owner record
    def _owner_pair(self, Model):
        for model_field, id_field in OWNER_PAIRS:
            mf, idf = Model._fields.get(model_field), Model._fields.get(id_field)
            if mf and idf and mf.store and idf.store and mf.type in ('char', 'selection') \
                    and idf.type in ('integer', 'many2one_reference'):
                return model_field, id_field
        return None

    def _owner_domain(self, Model, depth=0):
        """Rows that point to a record by model + id are seen only when that record is: of a model the
        user's assistant may read, and readable by the user (their record rules, its own owner rule, archived
        included). Rows that point nowhere (a meeting not linked to anything) are ordinary records: Odoo's
        rules decide, and the model must be reachable in the profile on its own. Part of the search, so
        counts and pages are exact. Generic: any model with such a pair, from any app.
        """
        pair = self._owner_pair(Model)
        if not pair:
            return Domain.TRUE
        model_field, id_field = pair
        owners = [row[0] for row in Model.sudo()._read_group([(model_field, '!=', False)], [model_field])]
        clauses = []
        for owner in owners:
            if owner == Model._name or owner not in self.env or not self._model_allowed(owner):
                continue
            Owner = self.env[owner].with_context(active_test=False)
            if not Owner.has_access('read'):
                continue  # the user cannot read that app at all: its rows are not theirs to see
            owner_rule = self._owner_domain(Owner, depth + 1) if depth < 2 else Domain.TRUE
            clauses.append(Domain(model_field, '=', owner) & Domain(id_field, 'in', Owner._search(owner_rule)))
        if self._reachable_on_its_own(Model._name):
            clauses.append(Domain(model_field, '=', False) | Domain(id_field, 'in', [0, False]))
        return Domain.OR(clauses) if clauses else Domain.FALSE

    @api.model
    def _reachable_on_its_own(self, name):
        """In an "only listed" profile, a model that belongs to records (files, activities) is reached
        through those records; its rows that belong to nothing need the model itself to be listed."""
        profile = self.env.user.sudo()._adva_mcp_profile()
        if not profile or profile.model_mode != 'listed':
            return True
        return name in profile.model_ids.mapped('model') or name in self._mcp_lookup_models()

    def _get_record(self, Model, record_id):
        """One record by id under the same rules as a search (owner rule included), or UserError."""
        record = Model.search(Domain.AND([self._owner_domain(Model), Domain('id', '=', int(record_id))]))
        if not record:
            raise UserError(_("%(model)s %(id)s does not exist or is not available to you.",
                              model=Model._name, id=record_id))
        return record

    @api.model
    def _mcp_tool_models(self):
        """Models served only by their own tool: {model: tool}. Extend with super() | {...}."""
        return {'ir.attachment': 'odoo_attachment'}

    @api.model
    def _check_model(self, name, via=None):
        tool = self._mcp_tool_models().get(name)
        if tool and via != tool:
            raise UserError(_("%(model)s is served by the %(tool)s tool; use it instead.", model=name, tool=tool))
        if not self._model_allowed(name):
            raise AccessError(_(
                "Model '%s' is not available to you over MCP. Do not look for another way to "
                "reach this data; tell the user, who can ask an administrator.", name))
        return self.env[name]

    def _readable_fields(self, Model):
        """{name: fields_get description} of the fields this user may read over MCP."""
        described = Model.fields_get(attributes=['string', 'type', 'relation', 'required', 'selection',
                                                 'help', 'store'])
        return {
            name: desc for name, desc in described.items()
            if not self._mcp_secret_field(Model, name)
            and (not desc.get('relation') or self._model_allowed(desc['relation'])
                 or (desc['type'] in ('many2one', 'many2many') and self._model_visibility(desc['relation']) == 'name'))
            and self._related_allowed(Model, name)
        }

    @staticmethod
    def _admin_field(Model, name):
        """Fields reserved to administrators (API keys, server settings of any app) are never served."""
        field = Model._fields.get(name)
        return bool(field and field.groups and any(g in field.groups for g in ADMIN_GROUPS))

    def _related_allowed(self, Model, name, depth=0):
        """A related field must not read through a model the user cannot reach.

        ponytail: plain computed fields are not traced; a compute that reads
        a blocked model shows its result.
        """
        field = Model._fields.get(name)
        if not field or not field.related:
            return True
        if depth > 5:
            return False
        for hop in field.related.split('.'):
            field = Model._fields.get(hop)
            if not field or self._mcp_secret_field(Model, hop) or not self._related_allowed(Model, hop, depth + 1):
                return False
            if field.relational:
                if not self._model_allowed(field.comodel_name):
                    return False
                Model = self.env[field.comodel_name]
        return True

    def _check_path(self, Model, path):
        """(model, field) reached at the end of a dotted field path, or AccessError.

        A field with ``bypass_search_access`` is searched without the user's
        access rules, so a path may end on it but never go through it.
        ponytail: delegation (_inherits) fields also bypass and are allowed;
        the parent record's rules usually mirror the child's.
        """
        field = None
        hops = path.split('.')
        for i, name in enumerate(hops):
            name = name.split(':')[0]  # date granularity: date_order:month
            desc = self._readable_fields(Model).get(name)
            if not desc and name != 'id':
                raise AccessError(_("Field '%(field)s' of %(model)s is not available to you over MCP.",
                                    field=name, model=Model._name))
            field = Model._fields[name]
            if desc and desc.get('relation'):
                if i < len(hops) - 1 and self._bypasses(field):
                    raise AccessError(_("Searching through %(model)s.%(field)s is not available over MCP.",
                                        model=Model._name, field=name))
                if i < len(hops) - 1 and not self._model_allowed(desc['relation']):
                    raise AccessError(_("%(field)s shows only the name of its record; searching inside %(model)s "
                                        "is not available to you over MCP.", field=name, model=desc['relation']))
                Model = self.env[desc['relation']]
        return Model, field

    @staticmethod
    def _bypasses(field):
        return (getattr(field, 'bypass_search_access', False) or getattr(field, 'auto_join', False)) and not getattr(field, 'delegate', False)

    def _check_domain(self, Model, domain):
        if not isinstance(domain, (list, tuple)):
            raise UserError(_("The domain must be a list."))
        for leaf in domain:
            if isinstance(leaf, (list, tuple)) and len(leaf) == 3 and isinstance(leaf[0], str):
                operator = str(leaf[1]).lower()
                if operator in SUDO_OPERATORS:
                    raise AccessError(_("The operator '%s' is not available over MCP; use 'any'.", leaf[1]))
                target, field = self._check_path(Model, leaf[0])
                if operator in SUBDOMAIN_OPERATORS:
                    if not self._model_allowed(target._name):
                        raise AccessError(_("Searching inside %s is not available to you over MCP.", target._name))
                    if field is not None and self._bypasses(field):
                        raise AccessError(_("Searching through %(model)s.%(field)s is not available over MCP.",
                                            model=Model._name, field=leaf[0]))
                    if isinstance(leaf[2], (list, tuple)):
                        self._check_domain(target, leaf[2])
        return list(domain)

    def _check_order(self, Model, order):
        for part in (order or '').split(','):
            if part.strip() and not part.strip().startswith('__count'):
                self._check_path(Model, part.split()[0])
        return order or None

    def _check_fields(self, Model, names):
        readable = self._readable_fields(Model)
        if not names:
            return [n for n, d in readable.items() if d.get('store') and d['type'] not in DEFAULT_SKIP_TYPES]
        hidden = [n for n in names if n not in readable and n != 'id']
        if hidden:
            raise AccessError(_("These fields of %(model)s are not available to you over MCP: %(fields)s",
                                model=Model._name, fields=', '.join(hidden)))
        return list(names)

    # ------------------------------------------------------------ tools
    def _tool_odoo_models(self, query=''):
        domain = [('transient', '=', False)]
        if query:
            domain += ['|', ('name', 'ilike', query), ('model', 'ilike', query)]
        found = self.env['ir.model'].sudo().search(domain, order='model')
        rows = [{'model': m.model, 'name': m.name} for m in found
                if self._model_allowed(m.model) and self.env[m.model].has_access('read')]
        return rows[:100]

    def _tool_odoo_browse(self, model=None, url=None, domain=(), fields=(), groupby=(), aggregates=(), orderby=None,
                          offset=0, limit=DEFAULT_LIMIT, describe=False, record=None, thread=False):
        opened = self._from_url(url) if url else {}
        if opened:
            if model and model != opened['model']:
                raise UserError(_('The link is about %(link)s, not %(model)s.', link=opened['model'], model=model))
            model, record = opened['model'], record or opened.get('id')
        if not model:
            raise UserError(_('Give model or url.'))
        Model = self._check_model(model).with_context(bin_size=True)
        given_domain = bool(domain)
        domain = Domain.AND([self._owner_domain(Model), Domain(self._check_domain(Model, domain)),
                             Domain(opened.get('domain') or [])])
        limit = DEFAULT_LIMIT if limit is None else max(0, min(int(limit), MAX_LIMIT))
        offset = max(0, int(offset or 0))
        # Opening one record (by id or a link) with no list asked: no count of the whole model, it misleads.
        only_record = record and not limit and not opened.get('domain') and not given_domain
        out = {'model': model} if only_record else {'model': model, 'count': Model.search_count(domain)}
        if groupby and limit:
            out['groups'] = self._groups(Model, domain, list(groupby), list(aggregates or ()), orderby,
                                         offset, limit)
        elif limit:
            out['rows'] = Model.search_read(domain, self._check_fields(Model, fields), offset=offset,
                                            limit=limit, order=self._check_order(Model, orderby))
        if opened:
            out['from_url'] = {k: opened[k] for k in ('id', 'action') if opened.get(k)}
        if describe:
            out['describe'] = self._describe(Model)
        if record:
            out['record'] = self._record(Model, record, fields, thread)
        return out

    @staticmethod
    def _record_path(model, res_id):
        """A record's link path. Odoo 17 has no /odoo/<model>/<id> (came in 18): the web client hash."""
        return f'/web#id={res_id}&model={model}&view_type=form'

    def _from_url(self, url):
        """{model, id, action, domain} from an Odoo link of this server: /odoo/<path|action-N|model>/<id>...
        or the older /web#model=...&id=...&action=... An action brings its list filter (its domain).
        ponytail: the action's default search filters are not applied.
        """
        parts = urlsplit(url.strip())
        base = urlsplit(self._base_url())
        if parts.netloc and parts.netloc != base.netloc:
            raise UserError(_('This link is not of this Odoo (%s).', base.netloc))
        model = record_id = action = None
        if parts.fragment and '=' in parts.fragment:  # /web#id=..&model=..&action=..
            query = dict(parse_qsl(parts.fragment))
            model, action = query.get('model'), self._url_action(query.get('action'))
            record_id = int(query['id']) if query.get('id', '').isdigit() else None
        else:
            segments = [seg for seg in parts.path.split('/') if seg][1:] if parts.path.startswith('/odoo') else []
            for seg in segments:
                if seg.isdigit():
                    record_id = int(seg)
                elif seg.startswith('action-'):
                    action, model, record_id = self._url_action(seg[len('action-'):]), None, None
                elif '.' in seg and seg in self.env:
                    model, action, record_id = seg, None, None
                elif seg != 'new':
                    action, model, record_id = self._url_action(seg, by_path=True), None, None
        if action:
            model = model or action.res_model
        if not model:
            raise UserError(_('This link does not point to records (it may be a dashboard or a setting).'))
        out = {'model': model, 'id': record_id}
        if action:
            out['action'] = action.name
            if not record_id and action.domain:
                try:
                    out['domain'] = safe_eval(action.domain, {
                        'uid': self.env.uid, 'user': self.env.user, 'context': dict(self.env.context),
                        'allowed_company_ids': self.env.user.company_ids.ids,
                        'current_company_id': self.env.company.id})
                except Exception:  # noqa: BLE001 - the menu's filter needs values only the screen has
                    raise UserError(_("This menu's filter can only be applied on screen; ask with model and a "
                                      "domain instead.")) from None
        return out

    def _url_action(self, ref, by_path=False):
        if not ref:
            return None
        # sudo: only the action's definition (model, list filter) is read; the records stay the user's
        Actions = self.env['ir.actions.act_window'].sudo()
        if by_path:
            action = Actions.search([('path', '=', ref)], limit=1)
        elif str(ref).isdigit():
            action = Actions.browse(int(ref)).exists()
        else:
            action = self.env.ref(ref, raise_if_not_found=False)
            action = action.sudo() if action and action._name == 'ir.actions.act_window' else Actions
        if action and action.groups_id and not (action.groups_id & self.env.user.groups_id):
            return None  # a menu this user does not have
        return action or None

    def _groups(self, Model, domain, groupby, aggregates, orderby, offset, limit):
        """Flat groups: one row per combination of the groupby values.

        ponytail: flat, not a nested tree; nest when several levels of totals are needed.
        """
        for spec in groupby:
            self._check_path(Model, spec)
        aggregates = [a for a in aggregates if a != '__count']
        for spec in aggregates:
            name, _sep, func = spec.partition(':')
            if func not in AGGREGATORS:
                raise UserError(_("Aggregate '%s' must be 'field:function' with a function among: %s",
                                  spec, ', '.join(sorted(AGGREGATORS))))
            self._check_path(Model, name)
        aggregates = ['__count'] + aggregates
        rows = Model._read_group(domain, groupby, aggregates, offset=offset, limit=limit,
                                 order=self._check_order(Model, orderby))

        def value(v):
            if isinstance(v, models.BaseModel):
                return {'id': v.id, 'name': v.display_name} if len(v) == 1 \
                    else [{'id': r.id, 'name': r.display_name} for r in v]
            return v
        keys = groupby + ['count'] + aggregates[1:]
        return [{k: value(v) for k, v in zip(keys, row)} for row in rows]

    def _describe(self, Model):
        out = {}
        for name, desc in self._readable_fields(Model).items():
            out[name] = {k: v for k, v in desc.items() if v not in (None, False, '', [])}
            if out[name].get('help'):
                out[name]['help'] = out[name]['help'][:300]
        return out

    def _record(self, Model, record_id, fields, thread):
        rec = self._get_record(Model, record_id)
        out = rec.read(self._check_fields(Model, fields))[0]
        if thread:
            if 'message_ids' not in Model._fields or 'mail.message' not in self.env:
                raise UserError(_("%s has no chatter.", Model._name))
            # As the user: mail.message rules hide what they may not read.
            messages = self.env['mail.message'].search(
                [('model', '=', Model._name), ('res_id', '=', rec.id),
                 ('message_type', 'in', ('email', 'comment', 'email_outgoing', 'auto_comment'))],
                limit=THREAD_LIMIT, order='id desc')
            out['thread'] = [{
                'id': m.id, 'date': m.date, 'author': m.author_id.display_name or m.email_from,
                'type': m.message_type, 'subtype': m.subtype_id.name, 'subject': m.subject or None,
                'body': html2plaintext(m.body or '').strip(),
            } for m in messages]
        return out
