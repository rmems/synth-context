"""Replay small multi-document packs and score responses against a separate key."""

import argparse
import json
import platform
import re
import sys
from collections import Counter
from pathlib import Path

from resume_teacher import canonical, checkout_revision, digest

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "fixtures" / "multi-document"
BUDGET = 2
SOURCES = {
    "access-correction-v1": ("plan", "permit"),
    "capacity-reconciliation-v1": ("quota", "reservations"),
}
ANSWER_FIELDS = ("status", "value", "reason")
RESPONSE_FIELDS = (*ANSWER_FIELDS, "evidence_ids")
RESPONSE_FORMAT = (
    f"Return a JSON object with exactly these fields: {', '.join(RESPONSE_FIELDS)}. "
    "Use status resolved or abstain, value null on abstention, and reason null "
    "on resolution or missing_primary or missing_support on abstention. "
    "Use an array of unique document ID strings for evidence_ids. Cite only "
    "the visible latest primary document and its matching support if used. "
    "Use an empty array if no primary document is visible."
)


def select_documents(case):
    primary, support = SOURCES[case["family"]]
    documents = case["documents"]
    ranked = sorted(
        (doc for doc in documents if doc["source"] in (primary, support)),
        key=lambda doc: (doc["revision"], doc["source"] == primary),
        reverse=True,
    )
    kept = {doc["id"] for doc in ranked[:BUDGET]}
    return [doc for doc in documents if doc["id"] in kept]


def project(case, strategy):
    documents = case["documents"]
    budget = len(documents) if strategy == "full_reference" else BUDGET
    if strategy == "full_at_budget" and len(documents) > budget:
        return None
    if strategy == "tail":
        documents = documents[-budget:]
    elif strategy == "selection":
        documents = select_documents(case)
    elif strategy not in ("full_reference", "full_at_budget"):
        raise ValueError(f"Unknown strategy {strategy}")
    return {
        "question": case["question"],
        "response_format": RESPONSE_FORMAT,
        "document_budget": budget,
        "documents": documents,
    }


def response(status, value, reason, documents):
    return {
        "status": status,
        "value": value,
        "reason": reason,
        "evidence_ids": [doc["id"] for doc in documents],
    }


def latest_document(documents, source):
    return max(
        (doc for doc in documents if doc["source"] == source),
        key=lambda doc: doc["revision"],
        default=None,
    )


def matching_support(documents, source, primary):
    for doc in documents:
        if (doc["source"], doc["revision"]) == (source, primary["revision"]):
            return doc
    return None


def resolved_value(source, primary, support):
    if source == "plan":
        return primary if primary == support else None
    return primary - support


def simulate(family, prompt):
    """Run a deterministic baseline using only the visible documents."""
    primary_source, support_source = SOURCES[family]
    documents = prompt["documents"]
    primary = latest_document(documents, primary_source)
    if primary is None:
        return response("abstain", None, "missing_primary", [])
    support = matching_support(documents, support_source, primary)
    if support is not None:
        value = resolved_value(primary_source, primary["claim"], support["claim"])
        if value is not None:
            return response("resolved", value, None, [primary, support])
    return response("abstain", None, "missing_support", [primary])


def answer_fields(proposal):
    if not isinstance(proposal, dict):
        return None
    if not set(ANSWER_FIELDS).issubset(proposal):
        return None
    if proposal["status"] not in ("resolved", "abstain"):
        return None
    return {field: proposal[field] for field in ANSWER_FIELDS}


def answer_rejection(answer, expected):
    if (answer["status"], expected["reason"]) == ("resolved", "missing_support"):
        return "false_success_missing_decisive_evidence"
    return "wrong_answer"


def citation_rejections(citations, visible, evidence):
    if not isinstance(citations, list):
        return ["invalid_citation_payload"]
    if any(not isinstance(item, str) for item in citations):
        return ["invalid_citation_payload"]
    cited = set(citations)
    problems = {
        "citation_not_visible": cited - visible,
        "missing_decisive_citation": evidence - cited,
        "non_decisive_citation": (cited & visible) - evidence,
        "duplicate_citation": len(cited) != len(citations),
    }
    return [reason for reason, present in problems.items() if present]


def grade_proposal(proposal, expected, visible, evidence):
    if proposal is None:
        return None, "unverified", ["missing_proposal"]
    answer = answer_fields(proposal)
    if answer is None:
        return None, "unverified", ["invalid_proposal"]
    correct = canonical(answer) == canonical(expected)
    if set(proposal) != set(RESPONSE_FIELDS):
        return correct, "rejected", ["invalid_proposal"]
    reasons = [] if correct else [answer_rejection(answer, expected)]
    reasons.extend(citation_rejections(proposal["evidence_ids"], visible, evidence))
    return correct, "rejected" if reasons else "passing", reasons or ["grounded"]


def verify(prompt, key, proposal):
    """Grade against the frozen oracle and require visible decisive citations."""
    visible = {doc["id"] for doc in prompt["documents"]}
    evidence = set(key["evidence"])
    correct, verdict, reasons = grade_proposal(proposal, key["answer"], visible, evidence)
    return {
        "retained_evidence": sorted(visible & evidence),
        "required_evidence": sorted(evidence),
        "answer_correct": correct,
        "verdict": verdict,
        "reasons": reasons,
    }


def authored_proposals(case, selected_prompt):
    """Offer a false completion that treats a revised claim as sufficient."""
    primary, _ = SOURCES[case["family"]]
    revised = latest_document(selected_prompt["documents"], primary)
    return {
        "unsupported_success": response("resolved", revised["claim"], None, [revised]),
        "missing_response": None,
    }


def check_unique_case_fields(cases):
    for field in ("id", "seed", "lineage"):
        values = {case[field] for case in cases}
        if len(values) != len(cases):
            raise ValueError(f"Duplicate {field}")


def check_document_ids(cases, keys):
    seen = set()
    for case in cases:
        ids = [doc["id"] for doc in case["documents"]]
        unique = set(ids)
        if len(unique) != len(ids) or seen.intersection(unique):
            raise ValueError(f"Overlapping document IDs in {case['id']}")
        seen.update(unique)
        if not set(keys[case["id"]]["evidence"]) <= unique:
            raise ValueError(f"Unknown oracle evidence in {case['id']}")


def checked_inputs(cases, keys):
    check_unique_case_fields(cases)
    if set(keys) != {case["id"] for case in cases}:
        raise ValueError("Oracle and case IDs differ")
    check_document_ids(cases, keys)
    splits = {family: Counter() for family in SOURCES}
    for case in cases:
        splits[case["family"]][case["split"]] += 1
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


def record_counts(run):
    if "proposals" not in run:
        return {"over_budget": 1}
    baseline = run["proposals"]["visible_document_baseline"]["verification"]
    counts = Counter({
        "scored": 1,
        "answer_correct": int(baseline["answer_correct"]),
        "evidence_retained": len(baseline["retained_evidence"]),
        "evidence_required": len(baseline["required_evidence"]),
    })
    counts.update(proposal["verification"]["verdict"] for proposal in run["proposals"].values())
    return counts


def evaluate_pack(cases, keys):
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
            counts[case["family"]].setdefault(strategy, Counter()).update(record_counts(run))
    return records, counts


def bundle(source_revision):
    if re.fullmatch(r"[0-9a-f]{40}", source_revision) is None:
        raise ValueError("Expected a full Git SHA-1 source revision")
    files = {name: (PACK / f"{name}.json").read_bytes() for name in ("cases", "answer-key")}
    cases, keys = (json.loads(files[name]) for name in ("cases", "answer-key"))
    splits = checked_inputs(cases, keys)
    records, counts = evaluate_pack(cases, keys)
    output = {
        "version": 1,
        "source_repository": "https://github.com/rmems/synth-context",
        "source_revision": source_revision,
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-revision", required=True, help="Full Git commit of the checkout")
    args = parser.parse_args()
    revision = checkout_revision()
    if args.source_revision != revision:
        parser.error(f"--source-revision must match fixture checkout HEAD ({revision})")
    sys.stdout.buffer.write(canonical(bundle(revision)) + b"\n")


if __name__ == "__main__":
    main()
