"""What the code of installed modules does, as facts read from its syntax tree, never its text.

Plain Python, no Odoo model: fixed rules over ``ast`` (nothing executed, no LLM).
In Odoo 12 a method's facts are names only: the decorators it carries (onchange,
depends, constrains), the methods it calls, the fields it writes or assigns, the models
it creates or searches, the action it returns, and the errors it raises with their
message when the message is literal text. No conditions and no values. Text searches
only read the Python files Odoo imported for installed modules (tests excluded); a line
that looks like a credential never answers a search, so a key cannot be guessed one
character at a time.

ponytail: one statement level of fact rules; Python 3.5's ast has no end_lineno, so a
definition ends where the next one starts.
"""
import ast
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
# Names of methods and fields that handle credentials: their facts stay hidden.
HIDDEN_NAME = re.compile(r'passw|token|secret|crypt|login|auth|credential|api_?key|signature|bearer', re.I)
# A line that sets a credential (password = '...', 'Authorization': 'Bearer ...'); prose that only mentions
# a login or authorization ("You are not authorized") is an ordinary error text and answers a search.
CREDENTIAL_LINE = re.compile(
    r'(passw\w*|\w*token\w*|secret\w*|api_?key\w*|credential\w*|private_?key|authorization)[\'"]?\s*[:=]\s*[fbr]?[\'"]'
    r'|\bbearer\s+[\w.\-]{6,}', re.I)
# URLs with user:pass@, base64 and JWT segments too: ':/+=.@' do not break a run.
SECRET_LIKE = re.compile(r'[A-Za-z0-9_\-:/+=.@]{24,}')
RAISES = {'UserError', 'ValidationError', 'AccessError', 'RedirectWarning', 'MissingError', 'Warning', 'except_orm'}
# self.<method>() calls too common to say anything about behaviour
QUIET_CALLS = {'ensure_one', 'with_context', 'sudo', 'mapped', 'filtered', 'sorted', 'browse', 'search',
               'search_count', 'exists', 'read', 'ref', 'get', 'filtered_domain', 'has_access', 'check_access',
               'with_user', 'with_company', 'with_env'}
CALL_RULES = {
    'message_subscribe': 'subscribes', 'message_unsubscribe': 'unsubscribes', 'write': 'writes',
    'create': 'creates', 'unlink': 'deletes', 'copy': 'copies', 'message_post': 'posts_message_on',
    'activity_schedule': 'schedules_activity_on', 'send_mail': 'sends_mail_with',
    'search': 'searches', 'search_count': 'searches', 'search_read': 'searches',
}
DECORATORS = ('onchange', 'depends', 'constrains')
# Names a fact may keep as text: field, model and state names ('state', 'sale.order', 'ir.actions.act_window').
SAFE_LITERAL = re.compile(r'^[a-z][a-z_.]{0,40}$')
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
    if module.startswith('odoo.addons.'):
        module = module[len('odoo.addons.'):]
    return '%s.py:%s' % (module.replace('.', '/'), func.__code__.co_firstlineno)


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
    needle = re.compile(r"(?:\.{0}\s*=(?!=))|(?:['\"]{0}['\"]\s*:)|(?:write\([^)]*['\"]{0}['\"])".format(name))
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


def _spans(nodes, end):
    """(node, first line, last line) of sibling definitions: each ends where the next one starts."""
    starts = [n.lineno for n in nodes] + [end + 1]
    return [(n, starts[i], starts[i + 1] - 1) for i, n in enumerate(nodes)]


def locate(path, line):
    """Where *line* of *path* sits: {'model', 'method', 'onchange'} or {'model', 'field'} in a model;
    {'class', 'method'} in another class (a web controller); {'function'} for a plain function; {} else."""
    tree = _parse(path)
    for top, first, last in _spans(tree.body if tree else [], sys.maxsize):
        if not (first <= line <= last):
            continue
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return {'function': top.name}
        if isinstance(top, ast.ClassDef):
            model = _model_name(top)
            for node, start, stop in _spans(top.body, last):
                if start <= line <= stop:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if not model:
                            return {'class': top.name, 'method': node.name}
                        onchange = any('onchange' in (_call_name(getattr(d, 'func', d)) or '')
                                       for d in node.decorator_list)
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
            if isinstance(_text(value), str):
                found[node.targets[0].id] = _text(value)
    return found.get('_name') or found.get('_inherit')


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
    for decorator in node.decorator_list:
        name = _call_name(getattr(decorator, 'func', decorator)) or ''
        if name.split('.')[-1] in DECORATORS:
            facts.append({name.split('.')[-1]: [t for t in map(_text, getattr(decorator, 'args', [])) if t]})
    local_keys = _local_dict_keys(node)
    for sub in _nodes(node):
        if len(facts) >= FACT_LIMIT:
            break
        facts.extend(_statement_facts(sub, local_keys))
    out = []
    for fact in facts:  # the same fact twice (two branches raising the same error) is said once
        if fact not in out:
            out.append(fact)
    return out[:FACT_LIMIT]


def _nodes(node):
    """The syntax nodes of a method in source order, without nested helpers (traced when called by name)."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield child
        yield from _nodes(child)


def _text(node):
    """The value of a literal string node (Python 3.5: ast.Str), else None."""
    return node.s if isinstance(node, ast.Str) else None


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
                  and isinstance(target.slice, ast.Index) and _text(target.slice.value)):
                keys.setdefault(target.value.id, []).append(_text(target.slice.value))
    return keys


def _statement_facts(node, local_keys):
    """Facts of one syntax node, names only: never an expression, a condition or a value."""
    if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
        name = _name(node.exc.func)
        if name in RAISES:
            fact = {'raises': name}
            message = _message(node.exc.args[0]) if node.exc.args else None
            if message:
                fact['message'] = message
            yield fact
        return
    if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
        action = {_text(k): _text(v) for k, v in zip(node.value.keys, node.value.values)
                  if _text(k) in ('type', 'res_model') and SAFE_LITERAL.match(_text(v) or '')}
        if action:
            yield {'returns_action': action}
        return
    if isinstance(node, (ast.Assign, ast.AugAssign)):
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if isinstance(target, ast.Attribute):
                yield {'sets': target.attr}
        return
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return
    on = node.func.value
    if isinstance(on, ast.Call) and _name(on.func) == 'super':
        yield {'calls_parent': node.func.attr}
        return
    receiver = _receiver(on)
    verb = CALL_RULES.get(node.func.attr)
    if verb == 'searches' and not _is_model(on):
        verb = None  # self.search(): too common to say anything
    if not verb:
        if receiver and (receiver == 'self' or _is_model(on)) and node.func.attr not in QUIET_CALLS:
            yield {'calls': node.func.attr if receiver == 'self' else '%s.%s' % (receiver, node.func.attr)}
        return
    fact = {verb: receiver or '…'}
    if verb in ('writes', 'creates'):
        vals = _arg_node(node, 'vals', 0)
        fact['fields'] = sorted(set(local_keys[vals.id])) if (
            isinstance(vals, ast.Name) and vals.id in local_keys) else _dict_keys(vals)
    yield fact


def _is_model(node):
    """``self.env['res.partner']``: a model reached by its literal name."""
    return isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Index) and bool(_text(node.slice.value))


def _receiver(node):
    """What a call is made on, as a name: 'self', 'self.partner_id', or a model 'res.partner'; '' for any other
    expression (its text is never shown)."""
    if _is_model(node):
        model = _text(node.slice.value)
        return model if SAFE_LITERAL.match(model) else ''
    return _call_name(node) or ''


def _arg_node(call, keyword, position):
    for kw in call.keywords:
        if kw.arg == keyword:
            return kw.value
    if position is not None and len(call.args) > position:
        return call.args[position]
    return None


def _dict_keys(node):
    if isinstance(node, ast.Dict):
        return [_text(k) for k in node.keys if _text(k) and SAFE_LITERAL.match(_text(k))]
    return []


def _message(node):
    """The error text when it is literal, without the ``_()`` / ``% args`` wrapping; else None."""
    if isinstance(node, ast.BinOp):
        node = node.left
    if isinstance(node, ast.Call) and _name(node.func) == '_' and node.args:
        node = node.args[0]
    text = _text(node)
    return _redact(text)[:TEXT_LIMIT] if text else None


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ''
