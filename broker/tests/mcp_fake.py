"""The parts of a stand-in admin system every broker test needs, now that
admin.py's MCP client is the official SDK's and a token endpoint is held to
its issuer first: an OAuth issuer's metadata (RFC 8414), and the login half
of an MCP server (`server/discover`, `initialize`,
`notifications/initialized`). A stand-in is a server of the older revisions
(it does not know `server/discover`) unless it says `modern`.
"""

import json
import urllib.parse

METADATA = "/.well-known/oauth-authorization-server"
MODERN = "2026-07-28"


def reply(number, result, extra=None):
    return 200, {"Content-Type": "application/json", **(extra or {})}, json.dumps({"jsonrpc": "2.0", "id": number, "result": result}).encode()


def issuer_answer(url, issuer=None, token_url=None):
    """An issuer's metadata when `url` asks for it, else None: the issuer is
    the address's origin unless given, its token endpoint `<origin>/oauth/token`
    unless given."""
    if METADATA not in url:
        return None
    parts = urllib.parse.urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    document = {"issuer": issuer or origin, "token_endpoint": token_url or origin + "/oauth/token",
                "grant_types_supported": ["client_credentials"], "authorization_response_iss_parameter_supported": True}
    return 200, {"Content-Type": "application/json"}, json.dumps(document).encode()


def login_answer(sent, session, modern=False):
    """The answer to an MCP login request, or None for anything else."""
    method = sent.get("method")
    if method == "server/discover":
        if modern:
            return reply(sent["id"], {"supportedVersions": [MODERN], "capabilities": {"tools": {}}, "resultType": "complete"})
        # A server of the older revisions: it knows no such method.
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"jsonrpc": "2.0", "id": sent["id"], "error": {"code": -32601, "message": "Method not found"}}).encode()
    if method == "initialize":
        return reply(sent["id"], {"protocolVersion": sent["params"]["protocolVersion"], "capabilities": {"tools": {}},
                                  "serverInfo": {"name": "stand-in", "version": "1"}}, {"Mcp-Session-Id": session})
    if method == "notifications/initialized":
        return 202, {}, b""
    return None


def methods(calls, url):
    """The JSON-RPC methods of the POSTs a stand-in got at `url`, in order."""
    return [json.loads(body)["method"] for _method, at, _headers, body in calls if at == url and body]
