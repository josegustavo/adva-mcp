"""What the code of installed modules does, as facts read from its syntax tree, never its text.

Plain Python, no Odoo model: fixed rules over ``ast`` (nothing executed, no LLM).
A method's facts say who it subscribes, what it writes or creates, which errors it
raises and what action it returns, each with the ``if``/``for`` conditions around it.
Text searches only read the Python files Odoo imported for installed modules (tests
excluded) and the JavaScript of active asset bundles; a line that looks like a
credential never answers a search, so a key cannot be guessed one character at a time.

ponytail: files are read again on every search (no cache, a few hundred ms on a large
database); cache by path if it gets slow. One statement level of fact rules; a condition
built in an earlier variable shows as its name.
"""
import ast
import copy
import functools
import inspect
import os
import re
import sys
import textwrap

import odoo

from .tools import SECRET_FIELD

FACT_LIMIT = 25
TEXT_LIMIT = 200
MAX_LINES = 12
# Method names that touch logins and keys: their facts are hidden.
# Names of methods and fields that handle credentials: their facts stay hidden.
HIDDEN_NAME = re.compile(r'passw|token|secret|crypt|login|auth|credential|api_?key|signature|bearer', re.I)
# A line that sets a credential (password = '...', 'Authorization': 'Bearer ...'); prose that only mentions
# a login or authorization ("You are not authorized") is an ordinary error text and answers a search.
CREDENTIAL_LINE = re.compile(
    r'(passw\w*|\w*token\w*|secret\w*|api_?key\w*|credential\w*|private_?key|authorization)[\'"]?\s*[:=]\s*[fbr]?[\'"]'
    r'|\bbearer\s+[\w.\-]{6,}', re.I)
# URLs with user:pass@, base64 and JWT segments too: ':/+=.@' do not break a run.
SECRET_LIKE = re.compile(r'[A-Za-z0-9_\-:/+=.@]{24,}')
RAISES = {'UserError', 'ValidationError', 'AccessError', 'RedirectWarning', 'MissingError'}
# self.<method>() calls too common to say anything about behaviour
QUIET_CALLS = {'ensure_one', 'with_context', 'sudo', 'mapped', 'filtered', 'sorted', 'browse', 'search',
               'search_count', 'exists', 'read', 'ref', 'get', 'filtered_domain', 'has_access', 'check_access',
               'with_user', 'with_company'}
CALL_RULES = {
    'message_subscribe': 'subscribes', 'message_unsubscribe': 'unsubscribes', 'write': 'writes',
    'create': 'creates', 'unlink': 'deletes', 'copy': 'copies', 'message_post': 'posts_message_on',
    'activity_schedule': 'schedules_activity_on', 'send_mail': 'sends_mail_with',
}
ODOO_DIRS = tuple(odoo.__path__)  # odoo is a namespace package


# ------------------------------------------------------------ secrets
def hidden(name):
    """A method or field whose name touches logins, keys or secrets: nothing about it is shown."""
    return bool(HIDDEN_NAME.search(name or '') or SECRET_FIELD.search(name or ''))


def secret_line(text):
    """True when a line of code or text may carry a credential: it never answers a search."""
    return bool(CREDENTIAL_LINE.search(text or '')) or _redact(text or '') != (text or '')


def redact(text):
    return _redact(text)


def _redact(text):
    # Long opaque literals (keys, hashes) never leave; field paths are split by dots.
    return SECRET_LIKE.sub(
        lambda m: m.group(0) if '_' in m.group(0) and not any(c.isdigit() for c in m.group(0))
        else '<redacted>', text)


# ------------------------------------------------------------ where code lives
def function_of(member):
    """The plain function behind a class attribute (method, static/class method), else None."""
    func = getattr(member, '__func__', member)
    return func if callable(func) and hasattr(func, '__code__') else None


def location(func):
    """'sale/models/sale_order.py:120' from the function's module name: no server paths."""
    module = func.__module__ or ''
    path = module.removeprefix('odoo.addons.').replace('.', '/') + '.py'
    return f'{path}:{func.__code__.co_firstlineno}'


def loaded_files(installed):
    """{real path: display path} of the Python files Odoo imported for *installed* modules, tests left out.
    Code on disk of uninstalled modules or stray folders was never imported, so it never answers."""
    out = {}
    for name, module in list(sys.modules.items()):
        parts = name.split('.')
        path = getattr(module, '__file__', None)
        if len(parts) > 2 and parts[:2] == ['odoo', 'addons'] and parts[2] in installed \
                and 'tests' not in parts and path and path.endswith('.py'):
            out[os.path.realpath(path)] = '/'.join(parts[2:]) + ('/__init__.py' if path.endswith('__init__.py') else '.py')
    return out


def _sources(files):
    """(path, text) of *files*, custom modules first (those outside Odoo's own folder)."""
    for path in sorted(files, key=lambda p: (p.startswith(ODOO_DIRS), p)):
        try:
            with open(path, encoding='utf-8', errors='replace') as handle:
                yield path, handle.read()
        except OSError:
            continue


def phrase_pattern(phrase):
    """Regex for *phrase* where spaces also match underscores ("unit price" ~ unit_price). Split on the same
    class it joins with, so no part starts or ends with it: no catastrophic backtracking on '_ _ _ _'."""
    parts = [p for p in re.split(r'[\s_]+', phrase) if p]
    return r'[\s_]+'.join(map(re.escape, parts)) or r'(?!)'


# One branch per quote, each unambiguous (a backslash only ever matches \\.): linear on any line.
_LINE_STRING = re.compile(r"""'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)"|`((?:\\.|[^`\\])*)`""")


def prose(text):
    """*text* with each line reduced to its message text: the string literals holding a space ("Cannot
    confirm this order"). Code, names and opaque values (keys, tokens, passwords) never take part in a
    search, so a search cannot be used to read code or guess a credential. Line numbers are kept."""
    out = []
    for line in (text or '').splitlines():
        if secret_line(line):
            out.append('')
            continue
        found = (next(g for g in m.groups() if g is not None) for m in _LINE_STRING.finditer(line))
        out.append(' | '.join(t for t in found if ' ' in t.strip()))
    return '\n'.join(out)


def _clean_lines(text, needle, per_file=5):
    """Line numbers matching *needle*, without those that look like credentials."""
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        if needle.search(line) and not secret_line(line):
            hits.append(number)
            if len(hits) >= per_file:
                break
    return hits


@functools.lru_cache(maxsize=4096)
def _prose_file(path, mtime):
    """prose() of a file, kept while the file is unchanged.
    ponytail: per worker process, ~1000 files of messages; a changed file gets a new mtime, so a new entry."""
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            return prose(handle.read())
    except OSError:
        return ''


def _prose_sources(files):
    """(path, message text) of *files*, custom modules first."""
    for path in sorted(files, key=lambda p: (p.startswith(ODOO_DIRS), p)):
        try:
            yield path, _prose_file(path, os.stat(path).st_mtime)
        except OSError:
            continue


def find_lines(phrase, files):
    """([(path, line)], mode): the exact phrase (case ignored), else files holding every word (3+ letters)."""
    needle = re.compile(phrase_pattern(phrase), re.I)
    # ponytail: the 5 longest words; enough to land in the right method
    words = sorted({w.lower() for w in re.findall(r'[A-Za-z]{3,}', phrase)}, key=len)[-5:]
    phrase_files, per_word = [], {w: set() for w in words}
    for path, text in _prose_sources(files):
        if needle.search(text):
            phrase_files.append((path, text))
        lower = text.lower()
        for word in words:
            if word in lower:
                per_word[word].add(path)
    mode = 'phrase'
    if not phrase_files and len(words) > 1:
        both = set.intersection(*per_word.values())
        rarest = min(per_word, key=lambda w: len(per_word[w]))
        needle, mode = re.compile(re.escape(rarest), re.I), 'all words'
        phrase_files = list(_prose_sources(both))
    hits = []
    for path, text in phrase_files:
        hits += [(path, n) for n in _clean_lines(text, needle)]
        if len(hits) >= MAX_LINES:
            break
    return hits[:MAX_LINES], mode


def assignments(field_name, files, limit=25):
    """(path, line) where code assigns *field_name*: record.field = ..., 'field': ... in values, write(...)."""
    name = re.escape(field_name)
    needle = re.compile(rf"(?:\.{name}\s*=(?!=))|(?:['\"]{name}['\"]\s*:)|(?:write\([^)]*['\"]{name}['\"])")
    hits = []
    for path, text in _sources(files):
        if needle.search(text):
            hits += [(path, n) for n in _clean_lines(text, needle)]
            if len(hits) >= limit:
                break
    return hits[:limit]


@functools.lru_cache(maxsize=16)
def _parse(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            return ast.parse(handle.read())
    except (OSError, SyntaxError, ValueError):
        return None


def locate(path, line):
    """Where *line* of *path* sits: {'model', 'method', 'onchange'} or {'model', 'field'} in a model;
    {'class', 'method'} in another class (a web controller); {'function'} for a plain function; {} else."""
    tree = _parse(path)
    for top in tree.body if tree else ():
        if not (top.lineno <= line <= top.end_lineno):
            continue
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return {'function': top.name}
        if isinstance(top, ast.ClassDef):
            model = _model_name(top)
            for node in top.body:
                if node.lineno <= line <= node.end_lineno:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if not model:
                            return {'class': top.name, 'method': node.name}
                        onchange = any('onchange' in ast.unparse(d) for d in node.decorator_list)
                        return {'model': model, 'method': node.name, 'onchange': onchange}
                    if model and _is_field(node):
                        return {'model': model, 'field': node.targets[0].id}
                    if model and isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                        return {'model': model, 'attribute': node.targets[0].id}  # e.g. a SQL constraint
            return {'model': model} if model else {'class': top.name}
    return {}


def _is_field(node):
    """``x = fields.Char(...)``; not ``_name``, ``_inherit`` or other class constants."""
    return (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute)
            and isinstance(node.value.func.value, ast.Name) and node.value.func.value.id == 'fields')


def _model_name(cls):
    found = {}
    for node in cls.body:
        if (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in ('_name', '_inherit')):
            value = node.value
            if isinstance(value, (ast.List, ast.Tuple)) and value.elts:
                value = value.elts[0]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                found[node.targets[0].id] = value.value
    return found.get('_name') or found.get('_inherit')


def js_hits(phrase, files, per_file=2, limit=8):
    """[{'location'}] in JavaScript the browser loads: where the text is, like every other search here."""
    needle = re.compile(phrase_pattern(phrase), re.I)
    out = []
    for url, path in files:
        try:
            lines = _prose_file(path, os.stat(path).st_mtime).splitlines()
        except OSError:
            continue
        found = [i for i, line in enumerate(lines) if needle.search(line) and not secret_line(line)][:per_file]
        out += [{'location': f'{url}:{i + 1}'} for i in found]
        if len(out) >= limit:
            break
    return out[:limit]


# ------------------------------------------------------------ facts
def _tree(func):
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    except (OSError, TypeError, SyntaxError):
        return None
    node = tree.body[0] if tree.body else None
    return node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def callees(func, limit=40):
    """Names of what the function calls (``self._compute_x``, ``UserError``...), in order."""
    node = _tree(func)
    seen = []
    for sub in ast.walk(node) if node else ():
        if isinstance(sub, ast.Call):
            name = _call_name(sub.func)
            if name and name not in seen and not hidden(name.split('.')[-1]):
                seen.append(name)
    return seen[:limit]


def _call_name(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return '.'.join([node.id] + parts[::-1])
    return None


def method_facts(func):
    node = _tree(func)
    if not node:
        return []
    facts = []
    _walk(node.body, [], facts, _local_dict_keys(node))
    return facts[:FACT_LIMIT]


def _local_dict_keys(func_node):
    """``vals = {...}`` and ``vals['k'] = ...`` in the method: name -> keys, for write/create facts."""
    keys = {}
    for node in ast.walk(func_node):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and isinstance(node.value, ast.Dict):
                keys.setdefault(target.id, []).extend(_dict_keys(node.value))
            elif (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                  and isinstance(target.slice, ast.Constant)):
                keys.setdefault(target.value.id, []).append(target.slice.value)
    return keys


def _walk(stmts, conds, facts, local_keys):
    for node in stmts:
        if len(facts) >= FACT_LIMIT:
            return
        if isinstance(node, ast.If):
            test = _src(node.test)
            _walk(node.body, conds + [test], facts, local_keys)
            _walk(node.orelse, conds + [f'not ({test})'], facts, local_keys)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            _walk(node.body, conds + [f'for {_src(node.target)} in {_src(node.iter)}'], facts, local_keys)
            _walk(node.orelse, conds, facts, local_keys)
        elif isinstance(node, ast.While):
            _walk(node.body, conds + [f'while {_src(node.test)}'], facts, local_keys)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            _walk(node.body, conds, facts, local_keys)
        elif isinstance(node, ast.Try):
            _walk(node.body, conds, facts, local_keys)
            for handler in node.handlers:
                on = 'on error %s' % (_src(handler.type) if handler.type else 'any')
                _walk(handler.body, conds + [on], facts, local_keys)
            _walk(node.orelse + node.finalbody, conds, facts, local_keys)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue  # nested helpers: traced when called by name
        else:
            for fact in _statement_facts(node, local_keys):
                if conds:
                    fact['when'] = conds[-4:]
                facts.append(fact)


def _statement_facts(node, local_keys):
    if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
        name = _name(node.exc.func)
        if name in RAISES:
            yield {'raises': name, 'message': _message(node.exc.args[0]) if node.exc.args else ''}
        return
    if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
        action = {k.value: _src(v) for k, v in zip(node.value.keys, node.value.values)
                  if isinstance(k, ast.Constant) and k.value in ('type', 'res_model', 'view_mode', 'res_id')}
        if action:
            yield {'returns_action': action}
        return
    if isinstance(node, (ast.Assign, ast.AugAssign)):
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if isinstance(target, ast.Attribute):
                yield {'sets': _src(target), 'to': _src(node.value)}
    for sub in ast.walk(node):
        if not (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)):
            continue
        on = sub.func.value
        if isinstance(on, ast.Call) and _name(on.func) == 'super':
            yield {'calls_parent': sub.func.attr}
            continue
        verb = CALL_RULES.get(sub.func.attr)
        if not verb:
            receiver = _src(on)  # a model method: on self or self.env[...], not on a field value
            if (receiver == 'self' or receiver.startswith('self.env[')) and sub.func.attr not in QUIET_CALLS:
                yield {'calls': _src(sub)}
            continue
        fact = {verb: _src(on)}
        if verb in ('subscribes', 'unsubscribes'):
            fact = {verb: _arg(sub, 'partner_ids', 0), 'on': _src(on)}
        elif verb in ('writes', 'creates'):
            vals = _arg_node(sub, 'vals', 0)
            fact['fields'] = sorted(set(local_keys[vals.id])) if (
                isinstance(vals, ast.Name) and vals.id in local_keys) else _dict_keys(vals)
        if verb == 'posts_message_on' and _arg(sub, 'partner_ids', None):
            fact['notifies'] = _arg(sub, 'partner_ids', None)
        yield fact


def _arg_node(call, keyword, position):
    for kw in call.keywords:
        if kw.arg == keyword:
            return kw.value
    if position is not None and len(call.args) > position:
        return call.args[position]
    return None


def _arg(call, keyword, position):
    node = _arg_node(call, keyword, position)
    return _src(node) if node is not None else ''


def _dict_keys(node):
    if isinstance(node, ast.Dict):
        return [k.value for k in node.keys if isinstance(k, ast.Constant)]
    return [_src(node)] if node is not None else []


def _message(node):
    """Error text without the ``_()`` / ``env._()`` / ``% args`` wrapping."""
    if isinstance(node, ast.BinOp):
        node = node.left
    if isinstance(node, ast.Call) and _name(node.func) == '_' and node.args:
        node = node.args[0]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _redact(node.value)[:TEXT_LIMIT]
    return _src(node)


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ''


# Names a fact may keep as text: field, model and state names ('state', 'sale.order', 'draft').
SAFE_LITERAL = re.compile(r'^[a-z][a-z_.]{0,40}$')
SECRET_ARG = re.compile(r'key|pwd|pass|auth|token|secret|cred|sign', re.I)


class _Mask(ast.NodeTransformer):
    """Literal values become '…' (keys, passwords, URLs, numbers in strings); names stay."""

    def visit_Constant(self, node):
        if isinstance(node.value, (str, bytes)) and not (isinstance(node.value, str)
                                                         and SAFE_LITERAL.match(node.value)):
            return ast.copy_location(ast.Constant('…'), node)
        return node

    def visit_keyword(self, node):
        if node.arg and SECRET_ARG.search(node.arg):
            node.value = ast.Constant('…')
            return node
        return self.generic_visit(node)

    def visit_Dict(self, node):
        node.values = [ast.Constant('…') if isinstance(k, ast.Constant) and isinstance(k.value, str)
                       and SECRET_ARG.search(k.value) else self.visit(v) for k, v in zip(node.keys, node.values)]
        return node  # keys are field names: kept


def _src(node):
    if node is None:
        return ''
    text = ast.unparse(_Mask().visit(copy.deepcopy(node)))
    return _redact(text)[:TEXT_LIMIT]
