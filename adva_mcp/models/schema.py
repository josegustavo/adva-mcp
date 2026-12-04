"""Check tool arguments against the tool's own inputSchema, with errors an assistant can fix from.

No dependency (pydantic / jsonschema are not in every Odoo, Odoo.sh or cloud
install): this reads the same JSON Schema the assistant sees, so the
description and the check never drift apart. It covers what our schemas use:
type, required, properties (unknown names refused, with a suggestion), items,
minItems/maxItems, minimum/maximum, enum.
ponytail: no $ref, oneOf/anyOf or patterns; add them when a schema needs them.
"""
import difflib
import json

TYPES = {
    'string': (str,),
    'integer': (int,),
    'number': (int, float),
    'boolean': (bool,),
    'array': (list,),
    'object': (dict,),
}


def _show(value):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 60 else text[:57] + '...'


def _type_ok(value, expected):
    if expected not in TYPES:
        return True
    if isinstance(value, bool) and expected in ('integer', 'number'):
        return False  # JSON true is not 1
    return isinstance(value, TYPES[expected])


def errors(value, schema, path=''):
    """List of plain-English problems of *value* against *schema*; empty when valid."""
    out = []
    name = path or 'arguments'
    expected = schema.get('type')
    if expected and not _type_ok(value, expected):
        article = 'an' if expected[0] in 'aeiou' else 'a'
        return ['%s must be %s %s, got %s' % (name, article, expected, _show(value))]
    if 'enum' in schema and value not in schema['enum']:
        out.append('%s must be one of %s, got %s' % (name, ', '.join(map(_show, schema['enum'])), _show(value)))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 'minimum' in schema and value < schema['minimum']:
            out.append('%s must be at least %s, got %s' % (name, schema['minimum'], value))
        if 'maximum' in schema and value > schema['maximum']:
            out.append('%s must be at most %s, got %s' % (name, schema['maximum'], value))
    if isinstance(value, list):
        if 'minItems' in schema and len(value) < schema['minItems']:
            out.append('%s needs at least %s item(s), got %s' % (name, schema['minItems'], len(value)))
        if 'maxItems' in schema and len(value) > schema['maxItems']:
            out.append('%s takes at most %s item(s), got %s' % (name, schema['maxItems'], len(value)))
        items = schema.get('items')
        if items:
            for i, item in enumerate(value):
                out += errors(item, items, '%s[%s]' % (name, i))
    if isinstance(value, dict) and 'properties' in schema:
        props = schema['properties']
        prefix = path + '.' if path else ''
        for key in schema.get('required', ()):
            if key not in value or value[key] is None:
                out.append('%s%s is required' % (prefix, key))
        for key, item in sorted(value.items()):  # Python 3.5 dicts have no order: messages in a stable one
            if key in props:
                if item is not None:  # null means "not given": the tool's default applies
                    out += errors(item, props[key], prefix + key)
            elif schema.get('additionalProperties', False) is False:
                close = difflib.get_close_matches(key, props, n=1, cutoff=0.6)
                hint = ' (did you mean %s?)' % close[0] if close else ' (known: %s)' % ', '.join(sorted(props))
                out.append('unknown argument %s%s%s' % (prefix, key, hint))
    return out


if __name__ == '__main__':  # self-check: python3 schema.py
    s = {'type': 'object', 'required': ['model'], 'properties': {
        'model': {'type': 'string'}, 'limit': {'type': 'integer', 'maximum': 200},
        'fields': {'type': 'array', 'items': {'type': 'string'}}, 'draft': {'type': 'boolean'}}}
    assert errors({'model': 'res.partner', 'limit': 5, 'fields': ['name']}, s) == []
    assert errors({'limit': True, 'feilds': ['x'], 'draft': 'no'}, s) == [
        'model is required', 'draft must be a boolean, got "no"', 'unknown argument feilds (did you mean fields?)',
        'limit must be an integer, got true']
    assert errors({'model': 'x', 'limit': 500, 'fields': ['a', 3]}, s) == [
        'fields[1] must be a string, got 3', 'limit must be at most 200, got 500']
    assert errors({'model': 'x', 'limit': None}, s) == []
    print('ok')
