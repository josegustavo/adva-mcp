{
    'name': 'AdvaMCP',
    'version': '16.0.1.1.0',
    'summary': 'Free MCP server: Claude, ChatGPT and Grok work in Odoo as the user, with approval of '
               'every change, data limits per user, company skills and an audit log.',
    'description': """
Let Claude, ChatGPT or Grok work in your Odoo. The assistant signs in as the
user and sees only what that user can see. It prepares changes, files and chatter
messages as drafts the user approves in Odoo. Administrators choose what each
person's assistant can open, write the company's procedures for it to follow,
and see every request in a log.
""",
    'category': 'Productivity',
    'license': 'LGPL-3',
    'author': 'Jose Quilca',
    'support': 'josegustavo@outlook.com',
    'depends': ['web'],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'data/data.xml',
        'views/views.xml',
        'views/templates.xml',
    ],
    'demo': ['demo/demo.xml'],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': True,
}
