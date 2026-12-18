---
id: "0000"
status: draft          # draft | ready | in_progress | review | human_review | blocked | done
repo: ""
base: ""               # branch or commit the work starts from
owner: ""              # person driving this card; empty until claimed
roles:                 # harness and model, or a person
  orchestrator: ""
  planner: ""
  worker: ""
  verifier: ""
permissions:           # granted by a human only
  implement: false
  push: false
  merge: false         # may be bound to a commit: "abc1234"
  deploy: false        # requires the Rollback section below
  publish: false
budget: ""             # e.g. "2 hours, 2 retries, then human_review"
links: []
memory: ""             # when closing: "written: <link>" or "not needed: <reason>"
---

## Outcome

<!-- The observable result, in one or two sentences. -->

## Scope

In:
-

Out:
-

## Acceptance

- [ ]
- [ ]

## Context

<!-- What an agent needs to start without the conversation that created this card. No secrets. -->

## Rollback

<!-- Required if deploy is granted. How to undo the change on the running system. -->

## Decisions

<!-- YYYY-MM-DD — decision — reason -->

## Receipts

<!--
### Receipt — <planner|worker|verifier|orchestrator|human> — YYYY-MM-DD
- Who: <harness / model / person, as observed in the run>
- Session: <session or thread id>
- Base: <branch or commit>   Result: <commit, PR, artifact>
- Did: <two lines>
- Checks: <command → result>
- State: implemented=no verified=no published=n/a deployed=n/a
- Unknown: <what was not measured>
- Limits and follow-ups: <…>

Omit Session if the id is unavailable. With --strict-session, the last worker
and the verifier reporting verified=yes must record different ids.
State values: yes | no | failed | unknown | n/a
-->
