"""Odoo 16 has no ``check_access`` / ``has_access`` (added in 18): the same two methods on every model, from
``check_access_rights`` + ``check_access_rule``, so the rest of the module reads like the other branches.
ponytail: public on every model; no Odoo 16 module defines methods with these names (checked in 16.0, Community and Enterprise)."""
from odoo import models
from odoo.exceptions import AccessError


class Base(models.AbstractModel):
    _inherit = 'base'

    def check_access(self, operation):
        self.check_access_rights(operation)
        self.check_access_rule(operation)

    def has_access(self, operation):
        try:
            self.check_access(operation)
        except AccessError:
            return False
        return True
