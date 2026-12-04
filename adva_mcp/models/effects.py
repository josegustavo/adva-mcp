"""What a write over MCP set off: records created, changed or deleted, emails queued, external calls.

``capture()`` is active only around an MCP create/write (a ContextVar, so
other requests and threads are untouched). It records what goes through the
ORM (any model of any app: ``base`` is inherited) and HTTP calls made with
``requests``. It does not see raw SQL or other HTTP libraries; the result
says so in ``coverage``, so nobody reads it as a complete list.
"""
import contextlib
import contextvars
from urllib.parse import urlsplit

import requests

from odoo import api, models

_current = contextvars.ContextVar('adva_mcp_effects', default=None)
MAX_IDS = 50  # per model and operation; 'count' keeps the true number
COVERAGE = 'Changes made through the Odoo ORM and HTTP calls made with requests; raw SQL and other libraries are not seen.'


class Effects:
    def __init__(self):
        self.records = {}  # (operation, model) -> {'ids': [...], 'count': n, 'fields': set}
        self.emails = []
        self.http = []

    def add(self, operation, model, ids, fields=()):
        if model.startswith('adva.mcp.'):
            return
        entry = self.records.setdefault((operation, model), {'ids': [], 'count': 0, 'fields': set()})
        new = [i for i in ids if i not in entry['ids']]
        entry['count'] += len(new)
        entry['ids'] += new[:MAX_IDS - len(entry['ids'])]
        entry['fields'].update(fields)

    def as_dict(self):
        out = {'coverage': COVERAGE}
        for (operation, model), entry in sorted(self.records.items()):
            item = {'model': model, 'ids': entry['ids'], 'count': entry['count']}
            if entry['fields']:
                item['fields'] = sorted(entry['fields'])
            out.setdefault(operation, []).append(item)
        if self.emails:
            out['emails'] = self.emails
        if self.http:
            out['http'] = self.http
        return out


@contextlib.contextmanager
def capture():
    effects = Effects()
    token = _current.set(effects)
    try:
        yield effects
    finally:
        _current.reset(token)


_request = requests.Session.request


def _recorded_request(self, method, url, *args, **kwargs):
    effects = _current.get()
    if effects is not None:
        parts = urlsplit(str(url))
        effects.http.append({'method': str(method).upper(), 'host': parts.hostname, 'path': parts.path[:200]})
    return _request(self, method, url, *args, **kwargs)


# ponytail: patched once at import for the whole process; it only records while capture() is active.
requests.Session.request = _recorded_request


class Base(models.AbstractModel):
    _inherit = 'base'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        effects = _current.get()
        if effects is not None:
            effects.add('created', self._name, records.ids)
            if self._name == 'mail.mail':
                for mail in records.sudo():
                    effects.emails.append({
                        'to': mail.email_to or ', '.join(mail.recipient_ids.mapped('email')),
                        'subject': mail.subject, 'state': mail.state})
        return records

    def write(self, vals):
        effects = _current.get()
        if effects is not None and self:
            effects.add('updated', self._name, self.ids, vals.keys())
        return super().write(vals)

    def unlink(self):
        effects = _current.get()
        if effects is not None and self:
            effects.add('deleted', self._name, self.ids)
        return super().unlink()
