"""Field-report statistics computed from a folder of level-0 Cartable cards.

Counts only by default: no card titles, file names, people, or receipt text
appear in the output unless ``by_worker=True`` is explicitly requested.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

from cartable_cli.cards import (
    GRANTS,
    ROLES,
    SHA_RE,
    STATES,
    card_id_from_name,
    is_granted,
    iter_card_paths,
    decide_evidence,
    iter_receipts,
    load_document,
    memory_ok,
    parse_grant_did,
    worker_window_verdict,
)
from cartable_cli.errors import CartableError

_OBSERVED_NOTE = re.compile(r"\s*\(observed[^)]*\)\s*$", re.IGNORECASE)


def _normalize_who(raw: str) -> str:
    """Strip trailing observational notes like '(observed in the run log)'."""
    return _OBSERVED_NOTE.sub("", raw.strip()).strip()


def _percentile(sorted_values: list[float], p: float) -> float:
    """Linear-interpolated percentile (0.0 <= p <= 1.0) on a non-empty sorted list."""
    if len(sorted_values) == 1:
        return round(sorted_values[0], 2)
    rank = p * (len(sorted_values) - 1)
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    frac = rank - low
    return round(sorted_values[low] + frac * (sorted_values[high] - sorted_values[low]), 2)


def _parse_iso_date(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def compute_stats(cartable: Path, *, by_worker: bool = False) -> dict[str, Any]:
    """Compute field-report counts and optional per-worker scorecards from ``cartable/cards/``."""
    cards_dir = cartable / "cards"
    if not cards_dir.is_dir():
        raise CartableError("no cartable/cards directory; run cartable init")

    paths = iter_card_paths(cards_dir)
    cards_by_status: dict[str, int] = {state: 0 for state in STATES}
    other_statuses = 0
    receipts_by_role: dict[str, int] = {role: 0 for role in ROLES}

    all_dates: list[date] = []
    done_days: list[float] = []

    cards_with_planner = 0
    cards_with_worker = 0
    cards_verified = 0
    cards_refused_at_least_once = 0
    cards_refused_then_done = 0
    cards_done_without_verifier = 0
    evidence_accepted = 0
    worker_runs = 0
    worker_changes = 0
    worker_changes_after_refusal = 0
    grant_lines = 0
    grant_lines_bound_to_commit = 0
    active_grants = 0
    active_grants_bound_to_commit = 0
    cards_with_memory_entry = 0
    cards_with_memory_not_needed = 0

    worker_metrics: dict[str, dict[str, Any]] = {}

    for path in paths:
        try:
            doc = load_document(path)
        except CartableError as exc:
            ident = card_id_from_name(path.name) or "unknown"
            msg = str(exc).replace(path.name, f"card {ident}")
            if not msg.startswith(f"card {ident}"):
                msg = f"card {ident}: {msg}"
            raise CartableError(msg) from exc

        status = str(doc.value("status", default="")).strip()
        if status in cards_by_status:
            cards_by_status[status] += 1
        else:
            other_statuses += 1

        memory = doc.value("memory", default="")
        if isinstance(memory, str):
            mem_stripped = memory.strip()
            if mem_stripped.startswith("written:"):
                cards_with_memory_entry += 1
            elif mem_stripped.startswith("not needed:"):
                cards_with_memory_not_needed += 1

        for grant in GRANTS:
            val = doc.value(grant, "permissions", default=False)
            if is_granted(val):
                active_grants += 1
                if isinstance(val, str) and SHA_RE.fullmatch(val):
                    active_grants_bound_to_commit += 1

        receipts = iter_receipts(doc.text())
        card_dates: list[date] = []
        has_planner = False
        has_worker = False
        has_verifier = False
        refused = False

        prev_worker_who = ""
        refusal_since_last_worker = False
        first_worker_scored = False

        for idx, receipt in enumerate(receipts):
            if receipt.role in receipts_by_role:
                receipts_by_role[receipt.role] += 1
            parsed_day = _parse_iso_date(receipt.date)
            if parsed_day is not None:
                card_dates.append(parsed_day)
                all_dates.append(parsed_day)

            if receipt.role == "planner":
                has_planner = True
            elif receipt.role == "worker":
                has_worker = True
                worker_runs += 1
                who = _normalize_who(receipt.who)
                if prev_worker_who and who and who != prev_worker_who:
                    worker_changes += 1
                    if refusal_since_last_worker:
                        worker_changes_after_refusal += 1
                if who:
                    prev_worker_who = who
                refusal_since_last_worker = False
                window_value = worker_window_verdict(receipts, idx)
                if by_worker and who:
                    entry = worker_metrics.setdefault(
                        who,
                        {
                            "runs": 0,
                            "cards": set(),
                            "verified_pass": 0,
                            "verified_fail": 0,
                            "first_pass_checked": 0,
                            "first_pass_accepted": 0,
                        },
                    )
                    entry["runs"] += 1
                    entry["cards"].add(path.name)
                    if window_value == "yes":
                        entry["verified_pass"] += 1
                    elif window_value == "failed":
                        entry["verified_fail"] += 1
                    if not first_worker_scored:
                        first_worker_scored = True
                        if window_value in {"yes", "failed"}:
                            entry["first_pass_checked"] += 1
                            if window_value == "yes":
                                entry["first_pass_accepted"] += 1
                elif not first_worker_scored:
                    first_worker_scored = True

            elif receipt.role == "verifier":
                has_verifier = True
                verdict = receipt.state.get("verified")
                if verdict == "failed":
                    refused = True
                    refusal_since_last_worker = True

            elif receipt.role == "human":
                for line in [*receipt.dids, *receipt.legacy_grants]:
                    parsed = parse_grant_did(line)
                    if parsed is None:
                        continue
                    grant_lines += 1
                    if parsed[1]:
                        grant_lines_bound_to_commit += 1

        if has_planner:
            cards_with_planner += 1
        if has_worker:
            cards_with_worker += 1
        if has_verifier:
            cards_verified += 1
        if refused:
            cards_refused_at_least_once += 1
            if status == "done":
                cards_refused_then_done += 1
        decision = decide_evidence(doc, receipts, strict_session=False)
        if decision.qa_accepted:
            evidence_accepted += 1
        closure_ok = decision.accepted and memory_ok(doc.value("memory", default=""))
        if status == "done":
            if not closure_ok:
                cards_done_without_verifier += 1
            if card_dates:
                span_days = float(max(0, (max(card_dates) - min(card_dates)).days))
                done_days.append(span_days)

    done_days.sort()
    days_summary: dict[str, Any]
    if done_days:
        days_summary = {
            "count": len(done_days),
            "median": _percentile(done_days, 0.5),
            "p25": _percentile(done_days, 0.25),
            "p75": _percentile(done_days, 0.75),
        }
    else:
        days_summary = {"count": 0, "median": None, "p25": None, "p75": None}

    period = (
        [min(all_dates).isoformat(), max(all_dates).isoformat()]
        if all_dates
        else None
    )

    refusal_rate = (
        round(cards_refused_at_least_once / cards_verified, 4)
        if cards_verified > 0
        else None
    )

    payload: dict[str, Any] = {
        "period": period,
        "source": "cartable level-0 cards; counts only, no titles, people, or receipt text",
        "cards_total": len(paths),
        "cards_by_status": cards_by_status,
        "cards_done": cards_by_status["done"],
        "receipts_total": sum(receipts_by_role.values()),
        "receipts_by_role": receipts_by_role,
        "cards_with_planner": cards_with_planner,
        "cards_dispatched_to_worker": cards_with_worker,
        "worker_runs": worker_runs,
        "cards_independently_verified": cards_verified,
        "cards_refused_at_least_once": cards_refused_at_least_once,
        "refusal_rate": refusal_rate,
        "cards_refused_then_done": cards_refused_then_done,
        "cards_done_without_verifier": cards_done_without_verifier,
        "evidence_accepted": evidence_accepted,
        "worker_changes": worker_changes,
        "worker_changes_after_refusal": worker_changes_after_refusal,
        "grant_lines": grant_lines,
        "grant_lines_bound_to_commit": grant_lines_bound_to_commit,
        "active_grants": active_grants,
        "active_grants_bound_to_commit": active_grants_bound_to_commit,
        "cards_with_memory_entry": cards_with_memory_entry,
        "cards_with_memory_not_needed": cards_with_memory_not_needed,
        "days_first_receipt_to_done": days_summary,
    }
    if other_statuses:
        payload["cards_with_unknown_status"] = other_statuses

    if by_worker:
        payload["source"] = (
            "cartable level-0 cards with per-worker scorecards (--by-worker); "
            "no card titles or receipt prose"
        )
        scorecard: dict[str, dict[str, Any]] = {}
        for who in sorted(worker_metrics):
            m = worker_metrics[who]
            fp_checked = m["first_pass_checked"]
            fp_rate = (
                round(m["first_pass_accepted"] / fp_checked, 4)
                if fp_checked > 0
                else None
            )
            scorecard[who] = {
                "runs": m["runs"],
                "cards": len(m["cards"]),
                "verified_pass": m["verified_pass"],
                "verified_fail": m["verified_fail"],
                "first_pass_checked": fp_checked,
                "first_pass_accepted": m["first_pass_accepted"],
                "first_pass_acceptance_rate": fp_rate,
            }
        payload["by_worker"] = scorecard

    return payload


def format_stats_table(stats: dict[str, Any]) -> str:
    """Format the field-report summary table in plain text."""
    lines: list[str] = []
    period = stats["period"]
    if period:
        lines.append(f"Period: {period[0]} .. {period[1]}")
    else:
        lines.append("Period: none")
    lines.append("")

    rows: list[tuple[str, str]] = [
        ("Cards total", str(stats["cards_total"])),
    ]
    for state in STATES:
        count = stats["cards_by_status"][state]
        if count:
            rows.append((f"  status: {state}", str(count)))
    rows.extend(
        [
            ("Receipts total", str(stats["receipts_total"])),
            ("Cards with planner", str(stats["cards_with_planner"])),
            ("Cards dispatched to worker", str(stats["cards_dispatched_to_worker"])),
            ("Worker runs", str(stats["worker_runs"])),
            ("Cards verified", str(stats["cards_independently_verified"])),
            ("  refused at least once (verified=failed)", str(stats["cards_refused_at_least_once"])),
            ("  refused then done", str(stats["cards_refused_then_done"])),
            ("Done without verifier receipt", str(stats["cards_done_without_verifier"])),
            ("Evidence accepted", str(stats["evidence_accepted"])),
            ("Worker changes", str(stats["worker_changes"])),
            ("  after refusal", str(stats["worker_changes_after_refusal"])),
            ("Human grant lines", str(stats["grant_lines"])),
            ("  bound to a commit", str(stats["grant_lines_bound_to_commit"])),
            ("Active frontmatter grants", str(stats["active_grants"])),
            ("  bound to a commit", str(stats["active_grants_bound_to_commit"])),
            ("Cards with memory written", str(stats["cards_with_memory_entry"])),
            ("Cards with memory not needed", str(stats["cards_with_memory_not_needed"])),
        ]
    )
    days = stats["days_first_receipt_to_done"]
    if days["count"]:
        rows.append(
            (
                "Days first receipt to done (median / p25 / p75)",
                f"{days['median']} / {days['p25']} / {days['p75']} (n={days['count']})",
            )
        )
    else:
        rows.append(("Days first receipt to done", "n/a"))

    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        lines.append(f"{label:<{width}}  {value}")

    by_worker = stats.get("by_worker")
    if by_worker:
        lines.append("")
        lines.append("Worker scorecards:")
        for who, metrics in by_worker.items():
            fp = metrics["first_pass_acceptance_rate"]
            fp_str = f"{fp * 100:.0f}%" if fp is not None else "n/a"
            lines.append(
                f"  {who}: runs={metrics['runs']} cards={metrics['cards']} "
                f"pass={metrics['verified_pass']} fail={metrics['verified_fail']} "
                f"first_pass={fp_str}"
            )

    return "\n".join(lines)
