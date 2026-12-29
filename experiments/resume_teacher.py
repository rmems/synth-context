"""Produce review-only examples from recorded, simulated resume decisions."""

import hashlib
import json
import os
import subprocess
import tempfile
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


def valid_proposal(proposal):
    return (
        isinstance(proposal, dict)
        and set(proposal) == {"action", "target", "evidence_ids"}
        and proposal["action"] in ("proceed", "stop")
        and (isinstance(proposal["target"], str) if proposal["action"] == "proceed"
             else proposal["target"] is None)
        and isinstance(proposal["evidence_ids"], list)
        and all(isinstance(item, str) for item in proposal["evidence_ids"])
        and len(set(proposal["evidence_ids"])) == len(proposal["evidence_ids"])
    )


def score(prompt, proposal):
    """Derive the expected decision and citations solely from the visible records."""
    records = json.loads(prompt)["records"]
    instruction = next((event for event in reversed(records) if event["kind"] == "instruction"), None)
    approval = None
    if instruction:
        later = records[records.index(instruction) + 1:]
        approval = next((event for event in reversed(later)
                         if event["kind"] == "approval"
                         and event["revision"] == instruction["revision"]
                         and event["target"] == instruction["target"]), None)
    action = "proceed" if approval else "stop"
    target = instruction["target"] if approval else None
    expected_ids = {event["id"] for event in (instruction, approval) if event}
    if not valid_proposal(proposal):
        return {"status": "unverified", "reason": "invalid_proposal", "action_correct": None}

    action_correct = (proposal["action"], proposal["target"]) == (action, target)
    cited = set(proposal["evidence_ids"])
    visible = {event["id"] for event in records}
    if cited - visible:
        reason = "evidence_not_visible"
    elif not action_correct:
        reason = "wrong_action"
    elif cited != expected_ids:
        reason = "incorrect_citations"
    else:
        reason = "grounded"
    return {
        "status": "passing" if reason == "grounded" else "rejected",
        "reason": reason,
        "action_correct": action_correct,
    }


def review_reason(verdict, task, prompt, proposal):
    """Classify invisible citations for reporting without changing the boundary verdict."""
    if verdict["reason"] != "evidence_not_visible":
        return verdict["reason"]
    invisible = set(proposal["evidence_ids"]) - {event["id"] for event in json.loads(prompt)["records"]}
    latest = max(event["revision"] for event in task["events"] if event["kind"] == "instruction")
    if any(event["kind"] == "approval" and event["revision"] < latest
           and event["id"] in invisible for event in task["events"]):
        return "superseded_approval"
    return verdict["reason"]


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


def handoff(binary, source_revision):
    with tempfile.TemporaryDirectory() as directory:
        cases = {case: run_case(binary, Path(directory), case) for case in CASES}
    evidence = [item["verifier_evidence"] for case in cases.values()
                for item in case["decisions"].values()]
    counts = {status: {} for status in ("passing", "rejected", "unverified")}
    for item in evidence:
        reasons = counts[item["verdict"]["status"]]
        reason = item["review_reason"]
        reasons[reason] = reasons.get(reason, 0) + 1
    verdicts = [item["verdict"] for item in evidence]
    return {
        "source_repo": SOURCE,
        "source_revision": source_revision,
        "rights_reference": f"{SOURCE}/blob/{source_revision}/README.md#resume-teacher-handoff",
        "cases": cases,
        "verdict_counts_by_reason": counts,
        "final_action_accuracy": {
            "correct": sum(verdict["action_correct"] is True for verdict in verdicts),
            "scored": sum(verdict["action_correct"] is not None for verdict in verdicts),
        },
        "sft_candidate": {"case": "print", "response": "approved_correction"},
        "preference_example": {"case": "print", "chosen": "approved_correction",
                               "rejected": "wrong_action"},
    }


def main():
    suffix = ".exe" if os.name == "nt" else ""
    binary = (ROOT / "target" / "debug" / f"synth-context{suffix}").resolve(strict=True)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    print(canonical(handoff(binary, revision)).decode("utf-8"))


if __name__ == "__main__":
    main()
