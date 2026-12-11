# Level 1 in practice: a GitHub Projects board

[GitHub Projects](https://docs.github.com/en/issues/planning-and-tracking-with-projects/learning-about-projects/about-projects) provides table and board views over issues and pull requests. A Project can play the Level 1 role in Cartable; this page describes the conventions that make it work with agents. The [Cartable contract](contract.md) remains the specification. This is an alternative to [Vikunja](vikunja.md), not a change to the contract.

## Layout

- **One Project per product or repository.** Use a personal Project as an inbox only if you need one. Keep the Project scoped to the work people need to see together.
- **Use repository issues as cards.** Create one issue per unit of work. Add the issue to the relevant Project; the issue is the durable card and the Project is its shared view. A Project item is not a replacement for the issue.
- **Use one single-select `Status` field** with these options, in this order: `Draft`, `Ready`, `In Progress`, `Review`, `Human Review`, `Blocked`, `Done`. Configure a board view grouped by `Status`. These labels map to the states in the [contract](contract.md#2-states): `draft`, `ready`, `in_progress`, `review`, `human_review`, `blocked`, `done`.
- **The issue body is the contract:** outcome, scope, acceptance, permissions, roles, budget, and any relevant context or rollback instructions. Keep it readable by a human first. Use the template below. The Project's `Status` field is the Level 1 status; do not maintain a second, conflicting status in the issue body.
- **Issue comments are receipts.** Add one comment per receipt, using the [receipt format](contract.md#5-receipts), so the issue timeline reads top to bottom. Each role posts its own receipt. With a queue (Level 2), workers report to the queue and the orchestrator copies their receipts to the issue.
- **Issue labels** are for things that cut across Projects (for example `security` or `release`), not for workflow states. Keep workflow state in the Project's `Status` field.
- **Link pull requests to the issue.** Use GitHub's issue/PR linking so the code review and resulting commits can be found from the card. A linked PR does not replace the contract or receipts.

### Issue body template

Copy this into a new issue and fill it in before moving the Project item to `Ready`:

```markdown
## Outcome
<!-- Observable result, in one or two sentences. -->

## Scope
### In
- <!-- fill in -->

### Out
- <!-- fill in -->

## Acceptance
- [ ] <!-- acceptance check -->

## Permissions
<!-- Requested grants; human confirmation is still required in a grant comment. -->
- implement: no
- push: no
- merge: no
- deploy: no
- publish: no

## Roles
- Orchestrator:
- Planner:
- Worker:
- Verifier:

## Budget
<!-- Time/retry budget and when to escalate. -->

## Context
<!-- Relevant links and facts. No secrets or personal data. -->

## Rollback
<!-- Required when deploy is granted. -->

## Decisions
<!-- YYYY-MM-DD — decision — reason -->
```

The required and recommended fields are defined by the [contract](contract.md#1-the-card). `Status` is held in the Project field rather than duplicated here. Never put tokens, credentials, or personal data in an issue.

## Agents on the board

- **Use dedicated GitHub identities for agents** where the operating model supports them, and grant each identity only the repository and Project access it needs. A Project's access and the repository permissions needed to read or comment on its issues are separate: configure both. Do not assume that adding an account to a Project automatically grants the repository access needed to comment on its issues.
- **Keep credentials in the agent host's secret store.** Use the narrowest token or GitHub App permissions that support the required operations. Never put a token in a prompt, issue body, comment, checked-in file, or log.
- **Expose one bounded command or MCP server** for board operations: find/open an issue, read its contract and comments, add a receipt, and move its Project status. Do not give a model unrestricted API credentials or raw token access.
- **The Project is not the agents' work queue.** Workers are dispatched from the queue (Level 2). The board is the shared view for humans; queue status flows back as receipts.
- **The board tool must not edit the `Permissions` section** of an issue body. This is a tool-level safeguard, not a GitHub guarantee: an identity with sufficient repository permissions may still edit the issue directly. A permission counts only when a human confirms it with a grant comment below.
- **Treat GitHub permissions and Cartable grants as different controls.** GitHub controls whether an account can perform an operation. A Cartable grant records whether that operation is authorized for this particular card and scope. A grant comment does not bypass GitHub's access controls, branch protection, or required reviews.

## Grants that agents can match

A permission typed in chat or written in the issue body is not an authorization to perform the action. A human must post a fixed line as an issue comment from an account the integration explicitly recognizes as an authorized human. Include the full commit hash for commit-bound actions:

```text
GO merge 8c41d07e5b2f9a14c3d6e7f8091a2b3c4d5e6f70
GO deploy 8c41d07e5b2f9a14c3d6e7f8091a2b3c4d5e6f70
GO publish v1.2.0 release
```

The bounded tool or orchestrator must check all of the following before treating a line as a grant:

1. The comment is on the exact issue/card being acted on.
2. The comment author is on an explicit allowlist of human author identities. Do not infer that every non-agent account is trusted; do not rely on display names alone.
3. The comment contains a complete line matching the exact grant grammar, not a paraphrase or a substring inside a larger sentence.
4. The action and target match exactly. For `merge` and `deploy`, require the full 40-character commit SHA and compare it with the commit about to be acted on. For `publish`, require the exact named artifact or destination, such as a release tag, post, or page.
5. The grant has not been superseded or revoked by a later human instruction on the issue.

A grant for one commit does not cover another commit. A line posted by an agent account, an unrecognized account, or in another issue does not count. A comment is an auditable convention, not a GitHub-enforced permission boundary; the integration that performs the action must validate it and fail closed when authorship or target cannot be established.

## When something is waiting for you

Move the Project item to **Human Review** and write the question in an issue comment, phrased so it can be answered in one line. A board view filtered to `Human Review` becomes the human's to-do list. Move the item back to the appropriate state only after the decision is recorded on the issue and passed to the role that needs it.

## Receipts

Every role that acts posts its own issue comment using the [receipt format](contract.md#5-receipts). Keep the fields and state vocabulary unchanged; GitHub comments are the storage location, not a new receipt format. For example:

```markdown
### Receipt — worker — 2026-12-05
- Who: <harness / model / person, as observed in the run>
- Base: <branch or commit>   Result: <commit, PR, artifact>
- Did: <what changed, in two lines>
- Checks: <command → result>, <screenshot or URL → what it shows>
- State: implemented=yes verified=no published=n/a deployed=n/a
- Unknown: <what was not measured>
- Limits and follow-ups: <…>
```

A worker's completion receipt does not move the card to `Done`. A verifier must independently check the produced artifacts against the acceptance criteria and post a later verification receipt. Only the orchestrator moves the Project item to `Done`, after the verifier passes and the promised delivery (including any explicitly required merge, deployment, or publication) has happened. When closing the card, also record `memory: "written: <link>"` for a significant result, or `memory: "not needed: <reason>"` otherwise, as required by [contract section 6](contract.md#6-long-term-memory). A change after verification requires another verification receipt.

## Verify the setup with two agents

Use one real, low-risk issue with a complete contract and a Project item. Record the issue URL in the pull request that adds or changes this guide.

1. Create the Project and configure the seven `Status` options. Add the test issue and set it to `Ready`.
2. Give Agent A the worker mandate only. It reads the issue, makes the change in its own branch/workspace, and posts a worker receipt with the commit, checks, and limits. It must not mark the item `Done` or change permissions.
3. Give Agent B a separate verifier mandate and the issue plus the resulting commit—not Agent A's conversation. Agent B independently runs the acceptance checks and posts a verifier receipt. If a check fails, the receipt says `verified=failed`; the issue stays open for more work.
4. Confirm the verifier receipt follows the last worker receipt. If an action such as merge is part of the promised outcome, have a human post the exact grant line from an allowlisted account. Confirm that a mismatched SHA, paraphrase, or agent-authored line is rejected by the bounded tool.
5. Have the orchestrator update the Project status according to the contract. Move to `Done` only if all completion rules are satisfied.
6. Link the tested issue in the documentation PR and state which worker and verifier identities were used (without exposing credentials).

This test is not complete merely because two agents commented on an issue: Agent B must independently inspect the actual result and acceptance evidence. Do not claim the grant check is enforced unless the bounded tool actually performs the author, exact-line, and target checks.

## Useful GitHub CLI commands

The GitHub CLI (`gh`) can create issues, add them to Projects, and append comments. Project field configuration and status updates can also be done in the GitHub UI; the commands below are deliberately limited to common issue operations:

```bash
# Create an issue from a prepared contract body.
gh issue create --repo OWNER/REPO --title "Short outcome" --body-file issue.md

# Add the resulting issue URL to Project number 3 owned by OWNER.
# This requires the GitHub CLI project scope: gh auth refresh -s project
gh project item-add 3 --owner OWNER --url ISSUE_URL

# Set the issue's Project Status field.
gh project item-edit 3 --owner OWNER --url ISSUE_URL \
  --field "Status" --value "In Progress"

# Append a receipt comment (receipt.md contains the contract's receipt format).
gh issue comment ISSUE_NUMBER --repo OWNER/REPO --body-file receipt.md

# Or generate and append a receipt using the helper in this repository.
scripts/gh-receipt.sh --repo OWNER/REPO --issue ISSUE_NUMBER \
  --role worker --who "Harness B, model Y" --base main \
  --result "commit 8c41d07e5b2f9a14c3d6e7f8091a2b3c4d5e6f70" \
  --did "Implemented the scoped change." --checks "pytest -q → 22 passed" \
  --state "implemented=yes verified=no published=n/a deployed=n/a"
```

The helper only appends a formatted receipt; it does not set Project status, validate grants, or authorize actions. Authenticate with `gh auth login` as the intended identity before running these commands. Adding Project items requires the CLI's `project` authorization scope (`gh auth refresh -s project`). Keep credentials out of shell history and files. Check `gh project --help` for the installed CLI version's Project commands and flags.
