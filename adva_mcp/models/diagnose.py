"""odoo_diagnose: how Odoo behaves behind a screen, as facts, for the users of the groups set in MCP settings.

Kinds: record (a snapshot, or which layer refuses it), field (compute, related, inverse
or who writes it), method (override chain with facts, callee trace), error (where a
text lives: Python of installed modules, server actions, views), explore (several fields
and methods of one model). Nothing is told about a model the user's assistant may not
read (_mcp_refusal); facts of methods with a secret-looking name are hidden; code text
never leaves (diagnose_code). Access, buttons and live search are in diagnose_access.py.
ponytail: Odoo 12 bundles JavaScript through QWeb asset templates (no ir.asset), so the
error search does not cover the app's JavaScript.
"""
import difflib
import os

from odoo import _, api, models
from odoo.exceptions import AccessError, UserError

from . import diagnose_code as code
from .tools import READ_ONLY

KINDS = ('record', 'field', 'method', 'error', 'explore')
FACTS_PER_CHAIN = 6  # overrides that get facts; the rest only show where they are
MAX_CHAIN = 20
MAX_PLACES = 8
SKIP_TYPES = ('binary', 'html', 'text', 'one2many', 'many2many', 'properties', 'properties_definition', 'json')
_STR = {'type': 'string'}
_LIST = {'type': 'array', 'items': {'type': 'string'}}


class AdvaMcpTools(models.AbstractModel):
    _inherit = 'adva.mcp.tools'

    # ------------------------------------------------------------ catalog
    @api.model
    def _tool_specs(self):
        specs = super()._tool_specs()
        return specs + [self._diagnose_spec()] if self._diagnose_allowed() else specs

    @api.model
    def _diagnose_allowed(self):
        """The user is in one of the groups set in MCP settings (Diagnose tool: groups)."""
        ids = {int(i) for i in self._setting_list('diagnose_groups') if i.isdigit()}
        return bool(ids & set(self.env.user.groups_id.ids))

    def _diagnose_spec(self):
        return {
            'name': 'odoo_diagnose', 'title': 'odoo_diagnose', 'annotations': READ_ONLY,
            'description': (
                'Explain how Odoo behaves, as facts read from its code: what a field computes or which methods '
                'write it, what a method or a button does (its decorators, who it adds as followers, which fields '
                'it writes, which models it creates or searches, the errors it raises, what it calls, the action '
                'it opens; names only), where an error message comes from, and why the user cannot open a record. '
                'focus.kind: record (model + '
                'context.record_id: its values, or the layer that refuses it: an access right, an access rule by '
                'name, or an MCP check), field (model + field), method (model + method), error (error_message: '
                'searched in the Python of installed modules, server actions and views), '
                'explore (models + fields and/or methods). focus.element: a button label as shown (e.g. '
                '"Confirm") or its technical name, resolved from the form as the user sees it and its Action menu. '
                'context.include: "access" lists the accesses of the model with their groups and filters; '
                '"views" lists the form buttons. Facts of methods with a security-sensitive name read "hidden". '
                'A wrong field or method name returns the closest names. To read the values '
                'themselves: odoo_browse.'),
            'inputSchema': {'type': 'object', 'required': ['focus'], 'properties': {
                'question': {'type': 'string', 'description': "The user's question, kept for the log."},
                'focus': {'type': 'object', 'required': ['kind'], 'properties': {
                    'kind': {'type': 'string', 'enum': list(KINDS), 'description': 'What to diagnose.'},
                    'model': dict(_STR, description='Technical model name, e.g. "res.partner".'),
                    'field': dict(_STR, description='Field name (kind=field).'),
                    'method': dict(_STR, description='Method name (kind=method).'),
                    'models': dict(_LIST, description='kind=explore: models (the first one is traced).'),
                    'fields': dict(_LIST, description='kind=explore: field names.'),
                    'methods': dict(_LIST, description='kind=explore: method names.'),
                    'error_message': dict(_STR, description='kind=error: the text (8 characters or more).'),
                    'element': dict(_STR, description='Button label as shown, or its technical name.'),
                }},
                'context': {'type': 'object', 'properties': {
                    'record_id': {'type': 'integer', 'minimum': 1, 'description': 'The record concerned.'},
                    'error_message': dict(_STR, description='The error the user saw.'),
                    'observed_value': dict(_STR, description='Value seen on screen.'),
                    'expected_behavior': dict(_STR, description='What the user expected.'),
                    'related': {'type': 'array', 'items': {'type': 'object', 'properties': {
                        'model': _STR, 'record_id': {'type': 'integer'}}}},
                    'include': {'type': 'array', 'items': {'type': 'string', 'enum': ['views', 'access']}},
                    'fields': dict(_LIST, description='Fields to show in the record snapshot.'),
                }},
                'depth': {'type': 'integer', 'minimum': 1, 'maximum': 8, 'default': 4,
                          'description': 'How deep to follow the methods a method calls.'},
            }},
        }

    # ------------------------------------------------------------ entry
    def _tool_odoo_diagnose(self, focus, context=None, depth=4, question=None):
        context = context or {}
        focus = dict(focus, model=(focus.get('model') or '').strip() or None,
                     models=[m.strip() for m in focus.get('models') or [] if m.strip()])
        kind, model = focus['kind'], focus['model'] or ''
        models_named = [model] if model else []
        models_named += focus['models']
        required = {'record': ['model'], 'field': ['model', 'field'], 'method': ['model', 'method'],
                    'explore': ['models'], 'error': []}[kind]
        missing = [k for k in required if not focus.get(k)]
        if missing:
            raise UserError(_('focus.kind=%(kind)s needs focus.%(missing)s.') % {'kind': kind,
                                                                                 'missing': ', focus.'.join(missing)})
        for name in models_named:
            refusal = self._mcp_refusal(name)
            if refusal and kind == 'record' and context.get('record_id') and refusal['check'] != 'not_installed':
                return {'model': name, 'not_readable': [dict(refusal, layer='mcp')],
                        'summary': _('This user cannot read %s over MCP: see not_readable.') % name}
            if refusal:
                raise AccessError(_('%(model)s is not available to you over MCP: %(reason)s')
                                  % {'model': name, 'reason': refusal['reason']})
        out = {'status': 'ok', 'focus': focus, 'model': model or (models_named or [None])[0]}
        if question:
            out['question'] = question
        out.update(getattr(self, '_diagnose_' + kind)(focus, context, depth))
        target = out['model']
        if target and (focus.get('element') or 'views' in (context.get('include') or [])):
            out['buttons'] = self._diagnose_buttons(target, focus.get('element'))
        if target and 'access' in (context.get('include') or []) and 'access' not in out:
            out['access'] = self._diagnose_access(target)
        return out

    @api.model
    def _mcp_refusal(self, name):
        """{check, reason} of the MCP layer that keeps *name* from this user's assistant, or None."""
        if name not in self.env:
            return {'check': 'not_installed', 'reason': _('No such model (not installed?).')}
        if self._model_allowed(name):
            return None
        Model = self.env[name]
        if (Model._abstract or Model._transient) and not self._mcp_model_excluded(name) \
                and not self._admin_only(name):
            return None  # mixins and wizards hold no data of their own: their behaviour is worth tracing
        if self._mcp_model_excluded(name):
            return {'check': 'excluded', 'reason': _('Never served over MCP (framework model, or excluded in MCP '
                                                     'settings).')}
        if self._admin_only(name):
            return {'check': 'admin_only', 'reason': _('Only administrators read this model in Odoo: it is '
                                                       'configuration, not served over MCP.')}
        return {'check': 'data_profile', 'reason': _("Outside this user's MCP data profile.")}

    # ------------------------------------------------------------ kinds
    def _diagnose_record(self, focus, context, depth):
        Model, record_id = self.env[focus['model']], context.get('record_id')
        if Model._abstract:
            raise UserError(_('%s is a mixin: it has no records. Trace it with kind=field or method.') % Model._name)
        tool = self._mcp_tool_models().get(Model._name)
        if tool:
            raise UserError(_('%(model)s is served by the %(tool)s tool; use it instead.')
                            % {'model': Model._name, 'tool': tool})
        out = {'access': self._diagnose_access(Model._name)}
        if not record_id:
            out['summary'] = _('Accesses of %s. Ask with context.record_id for a record.') % Model._name
            return out
        blockers = self._diagnose_blockers(Model, record_id)
        if blockers:  # which layer refuses it, and nothing of the record itself
            out.update(not_readable=blockers, summary=_(
                'This user cannot read %(model)s %(id)s: see not_readable for the layer that refuses it.')
                % {'model': Model._name, 'id': record_id})
            return out
        out['case'] = self._diagnose_case(Model, record_id, context.get('fields'))
        out['summary'] = _('Values of %s as this user reads them; trace behaviour with kind=field or method.') \
            % Model._name
        return out

    def _diagnose_field(self, focus, context, depth):
        Model, name = self.env[focus['model']], focus['field']
        readable = self._readable_fields(Model)
        if name not in readable:
            return {'error': _('Field %(field)s of %(model)s does not exist or is not available to you.')
                    % {'field': name, 'model': Model._name},
                    'did_you_mean': self._diagnose_closest(Model, name, readable)}
        field = Model._fields[name]
        compute = field.compute if isinstance(field.compute, str) else None
        inverse = field.inverse if isinstance(field.inverse, str) else None
        info = {k: v for k, v in {
            'name': name, 'type': field.type, 'string': field.string, 'compute': compute,
            'related': '.'.join(field.related) if field.related else None, 'store': bool(field.store), 'readonly': bool(field.readonly),
            'required': bool(field.required), 'comodel': getattr(field, 'comodel_name', None),
            'module': getattr(field, '_module', None), 'help': (field.help or '')[:300] or None,
        }.items() if v is not None}
        out = {'field': info}
        method = compute or inverse
        if method:
            out['method_chain'] = self._diagnose_chain(Model, method)
            out['trace'] = self._diagnose_trace(Model, method, depth)
            out['summary'] = _('%(field)s is %(how)s by %(method)s; read the facts of each override in order.') % {
                'field': name, 'how': _('computed') if compute else _('saved back'), 'method': method}
        elif field.related:
            out['summary'] = _('%(field)s is related: its value comes from %(path)s.') % {
                'field': name, 'path': '.'.join(field.related)}
        else:
            out['writers'] = self._diagnose_writers(Model, name, depth)
            out['summary'] = _('%(field)s is a plain field; writers lists the methods that set it (onchange '
                               'first).') % {'field': name}
        if context.get('record_id'):
            out['case'] = self._diagnose_case(Model, context['record_id'], [name] + (context.get('fields') or []))
        return out

    def _diagnose_method(self, focus, context, depth):
        Model, name = self.env[focus['model']], focus['method']
        chain = self._diagnose_chain(Model, name)
        if not chain:
            return {'error': _('Method %(method)s not found on %(model)s.') % {'method': name, 'model': Model._name},
                    'did_you_mean': self._diagnose_closest(Model, name),
                    'hint': _('Know only the button label? Pass focus.element with it.')}
        trace = self._diagnose_trace(Model, name, depth)
        if trace:
            trace[0].pop('facts', None)  # same as method_chain[0]
        out = {'method_chain': chain, 'trace': trace, 'summary': _(
            '%(method)s has %(n)s override(s); the first runs first and usually calls the next (calls_parent).')
            % {'method': name, 'n': len(chain)}}
        if context.get('record_id'):
            out['case'] = self._diagnose_case(Model, context['record_id'], context.get('fields'))
        return out

    def _diagnose_explore(self, focus, context, depth):
        model = focus['models'][0]
        keep = ('summary', 'field', 'method_chain', 'trace', 'error', 'did_you_mean', 'writers')
        traces = []
        for kind, names in (('field', (focus.get('fields') or [])[:6]), ('method', (focus.get('methods') or [])[:4])):
            for name in names:
                sub = getattr(self, '_diagnose_' + kind)({'model': model, kind: name}, {}, max(1, depth - 1))
                traces.append({kind: name, 'result': {k: v for k, v in sub.items() if k in keep}})
        out = {'traces': traces, 'summary': _('Explored %(model)s (%(n)s traces).') % {'model': model, 'n': len(traces)}}
        if 'access' in (context.get('include') or []):
            out['access'] = {m: self._diagnose_access(m) for m in focus['models'][:3]}
        return out

    def _diagnose_error(self, focus, context, depth):
        text = (focus.get('error_message') or context.get('error_message') or '').strip()[:120]
        if len(text) < 8:
            raise UserError(_('kind=error needs error_message of 8 characters or more.'))
        files = code.loaded_files(self.env.registry._init_modules)
        lines, mode = code.find_lines(text, files)
        places, seen = [], set()
        for path, line in lines:
            where = code.locate(path, line)
            name = where.get('method') or where.get('field') or where.get('attribute') or where.get('function')
            key = (path, where.get('model') or where.get('class'), name)
            if not name or key in seen or (where.get('model') and (self._mcp_refusal(where['model']) or (
                    where.get('field') and where['field'] not in self._readable_fields(self.env[where['model']])))):
                continue  # module constants, or a model this user's assistant may not read
            seen.add(key)
            place = {k: v for k, v in where.items() if k != 'onchange'}
            place['location'] = '%s:%s' % (files[path], line)
            if where.get('model') and where.get('method'):
                place.update(self._diagnose_override(self.env[where['model']], where['method'], path))
            places.append(place)
            if len(places) >= MAX_PLACES:
                break
        out = {'error_message': text, 'matched_by': mode, 'places': places,
               'server_actions': self._diagnose_server_actions(text), 'views': self._diagnose_views(text)}
        if focus.get('model') and context.get('record_id'):
            out['case'] = self._diagnose_case(self.env[focus['model']], context['record_id'], context.get('fields'))
        out['summary'] = _(
            '%(n)s place(s) in Python match the %(how)s (installed modules, custom ones first), each method with '
            'its facts; server_actions and views as they are in the database.') % {
                'n': len(places), 'how': _('exact text') if mode == 'phrase' else _('words of the text')}
        return out

    # ------------------------------------------------------------ code
    def _diagnose_chain(self, Model, name, limit=MAX_CHAIN):
        """Overrides of *name* on the model, first one first, each with where it is and its facts."""
        chain = []
        if name in Model._fields or name.startswith('__'):
            return chain
        for cls in type(Model).mro():
            func = code.function_of(cls.__dict__.get(name))
            if not func:
                continue
            secret = code.hidden(name)
            doc = '' if secret else code.redact((func.__doc__ or '').strip().split('\n')[0])[:240]
            entry = {'module': getattr(cls, '_module', None) or func.__module__, 'location': code.location(func)}
            if doc:
                entry['docstring_line'] = doc
            if len(chain) < FACTS_PER_CHAIN:
                entry['facts'] = _('hidden (security-sensitive method)') if secret else code.method_facts(func)
            chain.append(entry)
            if len(chain) >= limit:
                break
        return chain

    def _diagnose_trace(self, Model, name, depth, visited=None):
        """Depth-limited walk of the private methods of the same model that *name* calls."""
        visited = visited if visited is not None else set()
        if name in visited or depth < 0 or code.hidden(name):
            return []
        visited.add(name)
        func = code.function_of(getattr(type(Model), name, None))
        chain = self._diagnose_chain(Model, name, limit=1)
        if not (func and chain):
            return []
        calls = code.callees(func)
        steps = [dict(chain[0], method=name, callees=calls[:20])]
        for callee in calls[:12] if depth else ():
            parts = callee.split('.')
            child = parts[-1]
            if parts[0] == 'self' and len(parts) == 2 and child.startswith('_') and child not in Model._fields \
                    and callable(getattr(type(Model), child, None)):
                steps += self._diagnose_trace(Model, child, depth - 1, visited)
        return steps

    def _diagnose_override(self, Model, name, path):
        """Module and facts of the override of *name* defined in *path* (where the text was found)."""
        for cls in type(Model).mro():
            func = code.function_of(cls.__dict__.get(name))
            if func and func.__code__.co_filename and os.path.realpath(func.__code__.co_filename) == path:
                return {'module': getattr(cls, '_module', None),
                        'facts': _('hidden (security-sensitive method)') if code.hidden(name)
                        else code.method_facts(func)}
        return {'note': _('not on the model as installed')}

    def _diagnose_writers(self, Model, field_name, depth):
        """Methods of this model that assign the field, onchange first, as facts: no code lines."""
        # only the modules that extend this model: other files cannot hold its methods
        files = code.loaded_files({getattr(c, '_module', None) for c in type(Model).mro()} - {None})
        writers = {}
        for path, line in code.assignments(field_name, files):
            where = code.locate(path, line)
            method = where.get('method')
            if not method or not self._diagnose_override(Model, method, path).get('module'):
                continue  # not a method of this model as installed
            entry = writers.setdefault(method, {'method': method, 'onchange': False, 'locations': []})
            entry['onchange'] |= where.get('onchange', False)
            entry['locations'].append('%s:%s' % (files[path], line))
        ordered = sorted(writers.values(), key=lambda w: (not w['onchange'], w['method']))[:8]
        for writer in ordered:
            writer['method_chain'] = self._diagnose_chain(Model, writer['method'], limit=6)
        return ordered

    def _diagnose_closest(self, Model, name, readable=None):
        """Closest field (readable) or method names of the same model, with the module defining each."""
        if readable is not None:
            return [{'name': n, 'module': getattr(Model._fields[n], '_module', None)}
                    for n in difflib.get_close_matches(name, list(readable), n=8, cutoff=0.5)]
        cls = type(Model)
        names = [n for n in dir(cls) if not n.startswith('__') and n not in Model._fields and not code.hidden(n)
                 and callable(getattr(cls, n, None))]
        return [{'name': n, 'module': getattr(next((c for c in cls.mro() if n in c.__dict__), None), '_module', None)}
                for n in difflib.get_close_matches(name, names, n=8, cutoff=0.5)]

    def _diagnose_case(self, Model, record_id, names=None):
        """The record's values as this user reads them over MCP (owner rule, readable fields only)."""
        tool = self._mcp_tool_models().get(Model._name)
        if tool:
            raise UserError(_('%(model)s is served by the %(tool)s tool; use it instead.')
                            % {'model': Model._name, 'tool': tool})
        record = self._get_record(Model, record_id)
        readable = {n: d for n, d in self._readable_fields(Model).items() if d['type'] != 'binary'}
        names = [n for n in (names or []) if n in readable] or [
            n for n, d in readable.items() if d.get('store') and d['type'] not in SKIP_TYPES][:20]
        values = record.with_context(bin_size=True).read(names)[0]
        for key, value in values.items():
            if isinstance(value, tuple) and len(value) == 2:
                values[key] = {'id': value[0], 'name': value[1]}
            elif isinstance(value, str) and len(value) > 200:
                values[key] = value[:197] + '...'
        return {'id': record.id, 'display_name': record.display_name, 'values': values}
