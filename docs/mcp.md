# Cartable MCP server (`cartable-mcp`)

`cartable-mcp` exposes the level-0 Cartable contract over **stdio JSON-RPC 2.0 (MCP)** with **zero external dependencies** (Python 3.10+ standard library only). Any MCP client — Claude Code, Codex, Cursor, T3 Code, Hermes, OpenCode — gets the exact same card, receipt, and lint rules as the `cartable` CLI, without shell scripting.

## Install

```bash
pip install "git+https://github.com/iamsupersocks/cartable.git#subdirectory=cli"
# or from a local clone: pip install ./cli
cartable-mcp --help
```

Or run directly from a clone without installing:

```bash
PYTHONPATH=/path/to/cartable/cli python3 -m cartable_cli.mcp_server --root /path/to/project --allow-mutations
```

### Shared server over HTTP

To let several clients share one running backend by URL, use `cartable-mcp-http` (Streamable HTTP, same tool rules, mandatory bearer-token authentication, loopback by default). Stdio-only clients reach it through the `cartable-mcp-proxy` bridge. See [docs/mcp-http.md](mcp-http.md).

## Security model (enforced in code)

- **Read-only by default.** Without `--allow-mutations`, `tools/list` exposes only the read-only tools (`cartable_list`, `cartable_show`, `cartable_check`, `cartable_next`, `cartable_explain`, `cartable_stats`, `cartable_verify_grants`, `cartable_receipt_lookup`, `cartable_receipt_export`) and every mutating tool fails closed with `mutation_disabled`.
- **No `cartable_grant` tool.** Permissions come from a human on the CLI (`cartable grant …`) or on the board — an agent can inspect permissions through `cartable_show`, never grant them to itself.
- **No `human` role over MCP.** `cartable_receipt` and `cartable_status` accept only `planner`, `worker`, `verifier`, and `orchestrator`.
- **Optional role scoping.** Pass `--allowed-roles worker` for a worker profile or `--allowed-roles verifier` for a verifier profile. Orchestrator-only card management tools (`cartable_init`, `cartable_open`, `cartable_update`, `cartable_claim`, `cartable_release`) are both hidden from `tools/list` and refused at call time when `orchestrator` is not enabled.
- **Pinned `--root`.** When `--root /path/to/project` is passed at startup, per-call `root` overrides are refused so a tool call cannot name another project. This server follows symbolic links found inside `cartable/`, so point it at a checkout you trust. `cartable-mcp-http` refuses links that leave the root.
- **Optimistic locking (`expect_revision` / `--require-expect-revision`).** Every card read (`cartable_list`, `cartable_show`) and card write (`cartable_open`, `cartable_update`, `cartable_receipt`, `cartable_status`, `cartable_claim`, `cartable_release`) returns the card's current SHA-256 `revision`. Passing `expect_revision` on any existing-card mutation checks the on-disk revision under a per-card lock and refuses stale writes with `revision_stale` (`details.expected_revision`, `details.current_revision`) without writing. Pass `--require-expect-revision` at startup to require `expect_revision` on every mutation of an existing card (`expect_revision_required` when omitted).
- **Boundary note:** `cartable-mcp` enforces these rules on the MCP surface, not on direct shell or file-editing tools. If an agent can also edit `cartable/cards/*.md` directly on disk, run `cartable verify-grants --allowed-signers <out-of-repo-file>` in CI (or use a level-1 board with separate accounts) so unsigned or rogue-signed permission edits, revoked-grant merge replays, post-grant `Outcome`/`Scope`/`Rollback` edits, and `approvers.md` tampering fail closed.

## Tools

| Tool | Mode | Purpose |
| --- | --- | --- |
| `cartable_list` | read-only | List cards (`id`, `revision`, `status`, `owner`, `title`, `path`), optional `status` filter |
| `cartable_show` | read-only | Structured card summary, permissions, last receipt, `revision` (SHA-256 of the card text, after CRLF and CR become LF), and optional full `body` |
| `cartable_check` | read-only | Lint one card or all cards (`ok`, `findings` with `path`, `line`, `message`, optional `strict_session`; `warnings`, only when a card was closed by the session that did the work) |
| `cartable_next` | read-only | Next step for one card. Same object as `cartable_explain`. Does not run the step. |
| `cartable_explain` | read-only | Same ordered object as `cartable_next`: `id`, `status`, `reason`, `owner_role`, `next`, `limitations`, `evidence`. No prose, names, or paths. |
| `cartable_stats` | read-only | Field-report counts from `cartable/cards/` (counts only by default; optional `by_worker` scorecard). `evidence_accepted` is QA chronology and bindings, not delivery, memory, or sessions. |
| `cartable_verify_grants` | read-only | Check cryptographic git signatures on grants, human receipts, post-grant contract edits, and `approvers.md` |
| `cartable_receipt_lookup` | read-only | Report whether an `idempotency_key` is recorded on one card: `status` is `recorded`, `not_recorded`, or `uncertain` (never a success), plus the current `revision`. Does not write. |
| `cartable_receipt_export` | read-only | Shareable receipt results with closed values only (role, state keys, state values, `state_ok`, counts). No card id, title, path, date, names, sessions, candidates, keys, or free text. |
| `cartable_init` | mutation (orchestrator) | Create `cartable/cards/_template.md` and `cartable/memory/decisions.md` if missing |
| `cartable_open` | mutation (orchestrator) | Open a new `draft` card with `title`, optional `outcome` and `prefix`; returns `revision` |
| `cartable_update` | mutation (orchestrator) | Update non-permission fields and sections (`title`, `repo`, `base`, `budget`, `memory`, `roles`, `outcome`, `scope`, `acceptance`, `context`, `rollback`, `decision`, `evidence`, `delivery`) with optional `expect_revision`; returns `revision`. A `delivery` object checks each allowed key and its exact value; a comma inside a value does not become another field. |
| `cartable_receipt` | mutation | Append a contract section-5 receipt (`planner`, `worker`, `verifier`, `orchestrator`, optional `session`, `pin_contract`, and optional `merged`). Optional `idempotency_key` and `expect_revision` make retries safe; the result adds `outcome` (`written` or `replayed`) and `revision`. |
| `cartable_status` | mutation | Move a card's state with optional `expect_revision`; returns `revision` (`done` requires `orchestrator`, the shared evidence decision, no session id shared by the worker and the verifier, and valid `memory`; `warning` in the result when the orchestrator receipt after the work has the worker's session, or the same `Who` without both session ids) |
| `cartable_claim` | mutation (orchestrator) | Claim ownership of a card (`ready → in_progress`) with optional `expect_revision`; returns `revision` |
| `cartable_release` | mutation (orchestrator) | Release ownership of a card with optional `expect_revision`; returns `revision` |

## Safe receipt retries

`cartable_receipt` and `cartable receipt` share one implementation, so a retry may cross surfaces: a receipt written by the CLI replays over MCP and the other way round.

- `idempotency_key`: a key you choose before the first attempt and keep stable for that card. An identical retry returns the recorded receipt with `outcome: "replayed"` and writes nothing, even on another day or after other receipts were added. The same key with a different request fails with `idempotency_conflict` and writes nothing. The request is compared after its text is cleaned as it is for the card: whitespace is collapsed, `###`, `<!--` and `-->` are removed, omitted state keys count as `unknown`, and a string state equals the same object state. The date is not compared.
- `expect_revision`: the `revision` from `cartable_show`, `cartable_receipt_lookup`, or a previous `cartable_receipt`. A new write fails with `revision_stale` if the card changed. A replay is not affected.
- Refusals are tool errors (`isError: true`) whose `error` is `idempotency_conflict`, `revision_stale`, `idempotency_uncertain` (the card record is ambiguous for keys), or `outcome_unknown` (the write raised an error; this is not a success, so call `cartable_receipt_lookup` before retrying with the same key).
- Mutation gating, role scoping, and the `human` refusal apply before any key lookup, so a key does not widen what a server may write.

Example with fictional values, after a lost reply:

```json
{"name": "cartable_receipt_lookup", "arguments": {"card_id": "0001", "idempotency_key": "lane-b:card-0001:worker:attempt-1"}}
```

returns `{"status": "recorded", "role": "worker", …}`. Sending the original `cartable_receipt` call again returns `"outcome": "replayed"`.

Limits: the guarantee covers one checkout and the tools in this package. Two clones can each record the same key before a merge. Direct edits by other programs and effects outside the card (a merge, a deploy, a message) are not covered. Platforms without POSIX file locks refuse keyed or revision-checked calls.

## Client configuration

### Standard MCP JSON (Claude Code, Cursor, T3 Code, OpenCode, Hermes)

Read-only (safe default for planners or observers):

```json
{
  "mcpServers": {
    "cartable": {
      "command": "cartable-mcp",
      "args": ["--root", "/path/to/your/project"]
    }
  }
}
```

With card mutations enabled (orchestrator, worker, or verifier):

```json
{
  "mcpServers": {
    "cartable": {
      "command": "cartable-mcp",
      "args": ["--root", "/path/to/your/project", "--allow-mutations"]
    }
  }
}
```

Scoped to a single role (for example, a worker profile that can only append worker receipts and escalate to `human_review`/`blocked`):

```json
{
  "mcpServers": {
    "cartable-worker": {
      "command": "cartable-mcp",
      "args": [
        "--root", "/path/to/your/project",
        "--allow-mutations",
        "--allowed-roles", "worker"
      ]
    }
  }
}
```

### Codex CLI (`~/.codex/config.toml`)

```toml
[mcp_servers.cartable]
command = "cartable-mcp"
args = ["--root", "/path/to/your/project", "--allow-mutations"]
```

### Humans still grant on the CLI

When a verifier passes commit `8c41d07`, the human records the grant outside MCP:

```bash
cartable grant 0001 merge=8c41d07
```

Then the orchestrator checks `cartable_show`, merges that exact commit, sets the `memory` line via `cartable_update(card_id="0001", memory="written: ../memory/decisions.md")`, and closes the card with `cartable_status(card_id="0001", state="done", as_role="orchestrator")`. No direct write access to `cartable/cards/` is required.
