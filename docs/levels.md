# Levels

Each level adds one capability to the same contract. Move up when you feel the specific pain a level solves, not before — and skip levels you don't need. In particular, **Level 3 (Memory)** works on its own if you only want clean, portable, governed memory across assistants without running a multi-agent workflow. Every tool named here can be replaced by an equivalent one: what matters is the role it plays.

## One card through the four levels

```mermaid
sequenceDiagram
    autonumber
    actor Human
    participant Card as Card (level 0 file or level 1 board)
    participant Queue as Queue (level 2)
    participant Planner
    participant Worker as Worker (own branch)
    participant Verifier
    participant Vault as Vault (level 3)

    Human->>Card: outcome, scope, acceptance, permissions
    Card->>Queue: ready: dispatch
    Queue->>Planner: read-only brief
    Planner-->>Card: receipt: plan, risks, checks, named worker
    loop until a verifier passes the commit
        Queue->>Worker: brief from the card only
        Worker-->>Card: receipt: commit, checks run, limits
        Queue->>Verifier: the card and the commit, not the worker's conversation
        alt a check fails
            Verifier-->>Card: receipt: verified=failed, evidence
        else every check passes
            Verifier-->>Card: receipt: verified=yes
        end
    end
    Human-->>Card: GO merge + exact commit
    Card->>Vault: significant? one journal entry, memory: written
    Card-->>Human: done
```

At level 0 the queue is you, or your orchestrator thread, and the vault can be a `decisions.md` file. Each step still leaves a receipt on the card.

## Level 0 — Files

**Adds:** cards, receipts and decisions written next to the code.

**Layout:** the [`cartable/`](../cartable/) folder.

```text
cartable/
  cards/
    _template.md
    0001-short-slug.md      ← one file per card, status in the frontmatter
  memory/
    decisions.md            ← dated decisions that outlive cards
```

**Why it works:** every harness can read and write files. Git gives you history, diffs and blame on the state of the work for free, and a card travels with the branch that implements it.

**Limits:** the human has to open files to see what is going on. Two agents working in parallel can conflict on the same card ([Several humans, one repository](contract.md#9-several-humans-one-repository)). Nothing tells a worker when it may start.

**Move up when:** you run more than a couple of cards at once, or someone other than you needs to follow the work.

## Level 1 — Board

**Adds:** one shared view for humans: what is in progress, what is blocked, what waits for a decision, what was proved.

**What we use:** [Vikunja](https://vikunja.io), self-hosted. The card description holds the contract, comments hold the receipts, and columns hold the state. The contract does not change when the board does.

**Rules:**

- The board is where humans look. Agents write receipts there as comments; they don't use it as their work queue.
- A permission is granted by a human on the board, in a form an agent can match exactly. Our convention is a fixed comment marker naming the grant and the commit or item it covers; the board itself does not enforce this convention.
- Agents access the board through a single bounded command or MCP server, never with raw credentials in the prompt.

In practice: [Vikunja](vikunja.md).
**Alternative:** [GitHub Projects](github-projects.md).

**Move up when:** you want several agents working in parallel with dependencies between them (plan before work, work before verification), without driving each one by hand.

## Level 2 — Queue

**Adds:** execution order. A planner task, then a worker task that depends on it, then verification. Workers claim tasks, run in isolated branches and workspaces, and report back.

**What we use:** the Kanban of [Hermes Agent](https://github.com/NousResearch/hermes-agent), on a dedicated machine. One long-running service picks up tasks as they become ready, so work keeps going when nobody has a terminal open.

**Rules:**

- Board and queue have different readers. Humans read the board; agents run from the queue. Status flows back to the board as receipts.
- The planner's verdict decides which worker gets the task. An automatic suggestion may come first; it never counts as a verdict.
- Watching progress should not cost model calls. A plain script watches the queue and wakes the orchestrator only when something needs it: a blocked task, a finished worker, a final verdict.

In practice: [docs/hermes.md](hermes.md).

**Move up when:** decisions and lessons start getting lost between cards, or a new agent keeps asking questions that were already settled months ago.

## Level 3 — Memory (Second Brain)

**Adds:** a human-first Second Brain and governed portable memory that outlive sessions and cards — your notes, readings, working context, reusable methods, project decisions and direction, usable by any assistant without vendor lock-in.

**What we use:** an Obsidian vault, written through [Optimike Obsidian MCP](https://github.com/optimikelabs/optimike-obsidian-mcp). Its writes follow a `plan → apply → status` lifecycle and fail closed when the result cannot be reconciled, which is what you want when an agent edits the notes you rely on. [Kairélys](https://github.com/optimikelabs/kairelys) can hold tasks inside the vault for those who want levels 1 and 2 there too.

**Rules:**

- Memory receives durable context, decisions and recaps, with a link to the card when one exists. It is not a task log and not a raw chat dump.
- Whether agents may write to memory is a project rule. Many setups keep writes for humans: the agent proposes the entry, a human approves or adds it.
- Never let an agent auto-write to memory from untrusted inputs (emails, web pages, third-party issues). Agents read often and write rarely, behind a review or fail-closed write gate.
- When a card closes, either write to memory or record `memory: "not needed: <reason>"` (see the [contract](contract.md#6-long-term-memory)).

In practice: [docs/obsidian.md](obsidian.md) (including how to start with the vault alone, without code, a board or a queue).

## Choosing

| If your pain is… | Start with |
| --- | --- |
| "I want one clean memory across assistants, without lock-in or auto-memory noise." | Level 3 alone (Vault) |
| "Each new session starts from scratch." | Level 0 |
| "I don't know where things stand." | Level 1 |
| "I spend my time relaying between agents." | Level 2 |
| "We keep re-deciding the same things." | Level 0 + Level 3 |
