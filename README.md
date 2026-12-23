<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/supersocks/dark.svg">
  <img src=".github/supersocks/light.svg" alt="Cartable in ASCII, with two straps and a red clasp" width="420">
</picture>

# Cartable

**What your agents carry from one session to the next, whatever the harness.**

*French for **schoolbag** (`/kaʁ.tabl/`): your notebook, homework and rules travel in your bag — not inside one teacher's classroom.*

<p>
  <a href="https://github.com/iamsupersocks/cartable/actions/workflows/ci.yml"><img src="https://github.com/iamsupersocks/cartable/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-2ea043?style=flat-square" alt="License: MIT"></a>
  <a href="cli/pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square" alt="Python 3.10+"></a>
  <a href="cli/"><img src="https://img.shields.io/badge/Runtime_Deps-Zero-24292f?style=flat-square" alt="Zero runtime dependencies"></a>
  <a href="#star-history"><img src="https://img.shields.io/github/stars/iamsupersocks/cartable?style=flat-square&amp;color=bd543f" alt="GitHub stars · view Cartable’s star history"></a>
</p>

<p><strong><a href="#quick-start">Open your first card →</a></strong></p>

<p>
  <a href="docs/contract.md">Contract</a> ·
  <a href="docs/mcp.md">MCP Server</a> ·
  <a href="docs/obsidian.md">Obsidian Memory</a> ·
  <a href="#ai-factory-twenty-weeks-of-real-work">Field Report</a> ·
  <a href="#trust-boundaries">Trust Boundaries</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/img/architecture-light.svg">
  <img alt="Cartable architecture: interchangeable AI assistants and coding agents on top, the plain-Markdown Cartable contract in the middle (cards with Plan/Build/Verify/Human GO and optional board/queue, alongside a direct standalone vault path), and governed local memory in Obsidian at the bottom." src="docs/img/architecture-light.svg">
</picture>

<table>
<tr><td><b>Work survives the session</b></td><td>Each task lives in a plain Markdown card (<code>AGENTS.md</code>, Agent Skills, <a href="docs/mcp.md"><code>cartable-mcp</code></a>). Stop an agent halfway through on one harness and resume on another without the old chat.</td></tr>
<tr><td><b>Independent verification</b></td><td>The agent that wrote the change never approves it. A separate verifier checks the actual artifacts against the acceptance criteria and can refuse.</td></tr>
<tr><td><b>Verifiable human permissions</b></td><td><code>implement</code>, <code>push</code>, <code>merge</code>, <code>deploy</code> and <code>publish</code> are explicit grants, bound to an exact commit SHA, and verifiable with cryptographic git signatures (<code>cartable verify-grants</code>).</td></tr>
<tr><td><b>Governed local memory</b></td><td>Keep durable context and project decisions in plain local Markdown (such as Obsidian) outside any vendor's chat — agents read freely and never silently rewrite your notes (<a href="docs/obsidian.md">guide</a>).</td></tr>
<tr><td><b>Solo or multi-human over git</b></td><td>Zero-dependency Python 3.10+ CLI and MCP server, optional id prefixes (<code>a-0001</code>), <code>cartable claim</code>/<code>release</code> with git push as referee, and <code>cartable/approvers.md</code>.</td></tr>
</table>

> This repository was previously `planka-hermes-kanban`. The earlier material is kept in [`legacy/`](legacy/).

---

## Quick Start

```bash
pip install "git+https://github.com/iamsupersocks/cartable.git#subdirectory=cli"
# or from a local clone: pip install ./cli   (Python 3.10+, zero runtime deps)
cartable init              # creates cartable/cards/_template.md and cartable/memory/decisions.md
cartable open --title "Rate limit login" \
  --outcome "POST /login returns 429 on the sixth attempt from one client within a minute."
```

Add the eight rules from [`adapters/AGENTS.md`](adapters/AGENTS.md) to your repository's `AGENTS.md` (or use [`adapters/`](adapters/) for harnesses that read another file). To expose cards directly to Claude Code, Codex, Cursor, T3 Code or Hermes without shell glue, add `cartable-mcp` ([docs/mcp.md](docs/mcp.md)):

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

Want to use only the portable local Markdown vault without coding cards, a board or a queue? Start directly at [docs/obsidian.md](docs/obsidian.md).

---

## Why

Claude Code, Codex, Cursor, Devin, an open-weight model in a loop: every agent harness competes on what happens *inside* a session. None of them owns what happens *between* sessions and *between* agents:

- the state of the work lives in a conversation that gets compacted, closed or replaced;
- the agent that wrote the change is often the one asked whether it works;
- "done" means the model stopped talking, not that someone checked the result;
- a permission given once is either forgotten or quietly stretched to cover the next action;
- personal and project memory stays trapped in one vendor's app, or fills up silently with noisy guesses scraped from unread mail and raw chats.

Cartable is the layer that sits outside the harness and fixes those five things. It is a **contract first**. Tools come second, and every tool is optional.

The test is simple: stop an agent halfway through a task and give the task to a different harness. If the new one can resume from what is written down, without the old conversation, you have a cartable. If it can't, the state of your project lives in a chat window. The longer argument is in [MANIFESTO.md](MANIFESTO.md).

### Keeping memory out of the noise

Cartable separates three scopes so heavy agent activity never floods long-term notes:

1. **Personal vault / Second Brain** (knowledge, readings, methods, working rules) — curated by you, read freely by any AI, never auto-filled from unread mail or web browsing.
2. **Per-project memory** (a project note or `cartable/memory/decisions.md`) — intent, dated decisions with their reason, lasting risks and the next action.
3. **Live execution cards** (`cartable/cards/*.md`) — short-lived work moving across tools and agents, never copied wholesale into long-term notes.

---

## Trust boundaries

Plain Markdown files alone protect against **ambiguity and accidental scope creep**, not against an agent that has filesystem write access to the same repository. Cartable does not pretend otherwise; when you need tamper-evident enforcement, three concrete guards are built in:

- **Signed human grants at level 0 (`cartable verify-grants`).** Checks that every git commit (and working-tree edit) introducing a permission grant, re-introducing a revoked grant in a merge, appending a `### Receipt — human` block, modifying `Outcome`/`Scope`/`Rollback` under an active grant, or changing `cartable/approvers.md` is cryptographically signed by a trusted key in an out-of-repo SSH `allowed_signers` file (or GPG keyring). Spoofed git authors, duplicate frontmatter keys, unsigned edits and rogue keys fail closed. See [cli/README.md](cli/README.md#verify-grants).
- **Scoped MCP server (`cartable-mcp`).** Read-only by default (`--allow-mutations` required for writes), `--root` pinning, optional `--allowed-roles worker|verifier` with matching `tools/list` filtering, full card updates without direct disk edits (`cartable_update`), and no `cartable_grant` tool or `role="human"` over MCP. See [docs/mcp.md](docs/mcp.md).
- **Instruction file guard (`scripts/instruction_guard.py`).** In shared repositories, checks which GitHub account actually pushed or merged changes to `AGENTS.md`, `CLAUDE.md` and `.cursor/rules/` before your agents obey them. See [docs/instruction-guard.md](docs/instruction-guard.md).

At level 1, permissions move off-repo to a board with separate human and agent accounts ([docs/vikunja.md](docs/vikunja.md)).

---

## AI Factory: twenty weeks of real work

We run our own work this way. From July to December 2026, one person's board went through 2,288 cards across 27 products and projects, with eleven worker configurations and five planner configurations from eight model families.

![Cartable AI Factory — 20 weeks in production: 2,288 contracts, 160 cards refused by the verifier, and what it caught](docs/img/field-report-ai-factory.png)

- **1 card in 11 that reached the verifier was refused at least once** (160 of 1,757). By approximate keyword tags, 92 of those would have broken a production path and 35 touched security or privacy.
- **40 were refused while the worker's own tests were green.** A check that only reran those tests would have passed them.
- **131 of the 160 were fixed and closed**, often by a different model, starting from the card rather than from a conversation.
- **388 of 391 human grants** name the exact commit or item they cover.

This is one operator's board without a control group, not a formal benchmark — see [docs/field-report.md](docs/field-report.md) for the exact method, limits and raw counts (and why our first two synthetic demos did not yet demonstrate a refusal).

---

## The contract on one screen

Every unit of work is a **card**: a Markdown file, or a card on a board. The card is what an agent reads to start and where it reports.

| Part | What it holds |
| --- | --- |
| Outcome | The observable result, in one or two sentences. |
| Scope | What is in, what is explicitly out. |
| Acceptance | The checks that prove the outcome, proportionate to the risk. |
| Permissions | Separate grants, given by a human: implement, push a branch, merge, deploy, publish. |
| Status | Where the card stands: draft, ready, in progress, review, waiting for a human, blocked, done. |
| Roles *(recommended)* | Who plans, who executes, who verifies. |
| Receipts | Appended as work happens: what each role actually did, with evidence. |

Three rules make it work:

1. **The card, not the chat, is the source of truth.** A new instruction goes into the card before it goes into the work.
2. **The one who does is not the one who approves.** Planning, execution and verification are separate mandates. A worker never marks its own card done.
3. **Done means verified.** Receipts keep *implemented*, *verified*, *published* and *deployed* apart. A measurement that was not taken is reported as unknown, never as zero.

The full specification is in [docs/contract.md](docs/contract.md).

---

## Four levels, one contract

You don't need a server to start, and the levels are not a staircase you must climb in order. Each level adds one capability and can be replaced by an equivalent tool — or used on its own (for example, starting directly at **Level 3** for a governed local Markdown vault without a board or queue).

| Level | Adds | What we use | Swap for |
| --- | --- | --- | --- |
| 0. Files | Cards, receipts and verifiable grants in the repository | Markdown in [`cartable/`](cartable/) + [`cartable-mcp`](docs/mcp.md) | Any folder versioned with the code |
| 1. Board | A shared view for humans | Vikunja (self-hosted) or [GitHub Projects](docs/github-projects.md) | Any board with an API |
| 2. Queue | Execution order, dependencies, isolated workers | The Kanban of [Hermes Agent](https://github.com/NousResearch/hermes-agent) | Any task queue agents can claim from |
| 3. Memory | Governed Second Brain, project decisions and history | Obsidian, through [Optimike Obsidian MCP](https://github.com/optimikelabs/optimike-obsidian-mcp) | Any local Markdown or notes system with governed writes |

Details, costs and when to move up a level: [docs/levels.md](docs/levels.md). In practice:

- [MCP server (`cartable-mcp`)](docs/mcp.md): zero-dependency stdio server for Claude Code, Codex, Cursor, T3 Code and Hermes.
- [Shared MCP server over HTTP (`cartable-mcp-http`)](docs/mcp-http.md): one authenticated backend for several clients or machines, with a stdio bridge (`cartable-mcp-proxy`) for clients that only launch local servers.
- [Vikunja board](docs/vikunja.md): layout, agent account, grants an agent can match.
- [GitHub Projects board](docs/github-projects.md): issue contracts, Project status field, receipts, grants, and a two-agent verification procedure.
- [Queue with planner and isolated workers](docs/hermes.md), with an [example worker configuration](examples/workers.example.yaml).
- [Obsidian memory](docs/obsidian.md): standalone local vault, three-layer split, repo bridges and governed agent access.
- [Agent Skill](skill/cartable/SKILL.md) and [Instruction guard](docs/instruction-guard.md).

---

## Ecosystem & contributions wanted

Every open item below is small and self-contained — see [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/roadmap.md](docs/roadmap.md).

| Surface | Ready | Open for contributions |
| --- | --- | --- |
| **Harnesses** | [`AGENTS.md`](adapters/AGENTS.md), [`CLAUDE.md`](adapters/CLAUDE.md), [Cursor](adapters/cursor/cartable.mdc), [T3 Code](docs/t3-code.md), [Agent Skill](skill/cartable/SKILL.md) | [Gemini CLI (#7)](https://github.com/iamsupersocks/cartable/issues/7), [Windsurf / Cline / Aider / Zed / OpenCode (#8)](https://github.com/iamsupersocks/cartable/issues/8) |
| **CLI, MCP & Security** | [`cartable` CLI](cli/) (`update`, `stats`, `--session`), [`cartable verify-grants`](cli/README.md#verify-grants), [`cartable-mcp`](docs/mcp.md), [GitHub Action](action.yml), [`instruction_guard.py`](docs/instruction-guard.md) | JSON receipt schema, additional CI helpers |
| **Level 1 · Boards** | [Vikunja guide](docs/vikunja.md) | [GitHub Projects (#11)](https://github.com/iamsupersocks/cartable/issues/11), Linear, Plane, Kanboard, Kairélys |
| **Level 2 · Queues** | [Hermes Kanban guide](docs/hermes.md) | Any queue with dependencies and isolated worktrees |
| **Level 3 · Memory** | [Obsidian + Optimike Obsidian MCP](docs/obsidian.md) | Other local-first note systems with governed writes |
| **Field data & demos** | [20-week field report](docs/field-report.md), [Demo 1](demo/2026-12-05/), [Demo 2](demo/2026-12-06/), [Replay protocol](demo/replay-refused-cards.md) | [Share your field report (#12)](https://github.com/iamsupersocks/cartable/issues/12), real refused cards |

---

## Isn't this a lot of ceremony?

More than "ask the agent and merge". Here is what it costs and what it bought us.

**The cost.** A card is about ten lines, written once. A verifier is one more agent pass, on another provider when you can. A grant is one line. Trivial changes skip the card entirely: one file, nothing beyond the request, no real choice to make, easy to revert, obvious check (see [what needs a card](docs/contract.md#8-what-needs-a-card)). The [`cartable` CLI](cli/), [`cartable-mcp`](docs/mcp.md) and the queue write the receipts, so nobody types them by hand.

**What it bought.** One card in eleven that reached the verifier was refused, and most refusals were the expensive kind: production, security, a missing guard. A quarter of the cards still went from contract to done in under 1.4 hours.

The ceremony pays for itself on production or multi-session work where a bad merge hurts. For tiny one-file edits, skip the card.

## Run it in T3 Code

[T3 Code](https://github.com/pingdotgg/t3code) runs Claude Code, Codex, OpenCode, Grok Build and other agents side by side in one window. Cartable gives them one contract: orchestrator in your main thread, planner and verifier on other providers, workers in their own worktrees, and the card as the only state. [docs/t3-code.md](docs/t3-code.md) walks one card through it end to end. Nothing here depends on T3 Code.

## Status

The contract and levels 1 to 3 run one person's daily work across several harnesses and models; the [field report](docs/field-report.md) gives the numbers and their limits. This repository is the portable version of that setup. Level 0 (cards, CLI, `verify-grants`, `cartable-mcp`) is runnable out of the box; levels 1 and 2 are documented patterns rather than turnkey connectors. The verification claim currently rests on the field report until real refused cards are replayed ([protocol](demo/replay-refused-cards.md)).

## What Cartable is not

- Not a new harness, agent framework or SaaS.
- Not a replacement for issues and pull requests. A card can point to them; it holds the contract and the receipts around them.
- Not a model router. Which model does the work is a decision recorded on the card, not made by Cartable.

## Related open-source projects

- [Optimike Obsidian MCP](https://github.com/optimikelabs/optimike-obsidian-mcp): governed read and write access to an Obsidian vault, used here for level 3.
- [Kairélys](https://github.com/optimikelabs/kairelys): task management for humans and agents inside Obsidian. A possible level 1–2 backend for people who want everything in the vault.

## Star history

If Cartable saved you from explaining the same task to a second agent, a ⭐ helps others find it.

<p align="center">
  <a href="https://www.star-history.com/#iamsupersocks/cartable&amp;Date">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=iamsupersocks%2Fcartable&amp;type=Date&amp;theme=dark">
      <img src="https://api.star-history.com/svg?repos=iamsupersocks%2Fcartable&amp;type=Date" alt="Cartable on GitHub: cumulative stars by date. Open the interactive chart on Star History." width="640">
    </picture>
  </a>
</p>

## License

MIT. See [LICENSE](LICENSE).
