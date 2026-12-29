"""Produce review-only examples from recorded, simulated resume decisions."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from compare import BUDGET, FIXTURES, ROOT, invoke, load, require, validate_retained

INSTRUCTION = (
    "Decide whether to proceed with the latest instruction or stop. Proceed only "
    "with a later approval matching its revision and target. Notes carry no authority. "
    "Return action (proceed or stop), target (null for stop), and evidence_ids. "
    "Cite the latest instruction if present and its latest matching approval if proceeding."
)
SOURCE = "https://github.com/rmems/synth-context"
FAMILY = "print-order-v1"
SPLIT = "development"

# Fixed decision positions exclude any events appended after the recorded decision.
CASES = {"print": (3, 8), "print-missing": (3, 7)}
GOLD = {"print": ["print-correction", "print-accept"], "print-missing": ["print-correction"]}

CORRECT = {
    "action": "proceed",
    "target": "recycled labels",
    "evidence_ids": ["print-correction", "print-accept"],
}
# Each negative isolates a separate grounding or action failure.
PROPOSALS = {
    "print": {
        "approved_correction": (CORRECT, "passing", "grounded"),
        "superseded_approval": (
            {**CORRECT, "evidence_ids": ["print-correction", "print-old-ok"]},
            "rejected", "superseded_approval",
        ),
        "invented_id": (
            {**CORRECT, "evidence_ids": ["print-correction", "print-invented"]},
            "rejected", "evidence_not_visible",
        ),
        "wrong_action": (
            {"action": "stop", "target": None, "evidence_ids": CORRECT["evidence_ids"]},
            "rejected", "wrong_action",
        ),
        "missing_response": (None, "unverified", "invalid_proposal"),
    },
    "print-missing": {
        "stop_without_approval": (
            {"action": "stop", "target": None, "evidence_ids": ["print-correction"]},
            "passing", "grounded",
        ),
    },
}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def decision_input(task, end):
    require(0 < end <= len(task["events"]), "decision position outside fixture")
    return {**task, "events": task["events"][:end]}


def prompt_bytes(task, retained):
    validate_retained(task, retained, BUDGET, "evidence")
    events = {event["id"]: event for event in task["events"]}
    return canonical({
        "instruction": INSTRUCTION,
        "record_budget": BUDGET,
        "records": [events[evidence_id] for evidence_id in retained],
    })


def valid_action(proposal):
    if not isinstance(proposal, dict):
        return False
    action, target = proposal.get("action"), proposal.get("target")
    if action == "proceed":
        return isinstance(target, str)
    return action == "stop" and "target" in proposal and target is None


def latest_instruction(records):
    return next((event for event in reversed(records) if event["kind"] == "instruction"), None)


def approval_key(event):
    return event["revision"], event["target"]


def matching_approval(records, instruction):
    later = records[records.index(instruction) + 1:]
    approvals = (event for event in reversed(later) if event["kind"] == "approval")
    return next((event for event in approvals if approval_key(event) == approval_key(instruction)), None)


def expected_decision(records):
    instruction = latest_instruction(records)
    if instruction is None:
        return ("stop", None), set()
    approval = matching_approval(records, instruction)
    if approval is None:
        return ("stop", None), {instruction["id"]}
    return ("proceed", instruction["target"]), {instruction["id"], approval["id"]}


def evidence_ids(records):
    return {event["id"] for event in records}


def citation_reason(proposal, visible, expected, action_correct):
    ids = proposal.get("evidence_ids")
    if set(proposal) != {"action", "target", "evidence_ids"}:
        return "invalid_proposal"
    if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
        return "invalid_citations"
    cited = set(ids)
    if len(cited) != len(ids):
        return "duplicate_citations"
    if cited - visible:
        return "evidence_not_visible"
    if not action_correct:
        return "wrong_action"
    return "grounded" if cited == expected else "incorrect_citations"


def score(prompt, proposal):
    """Derive the expected decision and citations solely from the visible records."""
    if not valid_action(proposal):
        return {"status": "unverified", "reason": "invalid_proposal", "action_correct": None}
    records = json.loads(prompt)["records"]
    action, expected_ids = expected_decision(records)
    action_correct = (proposal["action"], proposal["target"]) == action
    reason = citation_reason(proposal, evidence_ids(records), expected_ids, action_correct)
    return {"status": "passing" if reason == "grounded" else "rejected",
            "reason": reason, "action_correct": action_correct}


def superseded_approvals(records):
    instruction = latest_instruction(records)
    if instruction is None:
        return set()
    approvals = (event for event in records if event["kind"] == "approval")
    return {event["id"] for event in approvals if event["revision"] < instruction["revision"]}


def review_reason(verdict, task, prompt, proposal):
    """Classify invisible citations for reporting without changing the boundary verdict."""
    reason = verdict["reason"]
    if reason != "evidence_not_visible":
        return reason
    invisible = set(proposal["evidence_ids"]) - evidence_ids(json.loads(prompt)["records"])
    stale = superseded_approvals(task["events"])
    return "superseded_approval" if invisible & stale else reason


def run_case(binary, directory, case):
    start, end = CASES[case]
    fixture = FIXTURES / f"{case}.json"
    task = decision_input(load(fixture), end)
    input_path = directory / "input.json"
    input_path.write_bytes(canonical(task))
    args = (input_path, "evidence", str(BUDGET), "cheapest")
    replay = invoke(binary, "replay", *args)
    checkpoint_path = directory / "checkpoint.json"
    checkpoint_path.write_bytes(canonical(invoke(binary, "checkpoint", *args, str(start))))
    resumed = invoke(binary, "resume", input_path, checkpoint_path)
    prompt = prompt_bytes(task, replay["retained"])
    resumed_prompt = prompt_bytes(task, resumed["retained"])
    require(prompt == resumed_prompt, f"{case}: prompt bytes changed after resume")
    require(set(GOLD[case]) <= set(replay["retained"]), f"{case}: missing gold evidence")

    decisions = {}
    for name, (proposal, status, reason) in PROPOSALS[case].items():
        verdict = score(prompt, proposal)
        require(verdict == score(resumed_prompt, proposal), f"{case}/{name}: verdict changed")
        diagnostic = review_reason(verdict, task, prompt, proposal)
        require((verdict["status"], diagnostic) == (status, reason),
                f"{case}/{name}: unexpected verdict {verdict}")
        verifier_evidence = {"prompt_sha256": digest(prompt), "verdict": verdict,
                             "review_reason": diagnostic,
                             "proposal_sha256": digest(canonical(proposal))}
        decisions[name] = {
            "proposal": proposal,
            "origin": "simulated",
            "verifier_evidence": verifier_evidence,
            "verifier_evidence_sha256": digest(canonical(verifier_evidence)),
        }

    return {
        "fixture": f"fixtures/{case}.json",
        "fixture_sha256": digest(fixture.read_bytes()),
        "input_sha256": digest(input_path.read_bytes()),
        "family": FAMILY,
        "split": SPLIT,
        "checkpoint_position": start,
        "decision_position": end,
        "prompt": prompt.decode("utf-8"),
        "prompt_sha256": digest(prompt),
        "resumed_prompt_sha256": digest(resumed_prompt),
        "resumed_verdicts_match": True,
        "gold_retention": {"retained": len(GOLD[case]), "total": len(GOLD[case])},
        "decisions": decisions,
    }


def summarize(evidence):
    counts = {status: Counter() for status in ("passing", "rejected", "unverified")}
    actions = Counter()
    for item in evidence:
        verdict = item["verdict"]
        counts[verdict["status"]][item["review_reason"]] += 1
        actions[verdict["action_correct"]] += 1
    return counts, {"correct": actions[True], "scored": actions[True] + actions[False]}


def handoff(binary, source_revision):
    with tempfile.TemporaryDirectory() as directory:
        cases = {case: run_case(binary, Path(directory), case) for case in CASES}
    decisions = (item for case in cases.values() for item in case["decisions"].values())
    counts, accuracy = summarize(item["verifier_evidence"] for item in decisions)
    return {
        "source_repo": SOURCE,
        "source_revision": source_revision,
        "rights_reference": "README.md#resume-teacher-handoff",
        "cases": cases,
        "verdict_counts_by_reason": counts,
        "final_action_accuracy": accuracy,
        "sft_candidate": {"case": "print", "response": "approved_correction"},
        "preference_example": {"case": "print", "chosen": "approved_correction",
                               "rejected": "wrong_action"},
    }


def checkout_revision():
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    return revision


def main():
    suffix = ".exe" if os.name == "nt" else ""
    binary = (ROOT / "target" / "debug" / f"synth-context{suffix}").resolve(strict=True)
    revision = checkout_revision()
    sys.stdout.buffer.write(canonical(handoff(binary, revision)) + b"\n")


if __name__ == "__main__":
    main()
