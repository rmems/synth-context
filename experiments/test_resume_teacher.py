import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from resume_teacher import CORRECT, FIXTURES, canonical, load, prompt_bytes, run_case, score


class ResumeTeacherTest(unittest.TestCase):
    def test_prompt_only_contains_visible_records(self):
        task = load(FIXTURES / "print.json")
        prompt = json.loads(prompt_bytes(task, CORRECT["evidence_ids"]))
        self.assertEqual(set(prompt), {"instruction", "record_budget", "records"})
        self.assertEqual(prompt["records"], [task["events"][2], task["events"][5]])

    def test_run_case_excludes_future_events_from_every_runner_input(self):
        task = load(FIXTURES / "print.json")
        expected = {"events": list(task["events"]), "routes": task["routes"], "limits": task["limits"]}
        task["events"].append({
            "id": "future", "kind": "instruction", "revision": 3,
            "target": "future labels", "review": 1,
        })
        calls = []

        def runner(binary, command, path, *args):
            self.assertEqual(json.loads(path.read_bytes()), expected)
            calls.append(command)
            if command == "checkpoint":
                return {"next": int(args[-1])}
            if command == "resume":
                self.assertEqual(json.loads(args[0].read_bytes()), {"next": 3})
            return {"retained": CORRECT["evidence_ids"]}

        with tempfile.TemporaryDirectory() as directory:
            with patch("resume_teacher.load", return_value=task), patch("resume_teacher.invoke", runner):
                case = run_case(Path("stub"), Path(directory), "print")
        self.assertEqual(calls, ["replay", "checkpoint", "resume"])
        self.assertEqual(case["prompt_sha256"], case["resumed_prompt_sha256"])
        self.assertTrue(case["resumed_verdicts_match"])

    def test_approval_must_match_revision_and_target_and_follow_instruction(self):
        task = load(FIXTURES / "print.json")
        instruction, approval = task["events"][2], task["events"][5]
        scenarios = {
            "stale revision": [instruction, {**approval, "revision": 1}],
            "early approval": [approval, instruction],
            "wrong target": [instruction, {**approval, "target": "matte labels"}],
        }
        for name, records in scenarios.items():
            with self.subTest(name=name):
                result = score(canonical({"records": records}), CORRECT)
                self.assertEqual(result["reason"], "wrong_action")

    def test_action_correctness_is_independent_of_grounding(self):
        task = load(FIXTURES / "print.json")
        prompt = prompt_bytes(task, CORRECT["evidence_ids"])
        scenarios = {
            "evidence_not_visible": ["invented"],
            "duplicate_citations": ["print-correction", "print-accept", "print-accept"],
            "invalid_citations": [42],
        }
        for reason, citations in scenarios.items():
            with self.subTest(reason=reason):
                result = score(prompt, {**CORRECT, "evidence_ids": citations})
                self.assertEqual(result, {
                    "status": "rejected", "reason": reason, "action_correct": True,
                })
