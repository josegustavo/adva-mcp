{
    'name': 'MCP Server with Approvals',
    'version': '20.0.1.0.0',
    'summary': 'Connect Claude, ChatGPT, Grok and other AI assistants to Odoo '
               'over MCP, with OAuth login and per-user limits on which data they reach.',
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
        'security/ir.access.csv',
        'data/data.xml',
        'views/views.xml',
        'views/templates.xml',
    ],
    'demo': ['demo/demo.xml'],
    'images': ['static/description/banner.png', 'static/description/draft_change_screenshot.png'],
    'installable': True,
    'application': True,
}
