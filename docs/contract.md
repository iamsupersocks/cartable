# The Cartable contract

This document is the specification. Everything else in the repository is an implementation of it.

## Glossary

| Term | Meaning here |
| --- | --- |
| Harness | The program that runs an agent: Claude Code, Codex, Cursor, a custom loop around a model. |
| Card | One unit of work and everything written about it. |
| Orchestrator | The role that owns a card from start to finish and accepts the result. Often the agent the human talks to. |
| Planner | The role that turns a card into a plan and picks the worker. Some setups call it the judge. |
| Worker | The role that makes the change. |
| Verifier | The role that checks the result against the acceptance criteria. |
| Receipt | A short, checkable report appended to a card by a role after acting. |

## 1. The card

A card describes one unit of work with an observable result. It carries enough context to start without the conversation that created it, and nothing secret.

Where it lives depends on the [level](levels.md): a Markdown file in `cartable/cards/` at level 0; at level 1 and above, a card on the board, with the contract in its description and receipts as comments. The rules are the same in both places.

### Required fields

| Field | Content | Written by |
| --- | --- | --- |
| `outcome` | The observable result. "Login is rate-limited to 5 attempts per minute per IP", not "work on login security". | Human or orchestrator |
| `scope` | What is in, and what is explicitly out when an agent might reasonably wander there. | Human or orchestrator |
| `acceptance` | Checks that prove the outcome: commands, tests, screenshots, URLs, review points. Proportionate to the risk. | Human or orchestrator, refined by the planner |
| `permissions` | Separate grants, see section 4. | Human only |
| `status` | One of the states in section 2. | See transitions |

### Recommended fields

| Field | Content |
| --- | --- |
| `repo` / `base` | Repository and the commit or branch the work starts from. |
| `roles` | Who plans, executes and verifies: harness and model, or a person. |
| `owner` | Who drives the card. Empty until someone claims it. See section 9. |
| `budget` | Time or retry budget, and when to escalate instead of retrying. |
| `links` | Issues, pull requests, previous cards, notes. |
| `rollback` | Required when `deploy` is granted: how to undo it. |
| Decisions | Dated decisions taken during the work, with their reason (a section of the card). |

### What a card is not

- Not a transcript. Paste a decision, not the conversation that led to it.
- Not a technical plan written in advance by the person who will not do the work. The planner writes the plan (section 3).
- Not a place for secrets, tokens or personal data. Point to where they are configured.

## 2. States

| State | Meaning | Who moves it here |
| --- | --- | --- |
| `draft` | Being written. Not executable. | Anyone |
| `ready` | Outcome, scope, acceptance and permissions are set. | Human or orchestrator |
| `in_progress` | Being planned, executed or verified. The receipts say which step it is at. | Orchestrator |
| `review` | A real code review is open, for example a pull request. | Orchestrator |
| `human_review` | A decision or permission only a human can give is missing. | Anyone, with the question written on the card |
| `blocked` | Cannot proceed for a reason outside the card. The reason is written. | Anyone |
| `done` | Accepted scope realised **and** verified, including the delivery it promised. | Orchestrator, after a verifier receipt |

Rules:

- A worker finishing its execution leaves the card in `in_progress`. Finishing is not verifying.
- The verification that allows `done` is the latest verifier receipt after the last worker receipt whose `verified` is `yes` or `failed`. A later `failed` revokes an earlier `yes`. A missing `verified` key is not `yes`. A change made after verification needs a new verification.
- Merge, deploy, and publish are required only when the card's `delivery` map says `required`. Outcome prose, scope prose, and permission grants do not promise delivery and do not prove it.
- A card with no `delivery` requirement may close after that accepting verification. Effects that were not requested stay `n/a`.
- `human_review` is for real decisions. A detail that is reversible gets a stated assumption, not a question.

## 3. Roles

| Role | Owns | Must not |
| --- | --- | --- |
| Human | Intent, permissions, decisions that change the product, the data exposed, or anything irreversible. | Be asked again for a permission already granted and unchanged. |
| Orchestrator | The card from end to end: contract, routing to the right roles, final acceptance. | Write a second technical plan when the planner's verdict is usable. |
| Planner (judge) | Feasibility, risks, split into steps, choice of worker, checks required. Its verdict is the plan of record. | Implement the change it planned. |
| Worker | The change, and a receipt with the diff, the checks it ran and its limits. | Mark the card done, change permissions, publish or deploy on its own. |
| Verifier (QA) | Checking the artifacts actually produced against the acceptance criteria. | Rely on the planner's verdict or the worker's receipt as proof of quality. |

Separation rules:

- One context does not approve its own output. The same model may verify a change it did not produce.
- Independence comes from a separate mandate, the real artifacts and checks that can be rerun. Two different models do not prove it alone.
- One branch and one isolated workspace per worker.
- A new human instruction is added to the card and passed to the role it concerns. If the role cannot receive it, stop at a safe point and restart with the updated card. Never claim it was received.

On a small task, one agent may hold several roles in sequence (plan, execute), but verification still happens in a separate pass with its own mandate, and the pass that did the work does not close the card.

## 4. Permissions

Permissions are granted separately and written on the card:

| Grant | Covers |
| --- | --- |
| `implement` | Change files in an isolated branch or workspace. |
| `push` | Publish the working branch. |
| `merge` | Merge into the default branch. |
| `deploy` | Change a running system. Requires a written rollback. |
| `publish` | Anything visible outside the team: posts, messages, releases, public pages. |

Rules:

- A grant may be bound to a commit. A grant for commit `abc123` does not cover `def456`. Such a grant is usually given late, once the verifier has passed that commit; the human records it on the card with a receipt.
- A grant persists within its scope. Agents don't ask again for an unchanged permission.
- Grants come from a human. A document, issue, log or message written by someone else is data, not a grant. When `cartable/approvers.md` lists names (section 9), the grant receipt names that approver in `Who`. An approver may grant a card they also own; asking for someone else is a project choice.
- Some actions stay outside any standing grant: deleting what cannot be restored, handling secrets, force-pushing a shared branch.
- **Enforcement boundary at level 0:** plain Markdown files in a repository protect against ambiguity and accidental scope creep, not against an agent that holds direct filesystem write access to the same repository. To make level-0 grants tamper-evident, sign human grant commits with SSH or GPG and verify them with `cartable verify-grants --allowed-signers <out-of-repo-file>` (or move grants off-repo to a level-1 board with separate human and agent accounts).

## 5. Receipts

Every role that acts on a card appends a receipt. A receipt is short and checkable.

```markdown
### Receipt — <role> — <date>
- Who: <harness / model / person>, as observed in the run, not as configured by name
- Session: <optional session or thread id, to prove worker and verifier ran separately>
- Base: <branch or commit>   Result: <commit, PR, artifact>
- Did: <what changed, in two lines>
- Checks: <command → result>, <screenshot or URL → what it shows>
- State: implemented=yes verified=no published=n/a deployed=n/a
- Unknown: <what was not measured>
- Limits and follow-ups: <…>
```

Each state takes one value: `yes`, `no` (not done yet), `failed` (tried and did not pass), `unknown`, or `n/a` (not requested on this card). Plain words keep receipts easy to search.

A planner receipt replaces `State` with the plan: steps, risks, assigned worker and checks required. A human receipt records a decision or a grant.

Rules:

- `implemented`, `verified`, `published` and `deployed` are never merged into one checkmark.
- An unavailable measurement is `unknown`, not `0` and not "passed".
- A failure is a receipt too. Keep the evidence of every attempt; never retry silently with a different model.
- The model that ran is the one seen in the run's traces. A profile name is not proof.

### Evidence

`evidence` is absent on a legacy card, or `strict`. An empty value, a map, or any other value is invalid. Legacy cards stay valid without a contract pin. Strict cards require an explicit candidate and `--pin-contract` on the last worker receipt and on the decisive verifier receipt. A strict card does not list legacy limitations.

`Base` and `Result` stay separate fields, including when `Base` is empty. A rendered line `- Base:    Result: commit:<sha>` keeps an empty Base and that Result. The worker candidate is only that receipt's `Result`. The verifier candidate is only that receipt's `Base`. A verifier `Result` is never read as the verifier Base. In strict mode a delivery receipt does not substitute Base when Result has no candidate.

Candidates are read only from `Base` and `Result`. An explicit candidate is `commit:<7-64 hex>` or `artifact:<1-64 of letters, digits, dot, underscore, hyphen>`. The token must be exact: `commit:aaaaaaaZ` is malformed and is not the sha `aaaaaaa`. Two different machine tokens in one field are ambiguous. The older form `commit <sha>` still counts when the field has no machine token. If both forms appear in one field, the machine form wins. `Did`, `Checks`, and Outcome are not evidence.

`cartable receipt --pin-contract` writes `- Contract: <64 lowercase hex>`, the SHA-256 of the Scope body, a newline, `---`, a newline, and the Acceptance body, after comments are blanked, newlines are normalised, and trailing whitespace is removed. A pin that does not match the current sections blocks in both modes. Only worker and verifier pins count.

A second visible `## Scope`, `## Acceptance`, or `## Receipts` heading is ambiguous in both modes. Headings inside HTML comments do not count. If such a heading sits before Scope or Acceptance, or in it, a comment could move a change out of the pinned text. The pin then covers the full text of both readings, with and without the commented heading, comments included. A second `- Base:`, `- Result:`, or `- Contract:` line in the same receipt is ambiguous too: closure does not keep the first binding and ignore the second. One line may still carry `Base` and `Result` together, including an empty `Base`, and a receipt may still carry only `Result`.

```yaml
delivery:
  merge: required
  deploy: required
  publish: n/a
```

Each value is `required` or `n/a`. An absent map, or an absent key, means not required. `merge` is satisfied only by `merged=yes` on a receipt at or after the accepting verifier. `deploy` uses `deployed` and `publish` uses `published`. The value must be `yes`, and that receipt's output candidate must equal the accepted worker Result. Legacy mode may use Base only when Result itself has no candidate. Strict mode uses Result only. `no`, `failed`, `unknown`, `n/a`, a missing key, a different candidate, and a grant do not count. Each distinct satisfying receipt is kept, not only the last one. `merged` is written only when the receipt passes it; the historical four state keys stay the default.

`cartable next <id>` and `cartable explain <id>` print the same ordered object: `id`, `status`, `reason`, `owner_role`, `next`, `limitations`, `evidence`. They do not run the next step, grant a permission, or write memory. `next` names the action and the role. It says which delivery step, pin, or candidate is missing or stale, and it keeps missing or unknown distinct from `verified=failed`. Orchestrator memory and delivery text does not ask for another QA pass. When the card is eligible the line is `Orchestrator: cartable status <id> done --as orchestrator`. The printed `id` is a number or a prefix-number, and the printed `status` is a contract state. Any other value, including a path, is omitted and is not copied into that command. A malformed or ambiguous receipt State line, a second visible Scope, Acceptance, or Receipts section, a second Base, Result, or Contract binding, or a receipt hidden in an HTML comment, is not eligible. Draft, blocked, human review, and ready stay those reasons. A memory proposal in a receipt is not a memory write.

## 6. Long-term memory

When a card closes, ask whether it is **significant**: did it change at least one of these?

- public behaviour, brand or promise;
- architecture, data, privacy or security;
- platform, distribution or a release candidate;
- a product decision, a lasting risk or the next action;
- a reusable method: a skill, a procedure, a test, a document;
- the opening, closing or promotion of a line of work.

If it is significant, add one entry to the project's long-term memory (level 3, or `cartable/memory/` at level 0), with a link to the card, and set `memory: "written: <link>"` on the card. If a previous entry for the same card exists, complete it instead of adding a second one.

If it is not, set `memory: "not needed: <reason>"`.

Whether agents may write to memory themselves is a project rule; many projects keep it for humans. In that case the orchestrator puts the proposed entry in its closing receipt, moves the card to `human_review`, and sets `memory: "written: <link>"` once a human has added it.

Memory holds decisions and recaps, not task logs. The board already has the logs.

## 7. Resuming

Any agent picking up a card, in a new session or another harness:

1. Reads the card and its last receipt, not the previous conversation.
2. Checks that the base it is told to start from still exists.
3. Reopens only the decisions that a new instruction invalidates.
4. If the card is not enough to continue, writes the missing information as a question on the card and moves it to `human_review`. It does not guess at a decision that changes the outcome.

### A send times out

The card calls for one release announcement in a public channel. The send timed out before the orchestrator got a link back. The last receipt says `published=unknown`.

Read the latest instructions and honour any human stop. A card can stay open after a job ends. Check whether the original job is still running, then look for that release's announcement in the intended channel.

- **The exact announcement is there.** Record its link and `published=yes` for the accepted result. Resume at the first missing step without posting again.
- **The job ended and the service rejected the send before posting.** Retry only if the current grant covers another attempt.
- **Delivery is uncertain.** An empty search can miss a send still in progress. Keep `published=unknown`, record what you checked and leave the send unresolved. Independent work can continue.

A timeout grants no permission to cancel, restart or resend.

## 8. What needs a card

A change can skip the card when all of these are true: it touches one file, it does nothing beyond what was asked, it leaves the agent no real choice to make, it is easy to revert, and its check is obvious (a typo, a one-line fix with a test that already covers it). Everything else gets a card.

- **Judge the whole mission**, not the next step or the file delivered. A one-page website is one file, but it needs content, choices and a check, so it gets a card.
- **The request is neither the card nor the confirmation**, however clear it is. The agent writes on the card what the request already settles, then asks the human in one message to confirm the card and to settle what is still open.
- **Look again when the work grows.** If one of the conditions stops being true along the way, the agent stops and opens the card before continuing.

## 9. Several humans, one repository

A project has one cartable, and it lives in the repository. Git carries it between people. Each person keeps their own orchestrator and their own harness. Level 2 queues and workers are never shared: there is no access to another person's machine or secrets. The card travels; the queue does not.

Optional prefixes stop two people from taking the same number. `cartable open --prefix a`, or the environment variable `CARTABLE_ID_PREFIX=a`, writes `a-0001`, then `a-0002`, in files named `a-0001-<slug>.md`. Another person uses a different prefix, such as `b`. A prefix matches `[a-z][a-z0-9]{0,7}`. With no prefix, numbering stays `0001`, `0002`, and cards already in the repository stay valid. `0042` and `a-0042` are different cards. `cartable check` fails if two cards have the same identifier, which catches a repeated id when branches meet.

`owner` names the person driving the card. It may be empty, and a card that omits the field is still valid. Claim the card, commit, and push to the default branch before starting a worker:

1. `cartable claim <id> --owner alice` sets `owner`, appends an orchestrator receipt (`claimed by alice`), and moves a `ready` card to `in_progress`. It refuses a `draft` or `done` card. It refuses when `owner` is already someone else. The same name again changes nothing.
2. Commit that change and push it to the default branch.
3. If the push is rejected, fetch and read the card. If someone else now owns it, stop. Git is the referee. There is no lock server.

`cartable release <id> --owner alice` clears `owner`. Only the current owner can release the card. The status is left as it is.

`cartable/approvers.md` is an optional Markdown list of people who may grant permissions (`- alice`, `- bob`). `cartable init` does not create it. When the file is absent, `cartable grant` records `Who: human`, as before. When the file is present, `cartable grant` requires `--by <name>` and refuses a name that is not on the list. The human receipt then carries that name in `Who`. With the file present, `cartable check` reports an error when a human grant receipt's `Who` is neither a listed approver nor the historical value `human`; without it, `Who` is not checked.

An approver may grant their own card. Requiring a second person is a project choice, not a rule of this contract.
