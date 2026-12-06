# cartable

Level-0 command line for the Cartable contract. It reads and writes Markdown cards under `cartable/cards/` and appends receipts to those files.

Python 3.10 or newer. The package has no runtime dependencies.

## Install

From a checkout of this repository:

```bash
pip install ./cli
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

Append a receipt in the format of the contract, section 5. `--role` is `planner`, `worker`, `verifier`, `orchestrator`, or `human`. State keys are only `implemented`, `verified`, `published`, and `deployed`. Values are `yes`, `no`, `failed`, `unknown`, or `n/a`. Keys omitted from `--state` are written as `unknown`.

```bash
cartable receipt 0001 --role worker --who "Harness B, model Y" \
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
- no verifier receipt has `verified=yes` after the last worker receipt;
- `memory` is not `written: <link>` or `not needed: <reason>`.

The command exits non-zero and prints the reason.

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

Lint one card, or every card except `_template.md`. Exit status is non-zero when there is an error. Each error is `file:line: message`, suitable for CI.

```bash
cartable check
cartable check 0001
```

Checks:

- `outcome`, `scope`, and `acceptance` exist; on any card that is not `draft`, they are non-empty (comments and empty template placeholders do not count);
- `permissions` and `status` exist, and `status` is a contract state;
- receipt state keys and values are in the sets above;
- a `done` card satisfies the `done` rules above;
- `deploy` granted means the Rollback section is non-empty;
- two cards share an id (`0042` is not the same id as `a-0042`);
- a human receipt whose `Did` line records a grant other than `= false` has `Who` set to a name in `cartable/approvers.md`, or to the historical value `human`.

A `draft` card is not failed for an empty outcome, scope, or acceptance.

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
```

## License

MIT.
