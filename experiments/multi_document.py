"""Replay small multi-document packs and score responses against a separate key."""

import json
import platform
import subprocess
import sys
from collections import Counter
from pathlib import Path

from resume_teacher import canonical, digest

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "fixtures" / "multi-document"
BUDGET = 2
SOURCES = {
    "access-correction-v1": ("plan", "permit"),
    "capacity-reconciliation-v1": ("quota", "reservations"),
}
RESPONSE_FORMAT = (
    "Return status (resolved or abstain), value (null on abstention), reason "
    "(null on resolution, missing_primary or missing_support on abstention), "
    "and evidence_ids. Cite the latest primary document and any matching support used."
)


def project(case, strategy):
    documents = case["documents"]
    primary, support = SOURCES[case["family"]]
    if strategy == "full_reference":
        budget = len(documents)
        retained = documents
    elif strategy == "full_at_budget":
        # A full-context prompt is only feasible if every document fits.
        if len(documents) > BUDGET:
            return None
        budget = BUDGET
        retained = documents
    elif strategy == "tail":
        budget = BUDGET
        retained = documents[-budget:]
    elif strategy == "selection":
        budget = BUDGET
        ranked = sorted(
            (doc for doc in documents if doc["source"] in (primary, support)),
            key=lambda doc: (doc["revision"], doc["source"] == primary),
            reverse=True,
        )
        kept = {doc["id"] for doc in ranked[:budget]}
        retained = [doc for doc in documents if doc["id"] in kept]
    else:
        raise ValueError(f"Unknown strategy {strategy}")
    return {
        "question": case["question"],
        "response_format": RESPONSE_FORMAT,
        "document_budget": budget,
        "documents": retained,
    }


def response(status, value, reason, documents):
    return {
        "status": status,
        "value": value,
        "reason": reason,
        "evidence_ids": [doc["id"] for doc in documents],
    }


def simulate(family, prompt):
    """Run a deterministic baseline using only the visible documents."""
    primary_source, support_source = SOURCES[family]
    documents = prompt["documents"]
    primary = max(
        (doc for doc in documents if doc["source"] == primary_source),
        key=lambda doc: doc["revision"],
        default=None,
    )
    if primary is None:
        return response("abstain", None, "missing_primary", [])
    support = next(
        (doc for doc in documents if doc["source"] == support_source
         and doc["revision"] == primary["revision"]),
        None,
    )
    access = primary_source == "plan"
    if support is None or (access and support["claim"] != primary["claim"]):
        return response("abstain", None, "missing_support", [primary])
    value = primary["claim"] if access else primary["claim"] - support["claim"]
    return response("resolved", value, None, [primary, support])


def verify(prompt, key, proposal):
    """Grade against the frozen oracle and require visible decisive citations."""
    visible = {doc["id"] for doc in prompt["documents"]}
    evidence = set(key["evidence"])
    result = {
        "retained_evidence": sorted(visible & evidence),
        "required_evidence": sorted(evidence),
        "answer_correct": None,
        "verdict": "unverified",
        "reasons": [],
    }
    if proposal is None:
        result["reasons"] = ["missing_proposal"]
        return result
    if (
        not isinstance(proposal, dict)
        or set(proposal) != {"status", "value", "reason", "evidence_ids"}
        or proposal["status"] not in ("resolved", "abstain")
        or not isinstance(proposal["evidence_ids"], list)
        or any(type(item) is not str for item in proposal["evidence_ids"])
    ):
        result["reasons"] = ["invalid_proposal"]
        return result

    citations = proposal["evidence_ids"]
    answer = {field: proposal[field] for field in ("status", "value", "reason")}
    correct = canonical(answer) == canonical(key["answer"])
    reasons = []
    if not correct:
        if proposal["status"] == "resolved" and key["answer"]["reason"] == "missing_support":
            reasons.append("false_success_missing_decisive_evidence")
        else:
            reasons.append("wrong_answer")
    if set(citations) - visible:
        reasons.append("citation_not_visible")
    if evidence - set(citations):
        reasons.append("missing_decisive_citation")
    if (set(citations) & visible) - evidence:
        reasons.append("non_decisive_citation")
    if len(citations) != len(set(citations)):
        reasons.append("duplicate_citation")
    return {
        **result,
        "answer_correct": correct,
        "verdict": "rejected" if reasons else "passing",
        "reasons": reasons or ["grounded"],
    }


def authored_proposals(case, selected_prompt):
    """Offer a false completion that treats a revised claim as sufficient."""
    primary, _ = SOURCES[case["family"]]
    revised = next(doc for doc in selected_prompt["documents"] if doc["source"] == primary)
    return {
        "unsupported_success": response("resolved", revised["claim"], None, [revised]),
        "missing_response": None,
    }


def checked_inputs(cases, keys):
    seen = {field: set() for field in ("id", "seed", "lineage")}
    seen_documents = set()
    splits = {family: Counter() for family in SOURCES}
    for case in cases:
        for field, values in seen.items():
            if case[field] in values:
                raise ValueError(f"Duplicate {field}: {case[field]}")
            values.add(case[field])
        ids = [doc["id"] for doc in case["documents"]]
        if len(set(ids)) != len(ids) or seen_documents.intersection(ids):
            raise ValueError(f"Overlapping document IDs in {case['id']}")
        seen_documents.update(ids)
        if not set(keys[case["id"]]["evidence"]) <= set(ids):
            raise ValueError(f"Unknown oracle evidence in {case['id']}")
        splits[case["family"]][case["split"]] += 1
    if set(keys) != seen["id"]:
        raise ValueError("Oracle and case IDs differ")
    if any(counts != {"development": 1, "held-out": 1} for counts in splits.values()):
        raise ValueError("Each versioned family requires one case per split")
    return splits


def evaluate(case, key):
    runs = {}
    for strategy in ("full_reference", "full_at_budget", "tail", "selection"):
        prompt = project(case, strategy)
        if prompt is None:
            runs[strategy] = {"budget": BUDGET, "status": "over_budget"}
            continue
        proposals = {"visible_document_baseline": simulate(case["family"], prompt)}
        if strategy == "selection":
            proposals.update(authored_proposals(case, prompt))
        results = {}
        for name, proposal in proposals.items():
            verdict = verify(prompt, key, proposal)
            results[name] = {
                "origin": "simulated",
                "model_identity": None,
                "response": proposal,
                "response_sha256": digest(canonical(proposal)),
                "verification": verdict,
                "verification_sha256": digest(canonical({"key": key, "verdict": verdict})),
            }
        runs[strategy] = {
            "prompt": prompt,
            "prompt_sha256": digest(canonical(prompt)),
            "proposals": results,
        }
    return runs


def review_candidates(split, run):
    if split != "development":
        return {}
    proposals = run["proposals"]
    positive = "visible_document_baseline"
    negative = "unsupported_success"
    if proposals[positive]["verification"]["verdict"] != "passing":
        return {}
    result = {"sft": positive, "reward": {positive: 1}}
    if proposals[negative]["verification"]["verdict"] == "rejected":
        result["dpo"] = {"chosen": positive, "rejected": negative}
        result["reward"][negative] = 0
    return result


def bundle():
    files = {name: (PACK / f"{name}.json").read_bytes() for name in ("cases", "answer-key")}
    cases, keys = (json.loads(files[name]) for name in ("cases", "answer-key"))
    splits = checked_inputs(cases, keys)
    records = {}
    counts = {family: {} for family in SOURCES}
    for case in cases:
        runs = evaluate(case, keys[case["id"]])
        records[case["id"]] = {
            **{field: case[field] for field in ("family", "split", "seed", "lineage")},
            "input_sha256": digest(canonical(case)),
            "runs": runs,
            "review_candidates": review_candidates(case["split"], runs["selection"]),
        }
        for strategy, run in runs.items():
            stats = counts[case["family"]].setdefault(strategy, Counter())
            if "proposals" not in run:
                stats["over_budget"] += 1
                continue
            baseline = run["proposals"]["visible_document_baseline"]["verification"]
            stats["scored"] += 1
            stats["answer_correct"] += baseline["answer_correct"]
            stats["evidence_retained"] += len(baseline["retained_evidence"])
            stats["evidence_required"] += len(baseline["required_evidence"])
            for proposal in run["proposals"].values():
                stats[proposal["verification"]["verdict"]] += 1

    output = {
        "version": 1,
        "source_repository": "https://github.com/rmems/synth-context",
        "source_revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "environment": {"python": platform.python_version(), "implementation": platform.python_implementation()},
        "fixture_sha256": {name: digest(raw) for name, raw in files.items()},
        "rights": {"reference": "README.md#multi-document-context-packs",
                   "origin": "original fixtures and simulated proposals",
                   "scope": "offline review"},
        "handoff": {"offline_review": "ready", "factory_admission": "blocked"},
        "splits": splits,
        "counts": counts,
        "records": records,
    }
    return {**output, "output_payload_sha256": digest(canonical(output))}


if __name__ == "__main__":
    sys.stdout.buffer.write(canonical(bundle()) + b"\n")
