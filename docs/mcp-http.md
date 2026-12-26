# Shared Cartable MCP server over HTTP (`cartable-mcp-http`)

`cartable-mcp-http` runs **one** Cartable MCP backend that **several independent clients** reach by URL, over MCP Streamable HTTP. Every message goes through the same handler as the stdio server, so the tool rules are identical: read-only by default, no `cartable_grant` tool, no `human` role, orchestrator tools hidden unless enabled, pinned root. It has **zero external dependencies** (Python 3.10+ standard library only).

The stdio server `cartable-mcp` ([docs/mcp.md](mcp.md)) remains the simplest option when each client can launch its own process. Use the HTTP server when several clients should share one running backend, or when the cards live on another machine.

Both commands are installed with the package (see [Install](mcp.md#install)). From a clone: `python -m cartable_cli.mcp_http` and `python -m cartable_cli.mcp_proxy`.

## Quick start

Create a private token file (at least 32 characters, one line, owner-only):

```bash
mkdir -p ~/.config/cartable
umask 077
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.config/cartable/token
chmod 600 ~/.config/cartable/token
```

Start the server:

```bash
cartable-mcp-http --root /path/to/project --token-file ~/.config/cartable/token --port 8765
```

It listens on `http://127.0.0.1:8765/mcp` as a single read-only profile named `default`. Add `--allow-mutations` (and optionally `--allowed-roles` and `--require-expect-revision`) to enable write tools for that profile, exactly as with `cartable-mcp`. `--quiet` turns off request logging on stderr.

## Profiles

Use `--profiles` instead of `--token-file` to give clients different rights. Each client gets its own token; the profiles file holds only the SHA-256 digests of those tokens:

```json
{
  "profiles": [
    { "name": "reader", "token_sha256": "<64 hex>" },
    {
      "name": "worker",
      "token_sha256": "<64 hex>",
      "allow_mutations": true,
      "allowed_roles": ["worker"]
    }
  ]
}
```

Compute a digest from a token file:

```bash
cartable-mcp-http --hash-token < ~/.config/cartable/worker-token
```

Start the server with the rights the profiles may use:

```bash
cartable-mcp-http --root /path/to/project --profiles ~/.config/cartable/profiles.json \
  --allow-mutations --allowed-roles worker,verifier
```

- A profile is **read-only by default**; `allow_mutations: true` opts in.
- Server flags are a **cap**: a profile that asks for mutations while the server lacks `--allow-mutations`, or names a role outside `--allowed-roles`, makes startup fail. A profile without `allowed_roles` inherits the server's roles.
- Names match `[a-z][a-z0-9_-]{0,31}`. Duplicate names and two profiles sharing one token are refused. Unknown keys are refused.

## Connecting clients

### Streamable HTTP clients

For a client that speaks Streamable HTTP directly:

```json
{
  "mcpServers": {
    "cartable": {
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer <token>" }
    }
  }
}
```

Claude Code:

```bash
claude mcp add --transport http cartable http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $(cat ~/.config/cartable/token)"
```

This stores the token in Claude Code's own configuration file. Use the bridge below with `--token-file` to keep it only in the token file.

Codex CLI (`~/.codex/config.toml`), with the token in an environment variable:

```toml
[mcp_servers.cartable]
url = "http://127.0.0.1:8765/mcp"
bearer_token_env_var = "CARTABLE_MCP_TOKEN"
```

Other clients differ in how they take headers (some use an environment variable or a secret store, some a `headers` field). Keep the token in the client's secret or environment mechanism, not in a committed file.

### Stdio clients: the bridge

`cartable-mcp-proxy` lets a client that only launches stdio servers use the shared backend. It reads JSON-RPC lines on stdin, posts them to the URL with the bearer token, and writes the replies on stdout. The token comes from `--token-file` or the `CARTABLE_MCP_TOKEN` environment variable, never from argv.

```json
{
  "mcpServers": {
    "cartable-worker": {
      "command": "cartable-mcp-proxy",
      "args": ["--url", "http://127.0.0.1:8765/mcp", "--token-file", "~/.config/cartable/worker-token"]
    }
  }
}
```

Or omit `--token-file` and provide `CARTABLE_MCP_TOKEN` through the client's environment. Codex CLI (`~/.codex/config.toml`):

```toml
[mcp_servers.cartable-worker]
command = "cartable-mcp-proxy"
args = ["--url", "http://127.0.0.1:8765/mcp", "--token-file", "~/.config/cartable/worker-token"]
```

The bridge does not follow redirects or HTTP proxy environment variables, so the token goes only to the configured URL. `--timeout` (default 60 seconds) bounds each network step (connect, send, one read), not the whole request.

## Protocol details

- One endpoint: `POST /mcp`. Any other path returns 404.
- Responses are plain JSON (`application/json`); there is no SSE stream. `GET /mcp` returns 405.
- `initialize` returns an `Mcp-Session-Id`. Later requests must send it. The session is bound to the profile that opened it; another profile sees it as unknown.
- `DELETE /mcp` with `Mcp-Session-Id` ends the session.
- An unknown or expired session returns 404; the client sends `initialize` again. The bridge does this automatically, once per request, by replaying the client's original `initialize`.
- JSON-RPC batches are refused (400). Bodies need `Content-Length`; chunked bodies are refused.
- A present `MCP-Protocol-Version` header must be a supported version (`2025-06-18`, `2025-03-26`, `2024-11-05`), otherwise 400.

## Security model (enforced in code)

- **Fixed `--root`.** Mandatory, fixed at startup; per-call `root` is refused. If `cartable/`, `cartable/cards/`, or `cartable/memory/` is or directly holds a symbolic link that leaves the root, every tool call fails with `link_outside_root` until the link is removed. If your `cartable/` folder is itself such a link, pass its real path as `--root`.
- **Mandatory authentication.** `--token-file` or `--profiles` is required. No token is accepted on argv and none is written to logs. Request logs show the client address, the authenticated profile name (`-` before authentication), the request line, and the status; they never include headers, bodies, or session ids.
- **Token file.** Must be a regular file, owner-only on POSIX (`chmod 600`), one line of at least 32 ASCII characters without spaces. The bridge applies the same check to its `--token-file`.
- **Loopback bind by default.** `--host` takes an IP address or `localhost`; any non-loopback address also needs `--allow-non-loopback`.
- **Host allow-list (DNS rebinding).** Only `127.0.0.1:<port>`, `localhost:<port>`, and `[::1]:<port>` (or the bound `address:port`) are accepted; add others with `--allowed-host` (repeatable, exact match).
- **Origin.** A request carrying an `Origin` header is refused unless that origin was passed with `--allowed-origin`. There is no CORS: browsers are not supported clients.
- **`cartable_verify_grants` over HTTP.** A client-supplied `allowed_signers` path is refused with `client_path_refused`; the server uses its own `--allowed-signers` file. A `base` starting with `-` or containing whitespace is refused.
- **Serialised tool calls.** All tool calls run under one process-wide lock, so two clients never interleave writes to the same card file. File locks extend this to the CLI and stdio servers on the same checkout (POSIX only).
- **Limits:**

| Flag | Default | Effect |
| --- | --- | --- |
| `--max-body-bytes` | `1048576` | Larger bodies get 413 |
| `--max-connections` | `128` | Extra connections are closed at once, before authentication |
| `--max-concurrency` | `8` | Extra authenticated POST requests being processed at the same time get 503 with `Retry-After`. A DELETE only ends a session and does not wait for a slot |
| `--max-sessions` | `64` | `initialize` beyond this ends the least recently used session of the profile holding the most; that client gets 404 and initializes again |
| `--session-ttl` | `3600` | Idle seconds before a session expires |
| `--request-timeout` | `30` | Seconds allowed for each socket read, and for an idle connection |

## Remote private access

Do not expose the server to the public internet.

**Option A (recommended): SSH tunnel.** Keep the server on loopback and forward the port:

```bash
ssh -N -L 8765:127.0.0.1:8765 user@server
```

Clients then use `http://127.0.0.1:8765/mcp` as if the server were local.

**Option B: TLS terminator you control**, only on a private network or VPN. Run Caddy, nginx, or similar on the same host, terminating TLS and forwarding to `127.0.0.1:8765`. Keep the server on loopback and accept the external host name:

```bash
cartable-mcp-http --root /path/to/project --profiles ~/.config/cartable/profiles.json \
  --allow-mutations --allowed-roles worker,verifier \
  --allowed-host cartable.example.internal
```

The `--allowed-host` value must match exactly the `Host` header that reaches the server, including the port when it is not the scheme default (for example `cartable.example.internal:8443`). Check whether your terminator forwards the original `Host` or rewrites it to the upstream address.

The bridge refuses plain `http://` to a non-loopback host and verifies certificates for `https://` with the system trust store.

## Git limits

- The server does not commit, push, or pull. Card writes land in the working tree of the pinned root.
- Clients of one server see each other's writes immediately (one process, one disk). Coordination with other clones still goes through git.
- `cartable_verify_grants` runs local git read-only and needs the full history in the pinned root.
- Edits made outside the server, for example by an agent editing card files directly, are not covered by the tool lock.

## Trust model

- A bearer token carries the profile's full rights: anyone holding it can act as that profile.
- The server enforces rules on the MCP surface only, not on the filesystem. As in [docs/mcp.md](mcp.md), if an agent can also edit `cartable/cards/*.md` directly, run `cartable verify-grants --allowed-signers <out-of-repo-file>` in CI (or use a level-1 board with separate accounts).
- There is no grant tool and no `human` role over HTTP either. Humans still grant on the CLI.
- TLS and network exposure are the operator's responsibility.
- To rotate a token, replace the token file (or the digest in the profiles file) and restart the server. Existing sessions do not survive the restart.
