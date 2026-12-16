<p align="center"><a href="https://rosenadvertising.com/datalink/?utm_source=github&utm_medium=readme-banner&utm_campaign=ultravox-mcp"><img src="https://image.rosenadvertising.com/datalink/readme-banner-v2.png" alt="DataLink by Rosen Advertising: don't want to install and run this yourself? Get it hosted." width="100%"></a></p>

# Ultravox MCP server

Connect Claude and other MCP clients to Ultravox voice AI. Ask _"Which tools are set up in our Ultravox account?"_ and the client makes this read call:

```text
list_tools(page_size=25)
```

It returns (synthetic data):

```json
{
  "results": [{ "toolId": "tool-0001", "name": "bookCallback" }],
  "next": null,
  "meta": { "returned": 1, "requested_limit": 25, "has_more": false }
}
```

[![CI](https://github.com/RosenAdvertising/ultravox-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/RosenAdvertising/ultravox-mcp/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/ultravox-mcp.svg)](https://pypi.org/project/ultravox-mcp/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B.svg)](LICENSE)

## What it does

Ultravox MCP server is a [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server for [Ultravox](https://ultravox.ai), the voice AI platform. It gives an MCP client such as Claude a set of tools for the Ultravox REST API.

- **Calls**: create a call and receive its `joinUrl`, list calls one page at a time, look one up, or delete one.
- **Transcripts**: read the messages of a call.
- **Tools**: list, look up, create and delete Ultravox tools.
- **Voices and account**: list voices and read the account record.
- **Guided workflows**: three prompts for provisioning an intake call, triaging transcripts and reviewing tool definitions.

## Scope and limits

**11 live tools** (7 read · 2 write · 2 delete · 0 unavailable) · **3 prompts** · **6 resources**

The server can create calls and tools, and it can permanently delete calls and tools. It covers the Ultravox REST API only: it does not join or stream a live call, it has no update operation for a call or a tool, and it has no way to tell which calls used a tool, so tool usage is always reported as unknown.

**Paging.** Every list tool takes `page_size`: default 25 (50 for `list_call_messages`), maximum 200. Only `list_calls` has a cursor: send `meta.next_cursor` from one result as `cursor` in the next request. `list_tools`, `list_voices` and `list_call_messages` return one batch and have no cursor, so rows beyond the batch are out of reach from this server. The live-data resources `ultravox://voices` and `ultravox://tools` read one batch of up to 100 rows. No list tool has a server-side filter. Each list result includes a `meta` object (`returned`, `requested_limit`, `has_more`) so a client can say whether what it read was partial.

**Rate limits.** On HTTP 429 the server waits and retries up to 3 times within 60 seconds of total waiting (see [Troubleshooting](#troubleshooting)).

**Protocol.** The server runs over stdio by default and offers an opt-in stateless Streamable HTTP mode that implements MCP specification 2026-07-28; clients on earlier protocol versions are served too. It is built on the MCP Python SDK, `mcp>=2.3,<3`.

**Releases.** `pip install ultravox-mcp` installs version 0.2.0 from PyPI, which predates HTTP mode and the changes described in the [changelog](CHANGELOG.md). Install from source to get them.

```text
MCP create_call  →  Ultravox REST  →  { callId, joinUrl, ... }
                                              |
                              joinUrl (wss://...) passed to Ultravox SDK
                                              |
                                     live audio session
```

The server handles the first three steps. From the `joinUrl` onward the work belongs to your application, which connects with the [Ultravox client SDK](https://docs.ultravox.ai) or a WebSocket client.

## Install

Requirements:

- Python 3.10+.
- An Ultravox account with an API key (in Ultravox: **Account → API Keys**).
- An MCP client (see [Connect a client](#connect-a-client)).

Install [uv](https://docs.astral.sh/uv/), then clone the repository and install its locked dependencies:

```bash
git clone https://github.com/RosenAdvertising/ultravox-mcp.git
cd ultravox-mcp
uv sync --locked
```

Run the setup command once. It prompts for your API key, saves it (see [Credential storage](#credential-storage)) and verifies the connection:

```bash
uv run ultravox-mcp-setup
```

Restart the MCP server after changing the key. Server messages that say to run `ultravox-mcp-setup` mean `uv run ultravox-mcp-setup` from your clone.

The server sends the key as `X-API-Key` on every request. It reads these variables:

| Variable                             | Required               | Default                              | Purpose and where to get it                                                                                                      |
| ------------------------------------ | ---------------------- | ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------- |
| `ULTRAVOX_API_KEY`                   | Yes (saved by setup)   | Keyring, then `~/.ultravox-mcp/.env` | Ultravox API key, from **Account → API Keys** in Ultravox. Use a placeholder such as `<your-api-key>` in any shared file.        |
| `ULTRAVOX_MCP_USE_KEYRING`           | No                     | `1`                                  | Set to `0`, `false`, `no` or `off` to skip the operating system keyring and store the key in the `.env` file.                    |
| `ULTRAVOX_ALLOWED_DESTINATION_HOSTS` | Only for `create_tool` | unset                                | Comma-separated approved hosts for `create_tool` destination URLs (see [Approved destination URLs](#approved-destination-urls)). |

HTTP mode adds five more variables, listed under [HTTP mode](#http-mode).

## Connect a client

Each block below starts the same command. Replace `/absolute/path/to/ultravox-mcp` with the path of your clone. The API key is read from the keyring or file that setup wrote, so no key appears in the client configuration.

### Claude Desktop

Add the server to `claude_desktop_config.json` (`~/Library/Application Support/Claude/` on macOS, `%APPDATA%\Claude\` on Windows), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "ultravox": {
      "command": "uv",
      "args": [
        "run",
        "--locked",
        "--directory",
        "/absolute/path/to/ultravox-mcp",
        "ultravox-mcp"
      ]
    }
  }
}
```

### Claude Code

```bash
claude mcp add ultravox -- uv run --locked --directory /absolute/path/to/ultravox-mcp ultravox-mcp
```

### Cursor

Add the server to `.cursor/mcp.json` in a project, or to `~/.cursor/mcp.json` for every project:

```json
{
  "mcpServers": {
    "ultravox": {
      "command": "uv",
      "args": [
        "run",
        "--locked",
        "--directory",
        "/absolute/path/to/ultravox-mcp",
        "ultravox-mcp"
      ]
    }
  }
}
```

### Codex

Add the server to `~/.codex/config.toml`:

```toml
[mcp_servers.ultravox]
command = "uv"
args = ["run", "--locked", "--directory", "/absolute/path/to/ultravox-mcp", "ultravox-mcp"]
```

Any other stdio MCP client takes the same command and arguments.

## Verify

To check a saved key without re-running setup:

```bash
uv run ultravox-mcp-verify
```

The command contacts Ultravox: it reads the account record and, where that endpoint is not offered, requests a single call row instead. A pass prints a line that starts with `OK`, such as `OK — account: id=<account id>`, and exits with status 0. A failure prints an `ERROR:` line on stderr and exits with status 1.

## Tools

The server registers 11 tools. Class is R for a read, W for a write and D for a delete.

| Tool                 | Class | What it does                                                                                                                                                                                                        |
| -------------------- | ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `get_account`        | R     | Account record for the configured API key.                                                                                                                                                                          |
| `list_calls`         | R     | One page of calls (`page_size` default 25, maximum 200, optional `cursor`).                                                                                                                                         |
| `get_call`           | R     | One call by ID.                                                                                                                                                                                                     |
| `create_call`        | W     | Create a call and return its record with a `joinUrl`.                                                                                                                                                               |
| `delete_call`        | D     | Permanently delete a call.                                                                                                                                                                                          |
| `list_call_messages` | R     | Transcript messages of a call in one batch (`page_size` default 50, maximum 200, no cursor).                                                                                                                        |
| `list_tools`         | R     | Ultravox tools in one batch (`page_size` default 25, maximum 200, no cursor).                                                                                                                                       |
| `get_tool`           | R     | One tool by ID.                                                                                                                                                                                                     |
| `create_tool`        | W     | Create a tool from a name, description, parameters schema and HTTP config (`baseUrlPattern` and `httpMethod`). The destination host must be approved (see [Approved destination URLs](#approved-destination-urls)). |
| `delete_tool`        | D     | Permanently delete a tool.                                                                                                                                                                                          |
| `list_voices`        | R     | Voices in one batch (`page_size` default 25, maximum 200, no cursor).                                                                                                                                               |

## Prompts

The server registers three prompts. Each one has the sections Goal, Steps, Coverage, Output and Limits.

| Prompt                    | What it does                                                                                                                                                       |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `provision_intake_call`   | Drafts an after-hours intake script that opens with the four-line receptionist disclosure, shows it for approval, then provisions one call (optional `firm_name`). |
| `triage_call_transcripts` | Reads recent calls and their transcripts and sorts them for intake follow-up. It changes nothing.                                                                  |
| `review_tool_inventory`   | Reviews tool definitions and flags the ones a person should look at. Usage is reported as unknown, and it changes nothing.                                         |

## Resources

The server registers six resources. The first three are reference material and make no Ultravox request.

| Resource                      | What it provides                                                                                                 |
| ----------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `ultravox://capabilities`     | JSON inventory generated from the registry: tool classes, groups and paging, prompt arguments and resource URIs. |
| `ultravox://guide/workflows`  | Where IDs come from, paging and filter limits per list tool, formats and short recipes.                          |
| `ultravox://reference/safety` | Authentication, tool annotations, error codes, retries, logging and the rules for voice scripts and call data.   |
| `ultravox://security-notes`   | Earlier address of the safety reference, kept with the same content.                                             |
| `ultravox://voices`           | Live read: first page of voices, up to 100 rows.                                                                 |
| `ultravox://tools`            | Live read: first page of tools on the account, up to 100 rows.                                                   |

## Safety

Every tool declares the four standard MCP tool annotations, so a host application can decide when to ask before a call runs.

| Tools                                                                                                  | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` |
| ------------------------------------------------------------------------------------------------------ | -------------- | ----------------- | ---------------- | --------------- |
| `get_account`, `list_calls`, `get_call`, `list_call_messages`, `list_tools`, `get_tool`, `list_voices` | true           | false             | true             | true            |
| `create_call`, `create_tool`                                                                           | false          | false             | false            | true            |
| `delete_call`, `delete_tool`                                                                           | false          | true              | true             | true            |

Annotations are hints for the client. The Ultravox API key and the account's permissions are what enforce access, and your client's own approval settings still apply.

**Deletes are permanent.** `delete_call` and `delete_tool` each remove one record, and this server has no undo. There is no update tool: a tool can be created and deleted, not changed.

**Voice scripts reach real callers.** The `system_prompt` given to `create_call` is what a live voice agent says and does. Review it like a code change. The prompt `provision_intake_call` opens every drafted AI receptionist greeting with these four lines, in this order, with the firm name substituted:

```text
This is an automated assistant answering for [Firm Name].
I cannot give legal advice.
Speaking with me does not create an attorney-client relationship with [Firm Name].
This call may be recorded. If this is an emergency, hang up and call 911.
```

### Call join URL is a secret

`create_call` returns `joinUrl` to the user's own client so it can join the call. **`joinUrl` is a one-time secret: treat it like a short-lived token.** Do not share it or put it in logs, analytics, screenshots, or persistent transcripts.

### Approved destination URLs

Set `ULTRAVOX_ALLOWED_DESTINATION_HOSTS` in the server environment, for example
`ULTRAVOX_ALLOWED_DESTINATION_HOSTS=hooks.firm.example,.integrations.firm.example`.
Comma-separated exact hosts allow only that host; a leading dot allows the domain
and its subdomains. Matching ignores case and trailing dots and normalizes IDNA.
An empty or unset list refuses destination URLs before any request. HTTPS, no
userinfo, and public literal addresses remain required. This administrator-owned
list prevents model-supplied destinations from sending data to arbitrary hosts,
including private-address DNS aliases and unapproved redirectors. Approve only
hosts whose DNS and redirects the firm trusts; the vendor executes requests later.
Tools cannot change this setting.

`create_tool` accepts only `baseUrlPattern` and `httpMethod` in `http_config`. The method must be GET, POST, PUT, PATCH, DELETE, HEAD, or OPTIONS. URL templates may vary the path and query but cannot vary the HTTPS scheme or hostname. Headers and other keys in this dictionary are rejected.

### HTTP mode

Stdio is the default. Set `ULTRAVOX_MCP_TRANSPORT=streamable-http` to serve the stateless Streamable HTTP transport from MCP specification 2026-07-28 at `/mcp`. Each request stands alone: no initialization handshake and no `Mcp-Session-Id`. Clients on earlier protocol versions are served on the same endpoint.

> **Security: this endpoint has no authentication and no TLS.** Anyone who can reach the port can run every tool, including write and delete tools, with this server's vendor credentials. Keep the default loopback bind (`127.0.0.1`), or put the server behind an authenticating TLS proxy on a private network. `ULTRAVOX_MCP_ALLOWED_HOSTS` and `ULTRAVOX_MCP_ALLOWED_ORIGINS` protect against browser DNS rebinding, not against direct callers. A proxy in front of it needs connection and idle timeouts: a legacy-style `GET /mcp` with `Accept: text/event-stream` holds a stream open until the client disconnects.

| Variable                       | Default     | Purpose                                                                                                                                                                                    |
| ------------------------------ | ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ULTRAVOX_MCP_TRANSPORT`       | `stdio`     | `stdio` or `streamable-http`. An empty value selects `stdio`.                                                                                                                              |
| `ULTRAVOX_MCP_HOST`            | `127.0.0.1` | Bind address. An empty value selects `127.0.0.1`. `127.0.0.1`, `localhost` and `::1` use the SDK's built-in Host and Origin checks; any other value requires `ULTRAVOX_MCP_ALLOWED_HOSTS`. |
| `PORT`                         | `8080`      | Port; must be an integer.                                                                                                                                                                  |
| `ULTRAVOX_MCP_ALLOWED_HOSTS`   | unset       | Comma-separated `Host` header values accepted on a non-loopback bind, such as `mcp.example.com:8080` or `mcp.example.com:*`.                                                               |
| `ULTRAVOX_MCP_ALLOWED_ORIGINS` | unset       | Comma-separated `Origin` values accepted on a non-loopback bind, such as `https://client.example.com`. Requests without an `Origin` header are accepted.                                   |

Ultravox credentials come from the same configuration as stdio (see [Install](#install)), never from the request.

```bash
ULTRAVOX_MCP_TRANSPORT=streamable-http PORT=8080 uv run --locked ultravox-mcp
```

Point the MCP client at `http://127.0.0.1:8080/mcp`.

## Security and privacy

Ultravox credentials stay on the machine that runs the server: they come from the setup command and your operating system's keyring, never from the client. The server's own requests go only to the Ultravox API at `https://api.ultravox.ai`. Call transcripts and tool definitions pass from Ultravox through the server to your MCP client and are not stored by the server.

Logs go to standard error. The server's own log lines hold event names, reason labels and HTTP status codes. They never include the API key, request or response bodies, transcripts or the `joinUrl`, and an error message never repeats an Ultravox response body, a request URL or a credential.

To report a suspected vulnerability, please contact [Rosen Advertising](https://rosenadvertising.com/) privately instead of opening a public issue.

### Credential storage

By default your API key (`ULTRAVOX_API_KEY`) is stored in your operating system's native secret store via the cross-platform [`keyring`](https://github.com/jaraco/keyring) library:

| OS      | Backend                                  |
| ------- | ---------------------------------------- |
| macOS   | Keychain                                 |
| Windows | Credential Manager                       |
| Linux   | Secret Service (GNOME Keyring / KWallet) |

With an available keyring backend, the secret is saved under the service name `ultravox-mcp` without a clear-text file copy.

**File fallback.** On a host with no keyring backend (for example a headless Linux box without Secret Service), or if you set `ULTRAVOX_MCP_USE_KEYRING=0`, the key falls back to a `~/.ultravox-mcp/.env` file with `0600` permissions. On Windows, the file is stored in the user's profile and protected by Windows' default per-user access rules. On POSIX, files are created with `0600` permissions and writes fail closed if private permissions cannot be established.

**Read order.** A value set in the process environment is used as is. When `ULTRAVOX_API_KEY` is not set, the server reads the OS keyring, then the `~/.ultravox-mcp/.env` file, once at startup. A key exported in your shell therefore overrides the keyring and the file, and the keyring entry written by setup is used only while the variable is unset.

**Pluggable backend.** `keyring` lets you point at any secret store. For example, install [`keyrings.cryptfile`](https://pypi.org/project/keyrings.cryptfile/) for an encrypted file backend, or a cloud backend, then select it with the standard `PYTHON_KEYRING_BACKEND` environment variable or a `keyringrc.cfg`. See the [keyring configuration docs](https://github.com/jaraco/keyring#configuring).

## Troubleshooting

- **Authentication failure** (`AUTH_FAILED` or `PERMISSION_DENIED`): run `uv run ultravox-mcp-verify`. If the key is wrong, run `uv run ultravox-mcp-setup` again and restart the MCP server. A key exported in your shell overrides the saved one.
- **Server not listed in the client**: check that the path in the client configuration is the absolute path of your clone and that `uv` is on the client's `PATH`, then restart the client.
- **Rate limiting** (`RATE_LIMITED`): the server has already waited and retried. Wait the number of seconds in the message before trying again.
- **JSON or "unexpected token" errors in the client**: something other than the server wrote to standard output. Start the server only with the commands above; its own logs go to standard error.
- **HTTP mode will not start**: the server exits with a message on stderr and a non-zero status when `ULTRAVOX_MCP_TRANSPORT` is neither `stdio` nor `streamable-http`, when `PORT` is not an integer, or when a non-loopback `ULTRAVOX_MCP_HOST` is set without `ULTRAVOX_MCP_ALLOWED_HOSTS`.
- **A list looks short**: three of the four list tools return one batch with no cursor. Check `meta.has_more` in the result and raise `page_size` (maximum 200).

A failed tool call returns an MCP error result (`isError`) whose message has one shape: a code, what happened, then what to do next.

| Situation                                                                 | What the tool returns                                                                                                                                                                                                              |
| ------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Credentials missing                                                       | "AUTH_FAILED: No Ultravox API key found. Set ULTRAVOX_API_KEY or run ultravox-mcp-setup, then restart the MCP server."                                                                                                             |
| Key rejected (HTTP 401)                                                   | "AUTH_FAILED: Ultravox rejected the API key (HTTP 401). Re-run ultravox-mcp-setup, then restart the MCP server."                                                                                                                   |
| Access denied (HTTP 403)                                                  | "PERMISSION_DENIED: The Ultravox account lacks permission for this action (HTTP 403). Check the account and plan in Ultravox, or re-run ultravox-mcp-setup with another key."                                                      |
| Not found (HTTP 404)                                                      | "NOT_FOUND: Ultravox has no record with that identifier (HTTP 404). Look the ID up again with list_calls or list_tools, then retry."                                                                                               |
| Rate limited (HTTP 429)                                                   | After the retries below: "RATE_LIMITED: Ultravox rate limit reached (HTTP 429) after 3 automatic retries. Retry after N seconds." The retry count and N vary.                                                                      |
| Request rejected (HTTP 400 or 422)                                        | "VALIDATION_ERROR: Ultravox rejected the request (HTTP 400). Check the argument values against the tool schema, then retry."                                                                                                       |
| Operation not offered (HTTP 405 or 501)                                   | "UNSUPPORTED: Ultravox does not offer this operation to this account (HTTP 501). Choose another tool or check the account plan in Ultravox."                                                                                       |
| Any other HTTP error                                                      | "UPSTREAM_ERROR: Ultravox returned HTTP 500. The service could not complete the request. Retry later, and check the record first if this was a write." The status varies, and the middle sentence is one of a few fixed sentences. |
| Success response that is not JSON, on a read                              | "UPSTREAM_ERROR: Ultravox returned a response that is not JSON (HTTP 200). Retry later."                                                                                                                                           |
| Success response that is not JSON, on a write                             | "UPSTREAM_ERROR: Ultravox returned a response that is not JSON (HTTP 200); the outcome is unknown. Check whether the operation completed before retrying." The server sends the request once and never repeats it.                 |
| Success response with `success: false`, or holding only an `error` object | "UPSTREAM_ERROR: Ultravox reported that the operation failed. Check the record with a read tool before retrying." The vendor's error text is never shown.                                                                          |
| Timeout or connection failure on a read                                   | "TIMEOUT: Ultravox request timed out or the connection failed. Check connectivity and retry."                                                                                                                                      |
| Timeout or connection failure on a write                                  | "TIMEOUT: Ultravox request timed out or the connection failed; the outcome is unknown. Check whether the operation completed before retrying."                                                                                     |
| Destination host not approved (`create_tool`)                             | "VALIDATION_ERROR: baseUrlPattern must be a public HTTPS URL with a fixed hostname and no userinfo. Configure ULTRAVOX_ALLOWED_DESTINATION_HOSTS with trusted hosts."                                                              |
| Invalid arguments                                                         | A message such as "VALIDATION_ERROR: Invalid arguments for list_calls; page_size (expected an integer from 1 to 200). Correct the named arguments and retry."                                                                      |
| Unknown tool name                                                         | "UNSUPPORTED: This server has no tool with that name. Choose a name from tools/list."                                                                                                                                              |
| Unexpected failure                                                        | "Error executing tool" followed by the tool name, with no detail.                                                                                                                                                                  |

Every Ultravox request has a 30-second timeout. On HTTP 429 the server waits for the `Retry-After` interval (10 seconds when the header is missing or not a whole number of seconds) and retries, up to 3 times per request and 60 seconds of total waiting; if the next wait would exceed what is left, the tool returns the rate-limit message at once. The server does not retry timeouts, connection failures or 5xx responses. A failed resource read returns the same coded message, or "Unable to read this Ultravox resource. Try again or check the connection."

## Development

The test suite runs offline and needs no Ultravox account: every Ultravox API call is answered by a test double for the `requests` session. It includes `tests/test_gold_standard_contract.py`, which checks instructions, prompts, resources, tool annotations, error messages and the stdio stream against the live registry.

```bash
uv sync --locked
uv run --locked pytest -q
uv run --locked ruff check .
```

CI runs the suite on every push and pull request to `main`.

## License

MIT. See [LICENSE](LICENSE).

Built and maintained by [Rosen Advertising](https://rosenadvertising.com/).
Ask about hosting with [DataLink](https://rosenadvertising.com/datalink/?utm_source=github&utm_medium=readme-footer&utm_campaign=ultravox-mcp).
