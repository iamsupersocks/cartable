# Cartable

**What your agents carry from one session to the next, whatever the harness.**

A simple base for a small multi-agent factory: one card per unit of work, a planner, isolated workers, an independent verifier and a human who grants. Files first, a board, a queue and a vault when you need them.

![Cartable as a workbench: a tray of cards, a rack of states, a gantry with three different tool heads on identical sockets, a dial gauge, a key switch and a drawer cabinet](docs/img/bench.svg)

Each part of the bench is one piece of Cartable: see [the picture, part by part](#the-picture-part-by-part).

> This repository was previously `planka-hermes-kanban`. The earlier material is kept in [`legacy/`](legacy/).

## Why

Claude Code, Codex, Cursor, Devin, an open-weight model in a loop: every agent harness competes on what happens *inside* a session. None of them owns what happens *between* sessions and *between* agents:

- the state of the work lives in a conversation that gets compacted, closed or replaced;
- the agent that wrote the change is often the one asked whether it works;
- "done" means the model stopped talking, not that someone checked the result;
- a permission given once is either forgotten or quietly stretched to cover the next action.

Cartable is the layer that sits outside the harness and fixes those four things. It is a **contract first**. Tools come second, and every tool is optional.

The test is simple: stop an agent halfway through a task and give the task to a different harness. If the new one can resume from what is written down, without the old conversation, you have a cartable. If it can't, the state of your project lives in a chat window. The longer argument is in [MANIFESTO.md](MANIFESTO.md).

## Twenty weeks of real work

We run our own work this way. From July to December 2026, one person's board went through 2,288 cards across 27 products and projects, with eleven worker configurations and five planner configurations from eight model families.

![Field report: 2,288 contracts, 160 cards refused by the verifier, and what it caught](docs/img/field-report.svg)

- **1 card in 11 that reached the verifier was refused at least once** (160 of 1,757). By approximate keyword tags, 92 of those would have broken a production path and 35 touched security or privacy.
- **40 were refused while the worker's own tests were green.** A check that only reran those tests would have passed them.
- **131 of the 160 were fixed and closed**, often by a different model, starting from the card rather than from a conversation.
- **388 of 391 human grants** name the exact commit or item they cover.

Method, limits and raw counts: [docs/field-report.md](docs/field-report.md). Counts only; no titles, projects or text left the board.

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

## Four levels, one contract

You don't need a server to start. Each level adds one capability and can be replaced by an equivalent tool.

| Level | Adds | What we use | Swap for |
| --- | --- | --- | --- |
| 0. Files | Cards and receipts in the repository | Markdown in [`cartable/`](cartable/) | Any folder versioned with the code |
| 1. Board | A shared view for humans | Vikunja (self-hosted) or GitHub Projects | Any board with an API |
| 2. Queue | Execution order, dependencies, isolated workers | The Kanban of [Hermes Agent](https://github.com/NousResearch/hermes-agent) | Any task queue agents can claim from |
| 3. Memory | Decisions and project history that outlive cards | Obsidian, through [Optimike Obsidian MCP](https://github.com/optimikelabs/optimike-obsidian-mcp) | Any notes system with governed writes |

Details, costs and when to move up a level: [docs/levels.md](docs/levels.md). How we run each level in practice:

- [Vikunja board](docs/vikunja.md): layout, agent account, grants an agent can match.
- [GitHub Projects board](docs/github-projects.md): issue contracts, Project status field, receipts, grants, and a two-agent verification procedure.
- [Queue with planner and isolated workers](docs/hermes.md), with an [example worker configuration](examples/workers.example.yaml).
- [Obsidian memory](docs/obsidian.md): bridging repositories to project notes, closing the loop when a card closes, governed agent access.

Two more pieces apply at every level:

- [Agent Skill](skill/cartable/SKILL.md): the procedure as a portable skill, for harnesses that load skills.
- [Instruction guard](docs/instruction-guard.md): in a shared repository, check who changed `AGENTS.md`, `CLAUDE.md` and similar files before your agents obey them.

## The picture, part by part

| On the bench | In Cartable |
| --- | --- |
| The lit card on the carriage | **The card**: outcome, scope, acceptance, permissions, receipts. The only thing that moves through the machine. |
| The tray of index cards | **Level 0, files**: cards as Markdown in your repository. |
| The rack with seven slots | **Level 1, board**: one slot per state, from draft to done. Where humans look. |
| The rail and the gantry | **Level 2, queue**: planner, then worker, then verifier, in order, each in its own workspace. |
| Three different heads on identical sockets | **Any harness**: Claude Code, Codex, Cursor, an open-weight model. Different tools, the same mount: the card. |
| The dial gauge on its own post | **The verifier**: measures the result against the acceptance, independently of the head that made it. |
| The key switch | **The human grant**: merge, deploy or publish, one line, bound to an exact commit. |
| The drawer cabinet | **Level 3, memory**: decisions and project history that outlive cards. |

## Start in five minutes (level 0)

1. Copy the [`cartable/`](cartable/) folder to the root of your repository.
2. Add the section from [`adapters/AGENTS.md`](adapters/AGENTS.md) to your repository's `AGENTS.md`.
3. For harnesses that don't read `AGENTS.md`, use the matching file in [`adapters/`](adapters/).
4. Write your next task as a card from [`cartable/cards/_template.md`](cartable/cards/_template.md) and hand it to any agent.

Every harness gets the same instructions, eight rules long.

Optional: the [`cartable` command](cli/) (`pip install ./cli`, Python 3.10+, no dependencies) creates cards, appends receipts and grants, and refuses `done` without a verifier receipt after the last worker receipt. `cartable check` lints the cards in CI.

## Isn't this a lot of ceremony?

More than "ask the agent and merge". Here is what it costs and what it bought us.

**The cost.** A card is about ten lines, written once. A verifier is one more agent pass, on another provider when you can. A grant is one line. Trivial changes skip the card entirely: one file, nothing beyond the request, easy to revert, obvious check (see the [skill](skill/cartable/SKILL.md)). The [`cartable` command](cli/) and the queue write the receipts, so nobody types them by hand.

**What it bought.** One card in eleven that reached the verifier was refused, and most refusals were the expensive kind: production, security, a missing guard. A quarter of the cards still went from contract to done in under 1.4 hours.

The ceremony is the part that lets you change model, harness or machine on Monday without losing Friday's work. If it doesn't pay for itself on your project, stay at level 0, or don't use it.

## Run it in T3 Code

[T3 Code](https://github.com/pingdotgg/t3code) runs Claude Code, Codex, OpenCode, Grok Build and other agents side by side in one window. Cartable gives them one contract: orchestrator in your main thread, planner and verifier on other providers, workers in their own worktrees, and the card as the only state. [docs/t3-code.md](docs/t3-code.md) walks one card through it end to end.

Nothing here depends on T3 Code. The same card runs from a terminal, another GUI or a board.

## Contribute

Cartable gets better with every harness, board and field report it meets. Good first contributions:

- an **adapter** for a harness or a board we don't cover yet;
- **your own field report**: run some work through the contract and publish the counts, method and limits;
- a **card for the demo that today's models get wrong**: the [first](demo/2026-12-05/) and [second](demo/2026-12-06/) runs were passed by every configuration, controls included;
- an item from the [roadmap](docs/roadmap.md): `cartable stats`, a GitHub Action, an MCP server.

Read [CONTRIBUTING.md](CONTRIBUTING.md). We run this repository with its own contract.

## Status

The contract and levels 1 to 3 run one person's daily work across several harnesses and models; the [field report](docs/field-report.md) gives the numbers. This repository is the portable version of that setup. The first run of the controlled comparison, [one card, three harnesses](demo/2026-12-05/), is published: a worker stopped on one harness and a different model on another harness finished from the card alone. On that easy card every configuration passed, controls included. A [second run](demo/2026-12-06/) tried two harder cards on plain controls first, a worker with no card and no verifier: all six runs met every hidden check, so the full matrix was not run. On these two closed, well-specified tasks, today's models met the hidden acceptance without the contract, though four of the six solutions would not start on a database that already held a duplicate, which the acceptance did not test. The verification claim rests on the field report until real refused cards are replayed.

## What Cartable is not

- Not a new harness, agent framework or SaaS.
- Not a replacement for issues and pull requests. A card can point to them; it holds the contract and the receipts around them.
- Not a model router. Which model does the work is a decision recorded on the card, not made by Cartable.

## Related projects

- [Optimike Obsidian MCP](https://github.com/optimikelabs/optimike-obsidian-mcp): governed read and write access to an Obsidian vault, used here for level 3.
- [Kairélys](https://github.com/optimikelabs/kairelys): task management for humans and agents inside Obsidian. A possible level 1–2 backend for people who want everything in the vault.

## License

MIT. See [LICENSE](LICENSE).
