"""MCP endpoint (Streamable HTTP, JSON responses only) and its OAuth 2.1 server.

An OAuth access token is an Odoo API key with scope ``adva_mcp`` and an
expiry: Odoo checks it (``auth='adva_mcp'``), the user sees and revokes it
under Preferences > Security, and nothing else stores tokens.
ponytail: no refresh tokens; when the key expires the client logs in again.
"""
import base64
import hashlib
import json
import logging
import time
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

from psycopg2 import OperationalError

from odoo import fields, http
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.http import request
from odoo.http import content_disposition
from odoo.tools import consteq
from odoo.tools.json import json_default

from ..models.adva_mcp import PARAM, SCOPE, TOOL_ALIASES

_logger = logging.getLogger(__name__)

PROTOCOL_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
SERVER_VERSION = '1.0.0'
MCP_PATH = '/adva_mcp'
GROUP_USER = 'adva_mcp.group_adva_mcp_user'
LOOPBACK_HOSTS = ('localhost', '127.0.0.1', '[::1]', '::1')
FORBIDDEN_SCHEMES = ('javascript', 'data', 'file', 'vbscript')
MAX_REGISTRATIONS_PER_HOUR = 30
WRITE_TOOLS = ('odoo_create', 'odoo_write', 'odoo_attachment', 'odoo_chatter')
DRAFT_TOOLS = {'create': 'odoo_create', 'write': 'odoo_write', 'attach': 'odoo_attachment',
               'message': 'odoo_chatter', 'note': 'odoo_chatter', 'activity': 'odoo_chatter',
               'direct': 'odoo_chatter'}
WRITE_INSTRUCTIONS = {
    'read': 'Read-only for this user: you cannot change data.',
    'draft': 'Changes are drafts the user approves in Odoo (odoo_create / odoo_write give a link).',
    'model': 'You may change data with odoo_create / odoo_write, directly or as a draft the user approves.',
}


def base_url():
    return request.env['ir.config_parameter'].sudo().get_param('web.base.url', '').rstrip('/')


def issuer():
    return base_url() + MCP_PATH


def json_response(data, status=200, headers=None):
    body = json.dumps(data, default=json_default, ensure_ascii=False)
    return request.make_response(body, status=status, headers=[
        ('Content-Type', 'application/json'), ('Cache-Control', 'no-store'), *(headers or [])])


def s256(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()


def redirect_allowed(uri, registered):
    """Exact match, except loopback redirects may use any port (RFC 8252 7.3)."""
    if uri in registered:
        return True
    parts = urlsplit(uri)
    if parts.scheme != 'http' or parts.hostname not in LOOPBACK_HOSTS:
        return False
    return any(
        (r := urlsplit(reg)).scheme == 'http' and r.hostname == parts.hostname and r.path == parts.path
        for reg in registered)


def redirect_uri_valid(uri):
    parts = urlsplit(uri or '')
    if not parts.scheme or parts.scheme.lower() in FORBIDDEN_SCHEMES or parts.fragment:
        return False
    if parts.scheme == 'http':
        return parts.hostname in LOOPBACK_HOSTS
    return parts.scheme != 'https' or bool(parts.hostname)


def can_use_mcp(user):
    return user.active and user._is_internal() and user.has_group(GROUP_USER)


class AdvaMcp(http.Controller):

    # ------------------------------------------------------------ MCP
    @http.route(MCP_PATH, type='http', auth='adva_mcp', methods=['POST', 'GET'],
                csrf=False, save_session=False)
    def mcp(self):
        if request.httprequest.method == 'GET':
            # No server-initiated stream: every answer comes back on the POST.
            return request.make_response('', status=405, headers=[('Allow', 'POST')])
        try:
            payload = request.get_json_data()
        except ValueError:
            return json_response({'jsonrpc': '2.0', 'id': None,
                                  'error': {'code': -32700, 'message': 'Parse error'}}, status=400)
        if not isinstance(payload, dict) or payload.get('jsonrpc') != '2.0' or 'method' not in payload:
            return json_response({'jsonrpc': '2.0', 'id': None,
                                  'error': {'code': -32600, 'message': 'Invalid request'}}, status=400)
        if 'id' not in payload:  # notification
            return request.make_response('', status=202)
        if not can_use_mcp(request.env.user):
            return json_response({'jsonrpc': '2.0', 'id': payload['id'], 'error': {
                'code': -32001, 'message': 'This user may not use MCP. An administrator can add the user '
                                           'to the "MCP User" group.'}}, status=403)
        request.update_context(adva_mcp=True)  # models can tell an MCP call from the web client
        method, params = payload['method'], payload.get('params') or {}
        if not isinstance(params, dict):
            return json_response({'jsonrpc': '2.0', 'id': payload['id'],
                                  'error': {'code': -32602, 'message': 'params must be an object'}})
        handler = {
            'initialize': self._initialize, 'ping': lambda p: {},
            'tools/list': self._tools_list, 'tools/call': self._tools_call,
            'prompts/list': self._prompts_list, 'prompts/get': self._prompts_get,
        }.get(method)
        if not handler:
            return json_response({'jsonrpc': '2.0', 'id': payload['id'], 'error': {
                'code': -32601, 'message': 'Method not found', 'data': {'method': method}}})
        try:
            result = handler(params)
        except UserError as e:
            return json_response({'jsonrpc': '2.0', 'id': payload['id'],
                                  'error': {'code': -32602, 'message': str(e)}})
        return json_response({'jsonrpc': '2.0', 'id': payload['id'], 'result': result})

    def _initialize(self, params):
        version = params.get('protocolVersion')
        info = params.get('clientInfo') or {}
        self._log('initialize', status='ok', client=f"{info.get('name', '')} {info.get('version', '')}".strip())
        user = request.env.user
        return {
            'protocolVersion': version if version in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            'capabilities': {'tools': {'listChanged': False}, 'prompts': {'listChanged': False}},
            'serverInfo': {'name': 'adva_mcp', 'title': 'Odoo', 'version': SERVER_VERSION, 'websiteUrl': base_url()},
            'instructions': (
                f"Odoo at {base_url()} (database {request.db}). You act as {user.name} "
                f"(res.users id {user.id}), company {user.company_id.name}, timezone {user.tz or 'UTC'}. "
                "Dates and datetimes are UTC. "
                f"{WRITE_INSTRUCTIONS[user._adva_mcp_write_mode()]} "
                "The company's procedures are skills: before a task, check the skill tool and follow the one that "
                "fits. "
                "Start with odoo_models to find the model, then odoo_browse (describe=true for its fields). "
                f"Link a record as {base_url()}/odoo/<model>/<id>. Links the user pastes from {base_url()} can be "
                "opened with odoo_browse url=... "
                "If a tool says a model or field is not available, do not try another route."),
        }

    def _tools_list(self, params):
        return {'tools': request.env['adva.mcp.tools']._tool_specs()}

    def _prompts_list(self, params):
        return {'prompts': request.env['adva.mcp.tools']._prompts_list()}

    def _prompts_get(self, params):
        name = params.get('name')
        try:
            result = request.env['adva.mcp.tools']._prompts_get(name, params.get('arguments'))
        except UserError as e:
            self._log('prompts/get', tool=name, status='error', message=str(e))
            raise
        self._log('prompts/get', tool=name, status='ok')
        return result

    def _tools_call(self, params):
        name, arguments = params.get('name'), params.get('arguments') or {}
        name = TOOL_ALIASES.get(name, name)
        if not isinstance(arguments, dict):
            return {'content': [{'type': 'text', 'text': 'arguments must be an object.'}], 'isError': True}
        start, status, message, result = time.monotonic(), 'ok', None, None
        try:
            with request.env.cr.savepoint():
                result = request.env['adva.mcp.tools']._call(name, arguments)
            text = json.dumps(result, default=json_default, ensure_ascii=False)
        except AccessError as e:
            status, message = 'denied', str(e)
        except (UserError, ValidationError, ValueError, TypeError, KeyError) as e:
            status, message = 'error', str(e) or e.__class__.__name__
        except OperationalError:
            raise  # a concurrent update: Odoo retries the whole request
        except Exception:
            _logger.exception('MCP tool %s failed', name)
            status, message = 'error', 'Internal error in the tool. The server log has the details.'
        changed = result if name in WRITE_TOOLS and isinstance(result, dict) else {}
        model = (result.get('model') if isinstance(result, dict) else None) or arguments.get('model')
        self._log('tools/call', tool=name, model=model, status=status, message=message,
                  arguments=json.dumps(arguments, default=json_default, ensure_ascii=False)[:2000],
                  duration_ms=int((time.monotonic() - start) * 1000),
                  res_model=changed.get('model'), res_id=changed.get('id') or 0, effects=changed.get('effects'),
                  reason=changed.get('reason'), is_draft=bool(changed.get('draft')))
        if message:
            return {'content': [{'type': 'text', 'text': message}], 'isError': True}
        return {'content': [{'type': 'text', 'text': text}], 'isError': False}

    def _log(self, method, **values):
        request.env['adva.mcp.log'].sudo().create({
            'user_id': request.env.uid, 'method': method, 'ip': request.httprequest.remote_addr,
            'client': values.pop('client', None) or (request.httprequest.user_agent.string or '')[:200],
            **values,
        })

    # ------------------------------------------------------------ discovery
    @http.route('/.well-known/oauth-protected-resource' + MCP_PATH,
                type='http', auth='public', methods=['GET'], cors='*', save_session=False)
    def protected_resource(self):
        return json_response({'resource': issuer(), 'authorization_servers': [issuer()],
                              'scopes_supported': ['mcp'], 'bearer_methods_supported': ['header']})

    @http.route(['/.well-known/oauth-authorization-server' + MCP_PATH,
                 MCP_PATH + '/.well-known/oauth-authorization-server',
                 '/.well-known/openid-configuration' + MCP_PATH,
                 MCP_PATH + '/.well-known/openid-configuration'],
                type='http', auth='public', methods=['GET'], cors='*', save_session=False)
    def authorization_server(self):
        oauth = issuer() + '/oauth'
        meta = {
            'issuer': issuer(),
            'authorization_endpoint': oauth + '/authorize',
            'token_endpoint': oauth + '/token',
            'response_types_supported': ['code'],
            'grant_types_supported': ['authorization_code'],
            'code_challenge_methods_supported': ['S256'],
            'token_endpoint_auth_methods_supported': ['none'],
            'scopes_supported': ['mcp'],
            'authorization_response_iss_parameter_supported': True,
        }
        if self._dcr_enabled():
            meta['registration_endpoint'] = oauth + '/register'
        return json_response(meta)

    # ------------------------------------------------------------ registration (RFC 7591)
    def _dcr_enabled(self):
        return request.env['ir.config_parameter'].sudo().get_param(PARAM + 'dcr') in ('True', 'true', '1')

    @http.route(MCP_PATH + '/oauth/register', type='http', auth='public', methods=['POST'], csrf=False,
                cors='*', save_session=False)
    def register(self):
        if not self._dcr_enabled():
            return self._oauth_error('access_denied', 'Self-registration is off on this server.', 403)
        try:
            data = request.get_json_data()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return self._oauth_error('invalid_client_metadata', 'Send the client metadata as JSON.')
        uris = data.get('redirect_uris')
        if not isinstance(uris, list) or not uris or not all(
                isinstance(u, str) and len(u) < 2000 and redirect_uri_valid(u) for u in uris):
            return self._oauth_error('invalid_redirect_uri',
                                     'redirect_uris must be https URLs, http loopback URLs or app schemes.')
        if data.get('token_endpoint_auth_method', 'none') != 'none':
            return self._oauth_error('invalid_client_metadata', 'Only public clients (PKCE) are supported.')
        Client = request.env['adva.mcp.oauth.client'].sudo()
        ip = request.httprequest.remote_addr
        recent = Client.with_context(active_test=False).search_count(
            [('registration_ip', '=', ip), ('create_date', '>', fields.Datetime.now() - timedelta(hours=1))])
        if recent >= MAX_REGISTRATIONS_PER_HOUR:
            return self._oauth_error('temporarily_unavailable', 'Too many registrations, try later.', 429)
        client = Client.create({'name': str(data.get('client_name') or 'AI client')[:100],
                                'redirect_uris': '\n'.join(uris), 'registration_ip': ip})
        return json_response({
            'client_id': client.client_id, 'client_name': client.name, 'redirect_uris': uris,
            'token_endpoint_auth_method': 'none', 'grant_types': ['authorization_code'],
            'response_types': ['code'], 'client_id_issued_at': int(time.time()),
        }, status=201)

    # ------------------------------------------------------------ authorization
    @http.route(MCP_PATH + '/oauth/authorize', type='http', auth='user', methods=['GET', 'POST'],
                sitemap=False)
    def authorize(self, **params):
        client = request.env['adva.mcp.oauth.client'].sudo().search(
            [('client_id', '=', params.get('client_id') or '')], limit=1)
        redirect_uri = params.get('redirect_uri') or ''
        if not client or not redirect_allowed(redirect_uri, client.redirect_uris.split()):
            # Never redirect to an unchecked URL: show the error here.
            return self._page(error=request.env._('This AI client is unknown or sent a return address it did not register.'))

        def back(**query):
            query.update(state=params.get('state'), iss=issuer())
            sep = '&' if '?' in redirect_uri else '?'
            return request.redirect(redirect_uri + sep + urlencode({k: v for k, v in query.items() if v}),
                                    local=False)

        # Before the user consents, errors are shown here: never send them to an address on a request's say-so.
        if params.get('response_type') != 'code':
            return self._page(error=request.env._('This AI client asked for an unsupported login type.'))
        if not params.get('code_challenge') or params.get('code_challenge_method') != 'S256':
            return self._page(error=request.env._('This AI client did not use the secure login (PKCE with S256).'))
        user = request.env.user
        if not can_use_mcp(user):
            return self._page(error=request.env._(
                                  '%(user)s (%(login)s) may not connect AI assistants. An administrator can add '
                                  'this user to the "MCP User" group.', user=user.name, login=user.login),
                              switch_redirect=request.httprequest.full_path)  # back here after signing in again
        if request.httprequest.method == 'GET':
            return self._page(client=client, user=user, params=params, mode=user._adva_mcp_write_mode())
        if params.get('decision') != 'allow':
            return back(error='access_denied')
        code = request.env['adva.mcp.oauth.code']._issue(client, user, redirect_uri, params['code_challenge'])
        return back(code=code)

    def _page(self, **values):
        return request.render('adva_mcp.consent', values, status=400 if values.get('error') else 200,
                              headers={'X-Frame-Options': 'DENY',
                                       'Content-Security-Policy': "frame-ancestors 'none'"})

    # ------------------------------------------------------------ token
    @http.route(MCP_PATH + '/oauth/token', type='http', auth='public', methods=['POST'], csrf=False,
                cors='*', save_session=False)
    def token(self, **params):
        if params.get('grant_type') != 'authorization_code':
            return self._oauth_error('unsupported_grant_type', 'Only authorization_code is supported.')
        grant = request.env['adva.mcp.oauth.code']._consume(params.get('code'))
        if not grant:
            return self._oauth_error('invalid_grant', 'The code is unknown, used or expired.')
        verifier = params.get('code_verifier') or ''
        if (grant['client'].client_id != params.get('client_id')
                or grant['redirect_uri'] != params.get('redirect_uri')
                or not verifier or not consteq(s256(verifier), grant['code_challenge'])):
            return self._oauth_error('invalid_grant', 'client_id, redirect_uri or code_verifier do not match.')
        user = grant['user']
        if not grant['client'].active or not can_use_mcp(user):
            return self._oauth_error('invalid_grant', 'This client or user may no longer use MCP.')
        days = int(request.env['ir.config_parameter'].sudo().get_param(PARAM + 'token_days') or 0) or 30
        days = max(1, min(days, 365))
        # sudo: the admin's MCP login lifetime applies, not the user's own API key limit.
        key = request.env['res.users.apikeys'].with_user(user).sudo()._generate(
            SCOPE, f'MCP: {grant["client"].name}'[:100], fields.Datetime.now() + timedelta(days=days))
        grant['client'].last_login = fields.Datetime.now()
        return json_response({'access_token': key, 'token_type': 'Bearer',
                              'expires_in': days * 86400, 'scope': 'mcp'})

    def _oauth_error(self, error, description, status=400):
        return json_response({'error': error, 'error_description': description}, status=status)

    # ------------------------------------------------------------ drafts
    @http.route(MCP_PATH + '/draft/<string:token>', type='http', auth='user', methods=['GET', 'POST'],
                sitemap=False)
    def draft(self, token, **post):
        """The owner reviews a draft change and approves or rejects it; nothing is saved before."""
        draft = request.env['adva.mcp.draft'].sudo().search([('token', '=', token)], limit=1)
        if not draft or draft.user_id != request.env.user or not can_use_mcp(request.env.user):
            return self._draft_page(error=request.env._('This draft does not exist or belongs to someone else.'), status=404)
        Tools = request.env['adva.mcp.tools']
        if request.httprequest.method == 'POST' and draft.state == 'pending':
            if post.get('decision') == 'reject':
                draft.state = 'rejected'
                self._log('draft/reject', tool=DRAFT_TOOLS[draft.operation], model=draft.res_model, status='ok',
                          res_model=draft.res_model, res_id=draft.res_id)
            else:
                start = time.monotonic()
                try:
                    with request.env.cr.savepoint():
                        result = Tools._apply_draft(draft)
                except (UserError, ValidationError, ValueError) as e:
                    return self._draft_page(draft=draft, lines=Tools._draft_lines(draft), error=str(e))
                self._log('draft/approve', tool=DRAFT_TOOLS[draft.operation], model=draft.res_model, status='ok',
                          res_model=draft.res_model, res_id=result['id'], effects=result['effects'],
                          duration_ms=int((time.monotonic() - start) * 1000))
                return request.redirect(result.get('redirect') or f"/odoo/{result['model']}/{result['id']}")
        return self._draft_page(draft=draft, lines=Tools._draft_lines(draft))

    def _draft_page(self, status=200, **values):
        if values.get('draft'):
            model = request.env['ir.model']._get(values['draft'].res_model)
            values['model_name'] = model.name if model else values['draft'].res_model
            values['title'] = request.env['adva.mcp.tools']._draft_title(values['draft'])
            values['waiting_upload'] = request.env['adva.mcp.tools']._draft_waiting_upload(values['draft'])
            env = request.env
            values['approve_label'] = {'message': env._('Approve and send'), 'direct': env._('Approve and send'), 'attach': env._('Approve and attach'),
                                       'activity': env._('Approve and schedule')}.get(values['draft'].operation,
                                                                                       env._('Approve and save'))
            if values['draft'].res_id:
                values['record_name'] = request.env[values['draft'].res_model].browse(
                    values['draft'].res_id).exists().display_name
        return request.render('adva_mcp.draft_page', values, status=status,
                              headers={'X-Frame-Options': 'DENY', 'Content-Security-Policy': "frame-ancestors 'none'"})

    # ------------------------------------------------------------ download links
    @http.route(MCP_PATH + '/file/<string:token>', type='http', auth='public', methods=['GET'], save_session=False,
                sitemap=False)
    def file(self, token):
        """Stream a file or report to whoever holds the link, as the user who asked for it, while it lasts."""
        link = request.env['adva.mcp.download'].sudo().search([('token', '=', token)], limit=1)
        if not link or link.expires_at < fields.Datetime.now() or not can_use_mcp(link.user_id):
            return request.not_found()
        user = link.user_id
        request.update_env(user=user.id)
        Tools = request.env['adva.mcp.tools']
        try:
            if link.attachment_id:
                att = Tools._find_attachment(link.attachment_id.id)
                response = request.env['ir.binary']._get_stream_from(att).get_response(as_attachment=True)
                what = att.name
            else:
                pdf, what = Tools._render_report(link.res_model, link.res_id, link.report_name)
                response = request.make_response(pdf, headers=[
                    ('Content-Type', 'application/pdf'), ('Content-Length', str(len(pdf))),
                    ('Content-Disposition', content_disposition(what))])
        except (AccessError, UserError) as e:
            self._log('file/download', tool='odoo_attachment', model=link.res_model or 'ir.attachment',
                      status='denied' if isinstance(e, AccessError) else 'error', message=str(e),
                      res_model=link.res_model or link.attachment_id.res_model,
                      res_id=link.res_id or link.attachment_id.res_id)
            return request.make_response(str(e), status=403, headers=[('Content-Type', 'text/plain; charset=utf-8')])
        self._log('file/download', tool='odoo_attachment', model=link.res_model or 'ir.attachment', status='ok',
                  res_model=link.res_model or link.attachment_id.res_model,
                  res_id=link.res_id or link.attachment_id.res_id, message=what)
        return response

    # ------------------------------------------------------------ upload links
    @http.route(MCP_PATH + '/upload/<string:token>', type='http', auth='public', methods=['PUT', 'POST'],
                csrf=False, save_session=False, sitemap=False)
    def upload(self, token, **post):
        """Receive the file of an upload link once: raw body (PUT) or multipart field "file" (POST).

        The token is enough for a command-line client; a browser signed in to Odoo must be its owner.
        """
        slot = request.env['adva.mcp.upload']._for_token(token)
        if not slot or slot.expires_at < fields.Datetime.now() or not can_use_mcp(slot.user_id):
            return json_response({'error': 'Unknown or expired upload link.'}, status=404)
        session_uid = request.session.uid
        if session_uid and session_uid != slot.user_id.id:
            return json_response({'error': 'Sign in as the user who asked for this upload.'}, status=403)
        upload = request.httprequest.files.get('file')
        if upload is not None:
            raw, filename, mimetype = upload.read(), upload.filename or '', upload.content_type or ''
        else:
            raw = request.httprequest.get_data(cache=False) or b''
            filename, mimetype = '', request.httprequest.headers.get('Content-Type') or ''
        error = slot._receive(raw, mimetype, filename)
        if error:
            return json_response({'error': error}, status=409 if 'already' in error else 400)
        result = {'status': 'received', 'filename': slot.filename, 'size': slot.file_size, 'sha256': slot.checksum}
        if slot.direct:
            request.update_env(user=slot.user_id.id)
            if request.env.user._adva_mcp_write_mode() != 'model':  # changed since the link was made
                return json_response({'error': 'Direct changes are no longer allowed for this user; ask again.'},
                                     status=403)
            Tools = request.env['adva.mcp.tools']
            try:
                with request.env.cr.savepoint():
                    if slot.pending:
                        result = dict(Tools._apply_pending(slot), status='saved')
                    else:
                        result = dict(Tools._attach_slot(slot), status='attached')
            except (AccessError, UserError, ValidationError) as e:
                return json_response({'error': str(e)}, status=422)
            tool = f"odoo_{slot.pending['operation']}" if slot.pending else 'odoo_attachment'
            self._log('upload/' + result['status'], tool=tool, model=slot.res_model, status='ok',
                      res_model=result['model'], res_id=result['id'], effects=result['effects'],
                      reason=slot.reason, message=slot.filename)
        if post.get('back'):  # the file picker of the approval page
            return request.redirect(post['back'])
        return json_response(result)
