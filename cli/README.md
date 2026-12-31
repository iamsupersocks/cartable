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

Print a short frontmatter summary, the card `revision` (SHA-256 of the card text as read, after CRLF and CR line endings become LF; used with `--expect-revision`), and the last receipt. The sample receipt inside the template comment is not a receipt.

```bash
cartable show 0001
```

Every command that mutates an existing card (`update`, `receipt`, `grant`, `status`, `claim`, `release`) accepts `--expect-revision <hex>`. If the card changed on disk after that revision was read, the command writes nothing, exits with status `3`, and instructs the caller to read the card again before retrying.

### receipt

Append a receipt in the format of the contract, section 5. `--role` is `planner`, `worker`, `verifier`, `orchestrator`, or `human`. Pass `--session <id>` to record a session or thread identifier so `status done` and `check` can reject self-verified cards where worker and verifier share the same session, and warn when the worker's session also closes the card. State keys are `implemented`, `verified`, `published`, and `deployed`. Values are `yes`, `no`, `failed`, `unknown`, or `n/a`. Keys omitted from `--state` are written as `unknown`. Optional `merged` is written only when `--state` includes it.

`--base` and `--result` may carry an explicit candidate: `commit:<7-64 hex>` or `artifact:<id>` (`id` is 1 to 64 of `A-Za-z0-9._-`). The legacy form `commit <sha>` still counts. `commit:aaaaaaaZ` is rejected rather than read as a shorter sha. An empty `--base` still leaves `Result` intact. One line may carry both, and a receipt may carry only `Result`. A second `Base`, `Result`, or `Contract` line in that receipt is ambiguous. `--pin-contract` writes `- Contract: <64 lowercase hex>` from the current Scope and Acceptance. The worker candidate is `Result`. The verifier candidate is `Base`, never the verifier `Result`. Strict delivery does not use `Base` when `Result` has no candidate. Prose in `Did` or `Checks` is not a candidate. `--evidence` accepts only `strict`; an empty or other value is invalid, and omitting the field keeps a legacy card. A second visible `## Scope`, `## Acceptance`, or `## Receipts` heading is ambiguous. Headings inside HTML comments do not count. A `## ` heading inside a comment can still leave two ways to read where a section starts or ends. A pin then covers both readings in full, comments included, and `verify-grants` compares both. Before v0.5.0 only the first `## ` line counted, so a comment could take a change out of sight. Such a card fails its old pins: have the worker and the verifier write new pinned receipts. `update`, `receipt`, `claim`, `release`, and `grant` refuse to write into a section when a comment makes its limits unclear.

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

#### Safe retries: idempotency keys and revision checks

Both options are optional. Without them, `receipt` behaves as before, except that a failed file write now exits 3 with `outcome_unknown`.

- `--idempotency-key <key>` names one intended receipt on one card. The key is 1 to 128 characters from `A-Z a-z 0-9 . _ : / -` and starts with a letter or digit. Choose it before the first attempt and keep it stable for that card, for example `lane-a:card-0001:worker:attempt-1`.
  - If no receipt on the card carries the key, the receipt is written with one extra line, `- Idempotency: key=<sha256> request=<sha256> receipt=<sha256>`. The raw key is not stored; the line holds its digest, a digest of the normalised request, and a digest of the receipt as written.
  - If the key is already recorded and the request is the same, nothing is written and the recorded receipt is returned with `outcome: replayed`. "The same" means the same role, Who, Session, Base, Result, Did, Checks, State, Unknown, Limits, and `--pin-contract` flag after text is cleaned as it is for the card (whitespace collapsed; `###`, `<!--` and `-->` removed) and omitted state keys become `unknown`. The date is not compared, so a retry on the next day still replays. A string state on the CLI and an object state over MCP compare equal.
  - If the key is already recorded with a different request, nothing is written and the command fails with `idempotency_conflict`.
- `--expect-revision <hex>` takes the `revision` printed by `show`, `receipt-lookup`, or a previous `receipt --json`. The revision is the SHA-256 of the UTF-8 card text as `cartable` reads it, after CRLF and CR line endings are turned into LF. It is not a hash of the raw bytes: a change that only converts line endings keeps the same revision, and any other change to the text gives a new one. If the card changed since that read, a new write fails with `revision_stale`. A replay of an already recorded key is not affected by this check, because nothing new is written.
- `--json` prints the result object: `card_id`, `role`, `path`, `receipt`, `outcome` (`written` or `replayed`), and `revision` (the card after the call). Without `--json` the command prints the card path, as before.

Refusals exit with status 3 and write nothing. With `--json`, stdout carries `{"error": <reason>, "message": …}`.

| Reason | Meaning |
| --- | --- |
| `idempotency_conflict` | The key already recorded a different receipt on this card. |
| `revision_stale` | The card changed after the expected revision was read. |
| `idempotency_uncertain` | The card cannot be trusted for keys: a malformed, duplicated, or misplaced `- Idempotency:` line, an `- Idempotency:` line inside an HTML comment, the digest of the requested key anywhere else than on its own `- Idempotency:` line, two receipts that record the same key (even when the call uses another key), a receipt under the requested key that no longer matches its recorded digest, a second `## Receipts` section, or a broken HTML comment. Fix the card record first. |
| `outcome_unknown` | The file write raised an error. This is not a success. Run `receipt-lookup`, then retry with the same key. |

Every card write from `cartable` and `cartable-mcp` on the same checkout takes an exclusive lock on the card file, opening a card takes one lock on the cards directory so two clients never pick the same id, and a keyed receipt is written in the same atomic file replace as its key line, so a restart cannot leave a key without its receipt. Two clients that send the same key at the same time produce one receipt and one replay. The guarantee covers one checkout and the tools in this package. It does not cover separate clones, which can each record the same key before a merge. It does not cover direct edits by other programs, or anything outside the card, such as a merge or a deploy that the receipt describes. Keys and revision checks need POSIX file locks; on a platform without them, a keyed or revision-checked call is refused rather than run unprotected.

Before a keyed receipt is reported as `recorded` or replayed, its block is read back: the digest of its lines, ignoring blank lines and trailing spaces, must equal the `receipt` digest on its `- Idempotency:` line. Any edit to the receipt, such as `implemented=yes` changed to `implemented=failed`, another date, or another contract pin, therefore gives `uncertain` instead of a replay. One edit is not seen: if the `key` digest itself is changed, or removed with its line, nothing on the card names the original key any more. It is then `not_recorded`, and a retry writes a second receipt. These checks catch accidental drift, such as a hand edit, a merge, or a line commented out. They are not a signature: someone who edits a receipt and recomputes its digests on purpose is not detected. Receipts written without a key are not checked this way and keep their old behaviour.

Example with fictional values. An agent writes a receipt, loses the reply, and resumes in a new session:

```bash
rev="$(cartable show 0001 | sed -n 's/^revision: //p')"

cartable receipt 0001 --role worker --who "Harness B, model Y" \
  --session "thread-worker-1" --result "commit:5be0e12" \
  --state implemented=yes,verified=no \
  --idempotency-key "lane-b:card-0001:worker:attempt-1" \
  --expect-revision "$rev" --json
# (reply lost; the new session kept the key and the saved $rev)

cartable receipt-lookup 0001 --idempotency-key "lane-b:card-0001:worker:attempt-1"
# status: recorded

cartable receipt 0001 --role worker --who "Harness B, model Y" \
  --session "thread-worker-1" --result "commit:5be0e12" \
  --state implemented=yes,verified=no \
  --idempotency-key "lane-b:card-0001:worker:attempt-1" \
  --expect-revision "$rev" --json
# "outcome": "replayed"; the card is unchanged, even though $rev is now stale
```

### receipt-lookup

Report whether an idempotency key is recorded on one card. It never writes. `status` is `recorded` (with `role`, `date`, and the receipt), `not_recorded`, or `uncertain`. `uncertain` is not a success and exits with status 3; the other two exit 0. The current `revision` is always printed. `--json` prints the same object as the MCP tool `cartable_receipt_lookup`.

```bash
cartable receipt-lookup 0001 --idempotency-key "lane-b:card-0001:worker:attempt-1" --json
```

### receipt-export

Print shareable receipt results as JSON, for one card or every card. Only closed values are copied: role names, state keys, and state values from the fixed sets above, plus `state_ok` and counts. Card ids, titles, paths, dates, `Who`, `Session`, `Base`, `Result`, candidates, keys, and every other free text are left out, including malformed values. An unreadable card appears as `{"readable": false, "receipts": []}`. The MCP tool `cartable_receipt_export` returns the same object.

```json
{
  "schema": "cartable.receipt_results.v1",
  "card_count": 1,
  "receipt_count": 2,
  "cards": [
    {
      "readable": true,
      "receipts": [
        {"role": "worker", "state": {"implemented": "yes", "verified": "no", "published": "unknown", "deployed": "unknown"}, "state_ok": true},
        {"role": "verifier", "state": {"implemented": "yes", "verified": "yes", "published": "n/a", "deployed": "n/a"}, "state_ok": true}
      ]
    }
  ]
}
```

### grant

Set one permission in the frontmatter and append a human receipt. The grant is `implement`, `push`, `merge`, `deploy`, or `publish`. The value is `true`, `false`, or a commit sha (7 to 64 hex digits). A sha is quoted in the frontmatter. Inline comments on the permission line are kept.

```bash
cartable grant 0001 merge=8c41d07
cartable grant 0001 implement=true
```

`grant` refuses `deploy` (to `true` or to a sha) while the Rollback section is empty once HTML comments are removed, or while its heading is inside a comment. `check` reports the same problem when the card was edited by hand.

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

The card still closes, with a `warning:` on stderr, when the last orchestrator receipt after the work has the same `- Session:` as the last worker receipt: the pass that did the work should not close it. The warning also appears when the two receipts have the same `Who` and at least one has no `- Session:`, because nothing then shows that a different pass closed. With `--strict-session`, a shared session is refused. If the closing pass writes no orchestrator receipt, the command cannot tell who it is. `claim` and `release` receipts are not read as closing receipts.

`verified=unknown` is not a pass and not a failure. `verified=failed` is a real rejection. A grant, including `deploy: true`, does not evidence delivery. The command exits non-zero and prints the reason.

### next

Print the next step for one card. The command does not run that step, grant a permission, or write memory.

When a verifier rejects work on an `in_progress` or `review` card with a budget, `next` and `explain` show how many verifier receipts recorded `verified=failed` since the last human receipt (or since the card began). Changing workers or candidates does not reset that count. Compare it with the card's budget before retrying. Cartable neither prints the budget text nor infers a limit from it.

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

A `done` card closed from the session that did the work prints a `warning:` line on stderr and does not change the exit status. With `--strict-session` it is an error.

The retry reminder from `next` appears as a warning at the budget line. It never changes the exit status, including with `--strict-session`.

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
- `deploy` granted means the Rollback section is non-empty and its heading is not inside an HTML comment;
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

It also installs `cartable-mcp-http`, the same server over authenticated Streamable HTTP so several clients can share one backend, and `cartable-mcp-proxy`, a stdio bridge to it. See [docs/mcp-http.md](../docs/mcp-http.md).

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
      - uses: iamsupersocks/cartable@v0.5.1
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
