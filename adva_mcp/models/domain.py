"""Odoo 12 has no ``odoo.fields.Domain`` (added in 19): this keeps the call sites of the other branches
unchanged on top of ``odoo.osv.expression``. Only what the module uses: Domain(field, op, value),
Domain(list), Domain.AND / Domain.OR, Domain.TRUE / Domain.FALSE, and & / |."""
from odoo.osv import expression


class Domain(list):
    def __init__(self, *args):
        if len(args) == 3:
            super().__init__([tuple(args)])
        elif len(args) == 1:
            super().__init__(list(args[0]))
        else:
            super().__init__()

    def __and__(self, other):
        return Domain.AND([self, other])

    def __or__(self, other):
        return Domain.OR([self, other])

    @staticmethod
    def AND(domains):
        return Domain(expression.AND([list(d) for d in domains]))

    @staticmethod
    def OR(domains):
        return Domain(expression.OR([list(d) for d in domains]))


Domain.TRUE = Domain(expression.TRUE_DOMAIN)
Domain.FALSE = Domain(expression.FALSE_DOMAIN)

if __name__ == '__main__':  # python3 -m odoo.addons.adva_mcp.models.domain, inside an Odoo 12 image
    assert Domain('a', '=', 1) == [('a', '=', 1)]
    assert (Domain('a', '=', 1) & Domain('b', '=', 2)) == ['&', ('a', '=', 1), ('b', '=', 2)]
    assert (Domain('a', '=', 1) | Domain('b', '=', 2)) == ['|', ('a', '=', 1), ('b', '=', 2)]
    assert Domain.AND([Domain.TRUE, Domain('a', '=', 1)]) == [('a', '=', 1)]
    print('domain ok')
