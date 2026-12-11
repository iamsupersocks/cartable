# cartable

Level-0 command line for the Cartable contract. It reads and writes Markdown cards under `cartable/cards/` and appends receipts to those files.

Python 3.10 or newer. The package has no runtime dependencies.

## Install

Directly from GitHub (or from a local checkout):

```bash
pip install "git+https://github.com/iamsupersocks/cartable.git#subdirectory=cli"
# or: pip install ./cli
cartable --help
```

## Where cards live

`cartable` looks for a `cartable/` directory in the current working directory and its parents. Pass `--root` to name the project root (the directory that contains `cartable/`). If that path is already a `cartable/` directory (it holds `cards/`), it is used as-is.

`init` creates the folder when it is missing. Outcome, scope, acceptance, rollback, and the `memory` field are written in the card file. The CLI records ids, status, permissions, and receipts, and lints the result.

## Commands

### init

Create `cartable/cards/_template.md` and `cartable/memory/decisions.md` when they are missing. Existing files are left untouched.

```bash
cartable init
```

### open

Create the next `NNNN-slug.md` from the template, with `status: draft` and `id` set. Prints the path of the new card.

```bash
cartable open --title "Rate limit login" --outcome "POST /login returns 429 on the sixth attempt from one client within a minute."
```

An optional prefix gives each person a separate number sequence. The prefix matches `[a-z][a-z0-9]{0,7}`. The id is `<prefix>-NNNN` and the file is `<prefix>-NNNN-<slug>.md`. `--prefix` overrides the environment variable `CARTABLE_ID_PREFIX`. With no prefix, ids stay `0001`, `0002`. `0042` and `a-0042` are different cards.

```bash
cartable open --prefix a --title "Rate limit login"
CARTABLE_ID_PREFIX=b cartable open --title "Separate card"
```

### update

Update non-permission fields and sections of an existing card (`--title`, `--repo`, `--base`, `--budget`, `--memory`, `--role-orchestrator`, `--role-planner`, `--role-worker`, `--role-verifier`, `--outcome`, `--scope`, `--acceptance`, `--context`, `--rollback`, `--decision`, `--evidence`, and `--delivery`). `--decision` appends a dated entry to `## Decisions`. `--evidence` accepts only `strict` (omit it to keep a legacy card). `--delivery` sets `merge`, `deploy`, and `publish` to `required` or `n/a`. Permissions, status, id, and owner stay on their dedicated gated commands.

```bash
cartable update 0001 --repo acme/api --base main@3f2a91c \
  --scope $'In:\n- POST /login\n\nOut:\n- Other routes' \
  --acceptance '- [ ] Sixth attempt returns 429.' \
  --decision "Key the limiter on the trusted proxy address — raw headers are forgeable."
cartable update 0001 --memory "written: ../memory/decisions.md"
cartable update 0001 --evidence strict --delivery merge=n/a,deploy=required,publish=n/a
```

### list

Print `id`, `status`, and title, separated by tabs. `--status` keeps one state.

```bash
cartable list
cartable list --status draft
```

### show

Print a short frontmatter summary and the last receipt. The sample receipt inside the template comment is not a receipt.

```bash
cartable show 0001
```

### receipt

Append a receipt in the format of the contract, section 5. `--role` is `planner`, `worker`, `verifier`, `orchestrator`, or `human`. Pass `--session <id>` to record a session or thread identifier so `status done` and `check` can reject self-verified cards where worker and verifier share the same session. State keys are `implemented`, `verified`, `published`, and `deployed`. Values are `yes`, `no`, `failed`, `unknown`, or `n/a`. Keys omitted from `--state` are written as `unknown`. Optional `merged` is written only when `--state` includes it.

`--base` and `--result` may carry an explicit candidate: `commit:<7-64 hex>` or `artifact:<id>` (`id` is 1 to 64 of `A-Za-z0-9._-`). The legacy form `commit <sha>` still counts. `commit:aaaaaaaZ` is rejected rather than read as a shorter sha. An empty `--base` still leaves `Result` intact. One line may carry both, and a receipt may carry only `Result`. A second `Base`, `Result`, or `Contract` line in that receipt is ambiguous. `--pin-contract` writes `- Contract: <64 lowercase hex>` from the current Scope and Acceptance. The worker candidate is `Result`. The verifier candidate is `Base`, never the verifier `Result`. Strict delivery does not use `Base` when `Result` has no candidate. Prose in `Did` or `Checks` is not a candidate. `--evidence` accepts only `strict`; an empty or other value is invalid, and omitting the field keeps a legacy card. A second visible `## Scope`, `## Acceptance`, or `## Receipts` heading is ambiguous. Headings inside HTML comments do not count.

```bash
cartable receipt 0001 --role worker --who "Harness B, model Y" \
  --session "thread-worker-1" \
  --base main@3f2a91c --result "commit 5be0e12" \
  --did "Added the login middleware and two integration tests." \
  --checks "make test → 212 passed" \
  --state implemented=yes,verified=no,published=n/a,deployed=n/a \
  --unknown "Behaviour behind the real proxy." \
  --limits "Single instance only."
```

### grant

Set one permission in the frontmatter and append a human receipt. The grant is `implement`, `push`, `merge`, `deploy`, or `publish`. The value is `true`, `false`, or a commit sha (7 to 64 hex digits). A sha is quoted in the frontmatter. Inline comments on the permission line are kept.

```bash
cartable grant 0001 merge=8c41d07
cartable grant 0001 implement=true
```

`grant` refuses `deploy` (to `true` or to a sha) while the Rollback section is empty once HTML comments are removed. `check` reports the same problem when the card was edited by hand.

`cartable/approvers.md` is an optional Markdown list, one name per item (`- alice`, `- bob`). `init` does not create it. When the file is absent, the human receipt says `Who: human`. When the file is present, `--by <name>` is required and a name that is not on the list is refused. That name is written into `Who`.

```bash
cartable grant 0001 merge=8c41d07 --by alice
```

### status

Move a card to a state from the contract. `--as` is the role doing it.

```bash
cartable status 0001 in_progress --as orchestrator
cartable status 0001 done --as orchestrator
```

| State | Who can set it |
| --- | --- |
| `draft` | any role |
| `ready` | human, orchestrator |
| `in_progress` | orchestrator |
| `review` | orchestrator |
| `human_review` | any role |
| `blocked` | any role |
| `done` | orchestrator only |

`done` is refused when:

- the role is not `orchestrator` (a worker cannot close the card);
- the shared evidence decision does not accept (no decisive `verified=yes` after the last worker, a later `verified=failed`, explicit candidates that disagree, a malformed token such as `commit:aaaaaaaZ`, a contract pin that does not match, a strict card missing a worker Result candidate, a verifier Base candidate, or `--pin-contract`, a second visible Scope, Acceptance, or Receipts section, a second Base, Result, or Contract binding, a shared session, required delivery that is not evidenced, a malformed receipt State line, or a receipt hidden in an HTML comment);
- the accepting verifier receipt shares a `- Session:` id with the last worker receipt (or omits `- Session:` when `--strict-session` is passed);
- `memory` is not `written: <link>` or `not needed: <reason>`.

`verified=unknown` is not a pass and not a failure. `verified=failed` is a real rejection. A grant, including `deploy: true`, does not evidence delivery. The command exits non-zero and prints the reason.

### next

Print the next step for one card. The command does not run that step, grant a permission, or write memory.

```bash
cartable next 0001
cartable next 0001 --json
```

### explain

Print the same guidance as `next`: `id`, `status`, `reason`, `owner_role`, `next`, sorted `limitations`, and `evidence` (the last worker, the decisive verifier, and each distinct delivery receipt that satisfies a required step). Strict cards omit legacy limitations. `next` names the action and the role, including `cartable status <id> done --as orchestrator` when the card is eligible, and it says which pin, candidate, or delivery step is missing. `id` is shown only when it is a number or a prefix-number. `status` is shown only when it is a contract state. A path or other malformed value is omitted and is not copied into a done command. The text does not echo Outcome, Scope, Acceptance, receipt prose, `Who`, the owner name, or a file path.

```bash
cartable explain 0001
cartable explain 0001 --json
```

### claim

Set `owner`, append an orchestrator receipt `claimed by <name>`, and move a `ready` card to `in_progress`. A `draft` or `done` card is refused. If `owner` is already someone else, the command exits non-zero. The same name again changes nothing. Any other state keeps its status. A card with no `owner` field still accepts a claim; the field is added.

```bash
cartable claim 0001 --owner alice
```

Claim, commit, and push to the default branch before starting a worker. If the push is rejected, fetch. If someone else owns the card, stop.

### release

Clear `owner`. Only the current owner can release. Status stays as it is. The command appends an orchestrator receipt `released by <name>`.

```bash
cartable release 0001 --owner alice
```

### check

Lint one card, or every card except `_template.md`. Exit status is non-zero when there is an error. Each error is `file:line: message`, suitable for CI. Pass `--strict-session` to require explicit, distinct `- Session:` lines on worker and verifier receipts for `done` cards.

```bash
cartable check
cartable check 0001
cartable check --strict-session
```

Checks:

- frontmatter parses cleanly with no duplicate keys;
- `outcome`, `scope`, and `acceptance` exist; on any card that is not `draft`, they are non-empty (comments and empty template placeholders do not count);
- `permissions` and `status` exist, and `status` is a contract state;
- receipt state keys and values are in the sets above;
- a `done` card satisfies the `done` rules above (including distinct worker/verifier sessions);
- `deploy` granted means the Rollback section is non-empty;
- two cards share an id (`0042` is not the same id as `a-0042`);
- when `cartable/approvers.md` exists, a human receipt whose `Did` line records a grant other than `= false` has `Who` set to a name on that list, or to the historical value `human`. Without the file, `Who` is not checked.

A `draft` card is not failed for an empty outcome, scope, or acceptance.

### verify-grants

Verify cryptographic git signatures (SSH `allowed_signers` or GPG) on every commit (including full-history merges) and working-tree edit that:

- introduces or modifies a permission grant (`permissions.<grant>`), or re-introduces a previously revoked grant on a merge commit;
- appends or restores a `### Receipt — human` block;
- modifies `## Outcome`, `## Scope`, or (when `deploy` is granted) `## Rollback` while a grant is active on the card;
- creates, modifies, or deletes `cartable/approvers.md`; or
- introduces unparseable or duplicate-key card frontmatter.

```bash
cartable verify-grants --allowed-signers ~/.config/cartable/allowed_signers
cartable verify-grants --base origin/main --allowed-signers ~/.config/cartable/allowed_signers
```

Why this exists: plain Markdown files alone cannot stop an agent with direct disk write access from editing `permissions:`, tampering with `Outcome`/`Scope` after approval, replaying a revoked grant through a merge commit, or forging a `--author` header. Keeping `allowed_signers` outside the repository (the command refuses an in-repo file unless `--allow-in-repo-signers` is explicitly passed) and signing human grant commits (`git commit -S`) closes that gap at level 0.

### stats

Read `cartable/cards/*.md` and print the field-report summary table (cards by status, planner/worker/verifier coverage, refusals `verified=failed`, refused-then-done, QA-accepted cards, worker changes, commit-bound grants, memory coverage, and median/p25/p75 days from first receipt to done). `evidence_accepted` counts QA chronology and candidate or pin bindings only. It does not wait on delivery, memory, or session independence. `cards_done_without_verifier` counts a `done` card whose closure is still invalid, including required delivery that is not evidenced. `cards_independently_verified` stays "at least one verifier receipt". In a worker window the last `yes` or `failed` wins. Counts only by default — no card titles, file names, people, or receipt prose leave the folder.

```bash
cartable stats
cartable stats --json
cartable stats --by-worker          # opt-in per-worker first-pass acceptance scorecard
```

## Example cycle

```bash
cartable init
cartable open --title "Rate limit login" \
  --outcome "POST /login returns 429 on the sixth attempt from one client within a minute."
```

In the new card, write the scope, the acceptance checks, and a memory line such as `memory: "not needed: the decision stays on the card"`. Then:

```bash
cartable receipt 0001 --role planner --who "Harness A, model X" \
  --base main@3f2a91c --did "One middleware, applied to the login route only."
cartable receipt 0001 --role worker --who "Harness B, model Y" \
  --base main@3f2a91c --result "commit 5be0e12" \
  --did "Added the middleware and two integration tests." \
  --checks "make test → 212 passed" \
  --state implemented=yes,verified=no,published=n/a,deployed=n/a
cartable receipt 0001 --role verifier --who "Harness C, model Z" \
  --base 5be0e12 \
  --did "Reran the tests and the forged-header check." \
  --checks "forged header bypasses the limit" \
  --state implemented=yes,verified=failed,published=n/a,deployed=n/a
cartable receipt 0001 --role worker --who "Harness B, model Y" \
  --base 5be0e12 --result "commit 8c41d07" \
  --did "Read the client address from the trusted proxy." \
  --checks "make test → 213 passed" \
  --state implemented=yes,verified=no,published=n/a,deployed=n/a
cartable receipt 0001 --role verifier --who "Harness C, model Z" \
  --base 8c41d07 \
  --checks "sixth attempt refused with 429" \
  --state implemented=yes,verified=yes,published=n/a,deployed=n/a
cartable grant 0001 merge=8c41d07
cartable receipt 0001 --role orchestrator --who "Harness A, model X" \
  --did "Merged 8c41d07 under the merge grant bound to that commit." \
  --state implemented=yes,verified=yes,published=n/a,deployed=n/a
cartable status 0001 done --as orchestrator
cartable check
cartable explain 0001
```

Strict cards opt in. This records a candidate, a contract pin, and required deploy evidence, then asks what to do next without doing it:

```bash
cartable update 0001 --evidence strict --delivery merge=n/a,deploy=required,publish=n/a
cartable receipt 0001 --role worker --who "Harness B, model Y" \
  --base "commit:aaaaaaa" --result "commit:bbbbbbb" --pin-contract \
  --state implemented=yes,verified=no,published=n/a,deployed=n/a
cartable receipt 0001 --role verifier --who "Harness C, model Z" \
  --base "commit:bbbbbbb" --pin-contract \
  --state implemented=yes,verified=yes,published=n/a,deployed=n/a
cartable receipt 0001 --role orchestrator --who "Harness A, model X" \
  --result "commit:bbbbbbb" \
  --state implemented=yes,verified=yes,published=n/a,deployed=yes
cartable next 0001 --json
```

## MCP server

Installing this package also installs `cartable-mcp`, a zero-dependency stdio MCP server exposing the same card, receipt, status, claim, and check operations (`--allow-mutations` required for writes; grants stay human-only on the CLI). See [docs/mcp.md](../docs/mcp.md) for Claude Code, Codex, Cursor, T3 Code, and Hermes configuration.

## GitHub Action

This repository ships a composite GitHub Action ([`action.yml`](../action.yml)) so any project can run `cartable check` — and optionally `cartable verify-grants` — on pull requests:

```yaml
name: Cartable

on:
  pull_request:

jobs:
  cartable:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0          # required when verify-grants is true
      - uses: iamsupersocks/cartable@v0.4.0
        with:
          root: .
          strict-session: "false" # optional: require distinct '- Session:' ids on done cards
          verify-grants: "true"   # optional: check SSH/GPG signatures on grants
          base: origin/${{ github.base_ref }}
          allowed-signers: ${{ vars.CARTABLE_ALLOWED_SIGNERS }}
```

For `cartable check` alone, omit `fetch-depth: 0`, `verify-grants`, `base`, and `allowed-signers`. Storing SSH public keys in a repository **variable** (`vars.CARTABLE_ALLOWED_SIGNERS`) works on fork pull requests too (`secrets.` is empty on external fork PRs); the action writes it to a `0600` temporary file outside `$GITHUB_WORKSPACE` and deletes it on exit.

## License

MIT.
