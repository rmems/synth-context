"""Offline comparison against a fixture answer key never passed to Rust."""

import argparse
import json
import os
import subprocess  # nosec B404: launches only the locally built fixture runner
import tempfile
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
BUDGET = 2


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_lineage(cases):
    """Derive lineage from authoritative instruction payloads, excluding IDs and notes."""
    split_by_lineage = {}
    lineage_by_payload = {}
    payload_by_lineage = {}
    ids_by_split = {}
    names = set()
    for key, path, task in cases:
        require(path.stem not in names, f"duplicate case: {path.name}")
        names.add(path.stem)
        lineage = key["lineage"]
        split = key["split"]
        payload = tuple(
            (event["revision"], event["target"], event["review"])
            for event in task["events"]
            if event["kind"] == "instruction"
        )
        require(split_by_lineage.setdefault(lineage, split) == split, f"split overlap: {lineage}")
        require(lineage_by_payload.setdefault(payload, lineage) == lineage, "relabeled lineage")
        require(payload_by_lineage.setdefault(lineage, payload) == payload, "lineage payload drift")
        event_ids = {event["id"] for event in task["events"]}
        ids_by_split.setdefault(split, set()).update(event_ids)
        require(set(key["gold"]) <= event_ids, f"unknown gold evidence in {path.name}")
    require(set(ids_by_split) == {"development", "holdout"}, "both frozen splits are required")
    require(ids_by_split["development"].isdisjoint(ids_by_split["holdout"]), "evidence ID overlap")


def invoke(binary: Path, *args: str | Path):
    # The executable is resolved from this checkout and the arguments come from local fixtures.
    # nosemgrep: dangerous-subprocess-use-audit
    completed = subprocess.run(  # nosec B603: fixed local runner, fixture arguments, no shell
        [binary, *args], check=True, capture_output=True, text=True,
    )
    return json.loads(completed.stdout)


def validate_retained(task, retained, budget, selection):
    positions = {event["id"]: i for i, event in enumerate(task["events"])}
    require(len(retained) <= budget, "retained evidence exceeded budget")
    indices = [positions[item] for item in retained]
    require(indices == sorted(set(indices)), "retained evidence must be unique and ordered")

    if selection == "full":
        require(retained == list(positions), "full context must retain the entire event stream")
    if selection == "tail":
        start = max(0, len(positions) - budget)
        require(retained == list(positions)[start:], "tail must retain the final budgeted records")


def score(key, task, result, routing):
    action = result["action"]
    matched = len(set(key["gold"]).intersection(result["retained"]))
    if action["kind"] == "abstain":
        reason = action["reason"]
        return matched, reason == key.get("reason"), {"credits": 0, "latency_ms": 0}, reason
    require(action["kind"] == "proceed", f"{key['case']}: unknown action kind")
    return matched, correct_route(key, task, action, routing), action["resources"], "-"


def correct_route(key, task, action, routing):
    route_id = action["route"]
    route = next((route for route in task["routes"] if route["id"] == route_id), None)
    require(route is not None, f"{key['case']}: unknown route {route_id!r}")
    resources = action["resources"]
    require(resources == route["resources"], "incorrect resource accounting")
    require(all(resources[unit] <= limit for unit, limit in task["limits"].items()),
            "route exceeded a resource limit")
    return (action["target"], route_id) == (key.get("target"), key.get(routing))


def compare_case(binary, case, checkpoint_file):
    key, path, task = case
    strategies = (("full", len(task["events"])), ("tail", BUDGET), ("evidence", BUDGET))
    count = 0
    for (selection, budget), routing in product(strategies, ("cheapest", "fastest")):
        args = (path, selection, str(budget), routing)
        result = invoke(binary, "replay", *args)
        checkpoint = invoke(binary, "checkpoint", *args, str(key["checkpoint"]))
        checkpoint_file.write_text(json.dumps(checkpoint), encoding="utf-8")
        resumed = invoke(binary, "resume", path, checkpoint_file)
        require(result == resumed, f"{key['case']} changed after resume: {selection}/{routing}")
        validate_retained(task, result["retained"], budget, selection)
        matched, correct, resources, reason = score(key, task, result, routing)
        expected = len(key["gold"])
        if selection != "tail":
            require(correct and matched == expected, f"{key['case']} failed: {selection}/{routing}")
        print(key["split"], key["case"], selection, routing, f"{matched}/{expected}",
              int(correct), resources["credits"], resources["latency_ms"], reason,
              ",".join(result["retained"]))
        count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    suffix = ".exe" if os.name == "nt" else ""
    binary = (ROOT / "target" / "debug" / f"synth-context{suffix}").resolve(strict=True)
    cases = []
    for key in load(FIXTURES / "answer-key.json"):
        path = FIXTURES / (key["case"] + ".json")
        cases.append((key, path, load(path)))
    validate_lineage(cases)
    print("split case retention routing gold action credits latency_ms rejection retained_ids")
    with tempfile.TemporaryDirectory() as directory:
        checkpoint_file = Path(directory) / "checkpoint.json"
        checked = sum(compare_case(binary, case, checkpoint_file) for case in cases)
    print(f"{checked} uninterrupted/resumed pairs matched; lineage checks passed")


if __name__ == "__main__":
    main()
