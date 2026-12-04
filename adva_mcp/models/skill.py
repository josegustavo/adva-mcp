"""Skills: the company's procedures, kept in Odoo, for every user's AI assistant.

Served two ways: the ``skill`` tool (catalog in its description, load by slug,
search by query, nested documents as ``skill/doc``) and MCP prompts (the user
picks one in their assistant, e.g. by typing ``/``). Who sees a skill is an
Odoo record rule (security/security.xml): everyone, some groups, or only its
owner. A skill is text the assistant follows; it never grants anything: every
tool still applies the user's profile, form and drafts.
"""
import re

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError
from .domain import Domain

SLUG_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
LINE_CHARS = 160
CATALOG_BUDGET = 6000  # ponytail: ~40-60 skills per user; past that, names only and query finds them
SEARCH_LIMIT = 10


def _short(text, n=LINE_CHARS):
    text = ' '.join((text or '').split())
    return text if len(text) <= n else text[:n - 1].rsplit(' ', 1)[0] + '…'


def _slugify(name):
    return re.sub(r'[^a-z0-9]+', '-', (name or '').lower()).strip('-')[:60]


class AdvaMcpSkill(models.Model):
    _name = 'adva.mcp.skill'
    _description = 'MCP Skill'
    _order = 'name'

    name = fields.Char(required=True)
    slug = fields.Char('Short Name', index=True, copy=False,
                       help='Made from the name; the assistant and the command list use it.')
    description = fields.Text('When to Use', required=True,
                              help='One or two sentences. The assistant picks the skill from this.')
    instruction = fields.Text('Steps', required=True, help='What the assistant does, step by step.')
    scope = fields.Selection([('all', 'Everyone'), ('groups', 'Some groups'), ('personal', 'Only its owner')],
                             string='Who Sees It', default='all', required=True,
                             help='Who sees it: every MCP user, the users of the groups below, or only its owner.')
    group_ids = fields.Many2many('res.groups', string='Groups', help='With "Some groups": who sees the skill.')
    user_id = fields.Many2one('res.users', string='Owner', default=lambda self: self.env.user, required=True,
                              ondelete='cascade', index=True)
    model_ids = fields.Many2many(
        'ir.model', 'adva_mcp_skill_model_rel', 'skill_id', 'model_id', string='Models It Uses',
        domain=[('transient', '=', False)],
        help='Users who cannot reach these get no such skill. Empty: any user.')
    needs_write = fields.Boolean('Changes Data', help='Hidden from users whose assistant may only read.')
    document_ids = fields.One2many('adva.mcp.skill.document', 'skill_id', string='Documents', copy=True)
    active = fields.Boolean(default=True)
    last_used = fields.Datetime(readonly=True)

    _sql_constraints = [('slug_uniq', 'unique(slug)', 'Another skill already uses this short name.')]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('slug'):
                vals['slug'] = self._free_slug(_slugify(vals.get('name')) or 'skill')
        return super().create(vals_list)

    @api.model
    def _mcp_audience(self):
        """Skills meant for this user: everyone's, their groups', their own."""
        user = self.env.user
        return Domain.OR([[('scope', '=', 'all')],
                          [('scope', '=', 'groups'), ('group_ids', 'in', user.groups_id.ids)],
                          [('scope', '=', 'personal'), ('user_id', '=', user.id)]])

    @api.model
    def _search(self, args, *rest, **kwargs):
        # Over MCP (context flag set by the endpoint) everyone, administrators and editors included, gets only
        # the skills meant for them; in Odoo, editors and administrators still see what they manage.
        # Odoo 12's sudo() changes the user: a sudo search (our own code) already chose its domain.
        if self.env.context.get('adva_mcp') and self.env.uid != SUPERUSER_ID:
            args = Domain.AND([args, self._mcp_audience()])
        return super()._search(args, *rest, **kwargs)

    def _free_slug(self, base):
        taken = set(self.sudo().with_context(active_test=False, adva_mcp=False).search([('slug', '=like', base + '%')]).mapped('slug'))
        slug, n = base, 2
        while slug in taken:
            slug, n = '%s-%s' % (base, n), n + 1
        return slug

    @api.constrains('slug')
    def _check_slug(self):
        for skill in self:
            if not SLUG_RE.match(skill.slug or ''):
                raise UserError(_('The short name "%s" may only have lowercase letters, digits and dashes.')
                                % skill.slug)

    def _summary(self):
        return {'slug': self.slug, 'name': self.name, 'description': self.description}

    def _load(self, doc=None):
        """What the assistant gets: the instruction (or a document of it) and the documents it may load."""
        self.ensure_one()
        self.sudo().last_used = fields.Datetime.now()
        # sudo: the skill itself was found with the user's access; its documents come with it
        documents = self.sudo().document_ids  # active only, ordered by path
        if doc:
            path = normalize_path(doc)
            document = documents.filtered(lambda d: d.path == path)
            if not document:
                raise UserError(_('No document "%(doc)s" in skill %(slug)s. Documents: %(docs)s') % {
                    'doc': doc, 'slug': self.slug, 'docs': ', '.join(documents.mapped('path')) or '-'})
            return {'slug': '%s/%s' % (self.slug, path), 'name': document.name, 'instruction': document.body}
        out = {'slug': self.slug, 'name': self.name, 'instruction': self.instruction}
        if documents:
            out['documents'] = [{'slug': '%s/%s' % (self.slug, d.path), 'name': d.name} for d in documents]
        return out


class AdvaMcpSkillDocument(models.Model):
    """A part of a big skill, loaded on demand as <skill>/<path>; paths nest with '/'."""
    _name = 'adva.mcp.skill.document'
    _description = 'MCP Skill Document'
    _order = 'path, sequence, id'

    skill_id = fields.Many2one('adva.mcp.skill', required=True, ondelete='cascade', index=True)
    name = fields.Char(required=True, help='Label people see. The assistant loads the document by its path.')
    path = fields.Char(index=True, help="Where it sits under the skill, e.g. 'price-rules' or 'refs/milestones'; "
                                        "nest with '/'. Empty: made from the name.")
    sequence = fields.Integer(default=10)
    body = fields.Text(required=True, help='What the assistant reads when it loads this document.')
    active = fields.Boolean(default=True)

    _sql_constraints = [('path_uniq', 'unique(skill_id, path)', 'Each document of a skill needs its own path.')]

    @api.model
    def _search(self, args, *rest, **kwargs):
        if self.env.context.get('adva_mcp') and self.env.uid != SUPERUSER_ID:
            # Odoo 12 has no 'any': the skills meant for the user, by id
            Skill = self.env['adva.mcp.skill']
            skills = Skill.sudo().with_context(active_test=False)._search(Skill._mcp_audience())
            args = Domain.AND([args, [('skill_id', 'in', skills)]])
        return super()._search(args, *rest, **kwargs)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals['path'] = normalize_path(vals.get('path') or vals.get('name'))
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('path'):
            vals = dict(vals, path=normalize_path(vals['path']))
        return super().write(vals)


def normalize_path(text):
    """'Refs/Milestone Map' -> 'refs/milestone-map'."""
    segments = [_slugify(seg) for seg in (text or '').split('/')]
    path = '/'.join(seg for seg in segments if seg)
    if not path:
        raise UserError(_('A document needs a path (lowercase letters, digits and dashes, nested with /).'))
    return path


class AdvaMcpTools(models.AbstractModel):
    _inherit = 'adva.mcp.tools'

    @api.model
    def _skills(self):
        """Skills this user's assistant may follow over MCP.

        The audience rule is applied here on purpose, not left to the user's Odoo rights: an editor or an
        administrator sees every skill in Odoo to manage it, but over MCP gets only the skills meant for
        them, like anyone else. Then the skill must be doable: its models reachable in the user's profile and,
        if it changes data, changes not read only.
        """
        Skill = self.env['adva.mcp.skill']
        skills = Skill.sudo().search(Skill._mcp_audience())
        can_write = self.env.user._adva_mcp_write_mode() != 'read'
        doable = skills.filtered(lambda s: (can_write or not s.needs_write)
                                 and all(self._model_allowed(m) for m in s.model_ids.mapped('model')))
        return doable.with_env(self.env)  # back to the user's rights for anything read from here on

    @api.model
    def _tool_specs(self):
        description = (
            "The company's skills: its procedures, kept in Odoo. Before starting a task, check the list below; when "
            "one matches, load it with slug and follow it. Nothing fits? Search with query (words of the task). No "
            "arguments: the full list. A loaded skill may list documents (e.g. 'my-skill/price-rules'); load them "
            "with slug.")
        if self.env.user.has_group('adva_mcp.group_adva_mcp_skill_editor'):
            description += (" You may also write skills: odoo_create / odoo_write on adva.mcp.skill (name, "
                            "description, instruction, scope) and on adva.mcp.skill.document (skill_id, name, path, "
                            "body) for its documents.")
        catalog = self._skill_catalog()
        if catalog:
            description += '\n\nSkills:\n' + catalog
        spec = {'name': 'skill', 'title': 'skill', 'description': description,
                'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True,
                                'openWorldHint': False},
                'inputSchema': {'type': 'object', 'properties': {
                    'slug': {'type': 'string', 'description': "A skill ('my-skill'), or one of the documents it "
                                                              "lists ('my-skill/price-rules', 'my-skill/refs/milestones')."},
                    'query': {'type': 'string', 'description': "Search the skills by words of the task."}}}}
        return super()._tool_specs() + [spec]

    @api.model
    def _skill_catalog(self):
        lines, rest, used = [], [], 0
        for skill in self._skills():
            line = '- %s: %s' % (skill.slug, _short(skill.description))
            if not rest and used + len(line) + 1 <= CATALOG_BUDGET:
                lines.append(line)
                used += len(line) + 1
            else:
                rest.append(skill.slug)
        if rest:
            lines.append('More (search with query): ' + ', '.join(rest)[:1000])
        return '\n'.join(lines)

    def _tool_skill(self, slug=None, query=None):
        skills = self._skills()
        if slug:
            root, _sep, doc = slug.strip().strip('/').partition('/')
            skill = skills.filtered(lambda s: s.slug == root)
            if not skill:
                raise UserError(_('No skill "%s" for this user. Search with query, or call skill with no arguments '
                                  'for the list.') % root)
            return skill._load(doc or None)
        if query:
            words = [w for w in re.findall(r'\w+', query.lower()) if len(w) > 2] or [query.lower().strip()]
            scored = sorted(
                ((-sum(w in ('%s %s %s' % (s.slug, s.name, s.description)).lower() for w in words), s.slug, s)
                 for s in skills),
                key=lambda r: r[:2])
            matches = [s._summary() for score, _slug, s in scored if score][:SEARCH_LIMIT]
            return {'query': query, 'matches': matches,
                    'note': 'Load the one that fits with slug.' if matches else 'No skill matches; go on without one.'}
        return {'skills': [s._summary() for s in skills]}

    # ------------------------------------------------------------ MCP prompts
    @api.model
    def _prompts_list(self):
        return [{'name': s.slug, 'title': s.name, 'description': _short(s.description, 300),
                 'arguments': [{'name': 'details', 'required': False,
                                'description': 'What you want done (optional).'}]}
                for s in self._skills()]

    @api.model
    def _prompts_get(self, name, arguments=None):
        skill = self._skills().filtered(lambda s: s.slug == name)
        if not skill:
            raise UserError(_('No skill "%s" for this user.') % name)
        loaded = skill._load()
        text = 'Follow the skill "%s" (%s):\n\n%s' % (skill.name, skill.slug, loaded['instruction'])
        if loaded.get('documents'):
            text += '\n\nDocuments you can load with the skill tool: ' + ', '.join(
                d['slug'] for d in loaded['documents'])
        details = (arguments or {}).get('details')
        if details:
            text += '\n\nWhat I want done: ' + details
        return {'description': skill.name, 'messages': [{'role': 'user', 'content': {'type': 'text', 'text': text}}]}
