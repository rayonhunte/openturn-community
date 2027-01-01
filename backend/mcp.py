"""The address agents connect to: the Model Context Protocol over HTTP, with only what tools need.

Each request stands alone and is answered with one JSON object: no session, no stream. The current revision
(2026-07-28) describes itself in every request; the two before it open with ``initialize``, and are answered
the same way without remembering anything, because agents in use still speak them. Specification:
https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
"""
from __future__ import annotations

import base64
import binascii
import json

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import about, agent_staff
from .agent_tools import TOOLS, allowed, call
from .agents import admit
from .connect import challenge
from .domain import RuleError
from .http_boundary import AGENTS
from .text import say

CURRENT = '2026-07-28'
EARLIER = ('2025-11-25', '2025-06-18')
SUPPORTED = [CURRENT, *EARLIER]
META = 'io.modelcontextprotocol/'
INVALID_REQUEST, NO_METHOD, INVALID_PARAMS, HEADER_MISMATCH, NO_VERSION = -32600, -32601, -32602, -32020, -32022
FRESH = 300_000  # Milliseconds an agent may keep the list of tools.


class Fault(Exception):
    def __init__(self, code, wording, status=400, data=None):
        super().__init__(wording)
        self.code, self.status, self.data = code, status, data


def decoded(value):
    """A header's value; one that is not plain ASCII arrives as =?base64?...?= ."""
    if value and value.startswith('=?base64?') and value.endswith('?='):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode()
        except (binascii.Error, ValueError):
            return None
    return value


def version(message, params, headers):
    """The revision this request speaks. The current one repeats its version, method and tool in headers."""
    sent, meta = headers.get('mcp-protocol-version'), params.get('_meta')
    meta = meta if isinstance(meta, dict) else {}
    claimed = meta.get(META+'protocolVersion')
    if claimed is None:
        if sent in EARLIER or sent is None:
            return EARLIER[0] if sent is None else sent
        if sent == CURRENT:
            raise Fault(INVALID_PARAMS, say('agent.protocol.meta'))
        raise Fault(NO_VERSION, say('agent.protocol.version'), data={'supported': SUPPORTED, 'requested': sent})
    if sent != claimed:
        raise Fault(HEADER_MISMATCH, say('agent.protocol.header', header='MCP-Protocol-Version'))
    if claimed != CURRENT:
        raise Fault(NO_VERSION, say('agent.protocol.version'), data={'supported': SUPPORTED, 'requested': claimed})
    if not isinstance(meta.get(META+'clientCapabilities'), dict):
        raise Fault(INVALID_PARAMS, say('agent.protocol.meta'))
    if headers.get('mcp-method') != message['method']:
        raise Fault(HEADER_MISMATCH, say('agent.protocol.header', header='Mcp-Method'))
    if message['method'] == 'tools/call' and decoded(headers.get('mcp-name')) != params.get('name'):
        raise Fault(HEADER_MISMATCH, say('agent.protocol.header', header='Mcp-Name'))
    return CURRENT


def failed(wording):
    """An answer the agent can act on, such as a rule the change broke. Not a fault in the protocol."""
    return {'content': [{'type': 'text', 'text': wording}], 'isError': True}


def result(auth, agent, message, params, spoken):
    method = message['method']
    if method == 'tools/list':
        # Which tools are listed depends on the key, so no shared cache may keep the answer.
        return {'tools': [tool.shown() for tool in allowed(agent)],
                **({'ttlMs': FRESH, 'cacheScope': 'private'} if spoken == CURRENT else {})}
    if method == 'tools/call':
        tool = TOOLS.get(params['name']) if isinstance(params.get('name'), str) else None
        if tool is None or tool not in allowed(agent):
            raise Fault(INVALID_PARAMS, say('agent.protocol.tool'), 400 if spoken == CURRENT else 200)
        try:
            given = params.get('arguments')
            sent = tool.arguments.model_validate({} if given is None else given).model_dump(exclude_unset=True)
            found = call(auth, agent, tool, sent)
        except ValidationError as error:
            wrong = '.'.join(str(part) for part in error.errors()[0]['loc'])
            return failed(say('agent.arguments.wrong', field=wrong[:80]) if wrong else say('agent.arguments.shape'))
        except RuleError as error:
            if error.status in {401, 429, 503}:
                raise  # The key, or a limit: true of any request, and told by the status.
            return failed(str(error))
        return {'content': [{'type': 'text', 'text': json.dumps(found, ensure_ascii=False)}],
                'structuredContent': found, 'isError': False}
    if spoken == CURRENT and method == 'server/discover':
        return {'supportedVersions': SUPPORTED, 'capabilities': {'tools': {}}, 'instructions': instructions(agent),
                'ttlMs': FRESH, 'cacheScope': 'private'}
    if spoken != CURRENT and method == 'initialize':
        asked = params.get('protocolVersion')
        return {'protocolVersion': asked if asked in EARLIER else EARLIER[0], 'capabilities': {'tools': {}},
                'serverInfo': server(), 'instructions': instructions(agent)}
    if spoken != CURRENT and method == 'ping':
        return {}
    raise Fault(NO_METHOD, say('agent.protocol.method'), 404 if spoken == CURRENT else 200)


def instructions(agent):
    manage, staff = 'manage' in agent.permissions, 'staff' in agent.permissions
    return say('agent.instructions.all' if manage and staff else 'agent.instructions.manage' if manage else
               'agent.instructions.staff' if staff else 'agent.instructions')


def server():
    return {'name': 'openturn', 'title': 'OpenTurn', 'version': about.VERSION}


def member(message):
    """The staff account this message asks to change. Its key and form are checked later; this only names the lock."""
    params = message.get('params') if isinstance(message, dict) and message.get('method') == 'tools/call' else None
    return agent_staff.target(params.get('name'), params.get('arguments')) if isinstance(params, dict) else None


def answer(auth, agent, message, headers):
    """One message in, one status and body out. A body of None is a notification taken note of."""
    number = message.get('id') if isinstance(message, dict) else None
    number = number if type(number) in (str, int) else None
    try:
        if (not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or not isinstance(message.get('method'), str)
                or 'id' in message and number is None or not isinstance(message.get('params', {}), dict)):
            raise Fault(INVALID_REQUEST, say('agent.protocol.request'))
        if 'id' not in message:
            return 202, None  # Nothing an agent can announce changes anything here.
        params = message.get('params', {})
        spoken = version(message, params, headers)
        found = result(auth, agent, message, params, spoken)
        if spoken == CURRENT:
            found = {'resultType': 'complete', **found, '_meta': {META+'serverInfo': server()}}
        return 200, {'jsonrpc': '2.0', 'id': number, 'result': found}
    except Fault as fault:
        return fault.status, {'jsonrpc': '2.0', **({'id': number} if number is not None else {}), 'error': {
            'code': fault.code, 'message': str(fault), **({'data': fault.data} if fault.data else {})}}


def install_mcp_route(app, auth):
    @app.post(AGENTS)
    async def agent_request(request: Request):
        body = await request.body()  # The boundary has already checked that this is JSON, and its size.
        headers = request.headers

        def handle():
            message = json.loads(body or b'null')
            return admit(auth, headers.get('authorization'), lambda agent: answer(auth, agent, message, headers),
                         member(message))
        try:
            status, reply = await run_in_threadpool(handle)
        except RuleError as error:
            if error.status != 401:
                raise
            # A key that stopped while this ran is told the same way at its next request.
            told = challenge(auth, headers.get('authorization')) if getattr(error, 'apps', False) else 'Bearer'
            return JSONResponse({'error': str(error)}, status_code=401, headers={'WWW-Authenticate': told})
        return Response(status_code=status) if reply is None else JSONResponse(reply, status_code=status)
