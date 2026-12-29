# MCP compatibility: the features MCP 2026-07-28 deprecated

MCP 2026-07-28 deprecated four features: Roots, Sampling, Logging and Dynamic Client Registration. The earliest they may be removed is the first revision of the specification released on or after **2027-07-28**. This note records, for each of them, whether this repository (agents) uses it, how that was checked, and what migration is needed. Checked on 2026-12-26 for control#6143, against `main` at 19ddc9c.

## The upstream source

- The deprecated-features registry, <https://modelcontextprotocol.io/specification/2026-07-28/deprecated> (read 2026-12-26). Its table:

  | Feature | Deprecated by | Deprecated in | Migration path | Earliest removal |
  | --- | --- | --- | --- | --- |
  | Roots | SEP-2577 | 2026-07-28 | Pass directories or files via tool parameters, resource URIs, or server configuration | First revision released on or after 2027-07-28 |
  | Sampling | SEP-2577 | 2026-07-28 | Integrate directly with LLM provider APIs | First revision released on or after 2027-07-28 |
  | Logging | SEP-2577 | 2026-07-28 | Log to stderr for stdio transports; use OpenTelemetry for observability | First revision released on or after 2027-07-28 |
  | Dynamic Client Registration | PR #2858 | 2026-07-28 | Client ID Metadata Documents | First revision released on or after 2027-07-28 |

- The 2026-07-28 changelog, <https://modelcontextprotocol.io/specification/2026-07-28/changelog> (read 2026-12-26), "Deprecated": "Deprecate the Roots, Sampling, and Logging features (SEP-2577). These features remain fully functional during the deprecation window but new implementations should not add support for them", and "Deprecate the OAuth 2.0 Dynamic Client Registration Protocol (RFC7591) as a client registration mechanism in favor of Client ID Metadata Documents (PR #2858)".

The standards watch tracks this as `mcp-2026-07-28-deprecations` in `data/standards.json`.

## Where agents speaks MCP

All of it goes through the official Python SDK, `mcp` 2.3.0 (pinned in `scripts/mcp-requirements.txt` and `broker/requirements.txt`):

- **The `ghosts` server** (stdio), `scripts/ghosts_mcp.py` (`build_server`): a low-level `Server` with `on_list_tools` and `on_call_tool` only.
- **The desk server** (stdio), `desk/desk_mcp.py` (`build_server`): the same two handlers only.
- **The broker's client** for a business's admin system (Streamable HTTP), `broker/admin.py` (`McpSession._hold`): `mcp.Client(streamable_http_client(...), mode="auto", cache=None, client_info=...)`, with no callbacks and no `auth=`; it only lists and calls tools.

No other file opens an MCP server or client: `git grep -nE "from mcp|import mcp|FastMCP" -- '*.py' ':!tests' ':!**/tests/**'` names only these three (and `scripts/agentlib/mcpkit.py`, which installs and checks the SDK, imported by `scripts/work.py`).

What the SDK declares depends on what is passed to it, so not passing a feature's handler is not using it (read in the `mcp` 2.3.0 wheel): the server advertises `logging` only when a `logging/setLevel` handler is registered (`mcp/server/lowlevel/server.py`, `get_capabilities`), and the client advertises `sampling` only with a `sampling_callback` and `roots` only with a `list_roots_callback` (`mcp/client/session.py`, the client-capabilities builder). The SDK's own registration flow lives in `mcp/client/auth/`, used only through an `OAuthClientProvider` passed as `auth=`.

Each search below runs from the repository's root, leaves tests out, and prints nothing (exit 1) when the feature is not used.

### Roots

**Not used.** Neither server asks the client for roots, and the broker's client offers none.

    git grep -nE "list_roots_callback|on_roots_list_changed|roots/list|RootsCapability" -- '*.py' ':!tests' ':!**/tests/**'

The clients that run our stdio servers (Claude Code and the other harnesses) may still advertise roots; our servers never send `roots/list`, so nothing of ours depends on it.

### Sampling

**Not used.** Neither server asks the client to sample a model; the broker's client passes no `sampling_callback`, so it offers no sampling. Our servers reach models through the broker and the lab's gateway, not through MCP.

    git grep -nE "sampling_callback|sampling/createMessage|create_message\(|SamplingCapability" -- '*.py' ':!tests' ':!**/tests/**'

### Logging

**Not used.** Neither server registers `on_set_logging_level` or sends `notifications/message`; the broker's client sets no `logging_callback` or `log_level`. (The word `logging` in `broker/gcp.py` is the `gcloud logging` command group, not MCP.)

    git grep -nE "on_set_logging_level|logging/setLevel|send_log_message|logging_callback|log_level=|LoggingCapability" -- '*.py' ':!tests' ':!**/tests/**'

### Dynamic Client Registration

**Not used.** The broker signs in to a business's admin system with a client it was given beforehand (`client_id` and `client_secret` under `BROKER_ADMIN_DIR`), by the OAuth `client_credentials` grant, after holding the token endpoint to its issuer (`broker/admin.py`, `AdminDesk._issuer` and the token request after it). It never registers a client, and it passes no SDK `OAuthClientProvider`, which is what would.

    git grep -nE "registration_endpoint|OAuthClientProvider|OAuthClientMetadata|client_registration|/register\b" -- '*.py' ':!tests' ':!**/tests/**'

## Migration needed

**In agents: none.** No server or client here uses any of the four features, so a revision that removes them changes nothing we rely on. The one thing to keep doing is to not adopt them: when a server here needs a file or a directory, it takes it as a tool parameter or from its configuration (not Roots); when it needs a model, it calls the broker or the gateway (not Sampling); it logs to stderr (not Logging); and a new sign-in uses a pre-registered client or Client ID Metadata Documents (not Dynamic Client Registration). Nothing guards that by test today; `tests/test_mcp_no_http_sse.py` does the same for the old HTTP+SSE transport.

**Outside agents, not checked here.** `data/standards.json` (item `mcp`) also lists MCP code in other repositories: gnosis's server (`gnosis:src/gnosis/mcp_server.py`, on SDK 1.28.1, so 2025-11-25 at most), `bromigOS:bin/bromigos-ghosts-mcp` and `vector:holo/vector/mcp_server.py`. This note does not cover them. Whether gnosis moves to SDK 2.x or is retired is that repository's own work.
