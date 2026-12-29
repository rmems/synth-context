import json
import unittest

from resume_teacher import CORRECT, FIXTURES, decision_input, load, prompt_bytes, score


class ResumeTeacherTest(unittest.TestCase):
    def test_prompt_only_contains_visible_records(self):
        task = load(FIXTURES / "print.json")
        task["events"].append({"id": "future", "kind": "note", "text": "future text"})
        prefix = decision_input(task, 8)
        self.assertEqual(len(prefix["events"]), 8)
        with self.assertRaises(KeyError):
            prompt_bytes(prefix, ["future"])
        prompt = json.loads(prompt_bytes(prefix, CORRECT["evidence_ids"]))
        self.assertEqual(set(prompt), {"instruction", "record_budget", "records"})
        self.assertEqual(prompt["records"], [task["events"][2], task["events"][5]])

    def test_visible_but_stale_or_mismatched_approval_cannot_justify_proceeding(self):
        task = load(FIXTURES / "print.json")
        for evidence_id in ("print-old-ok", "print-stale", "print-wrong-target"):
            with self.subTest(evidence_id=evidence_id):
                ids = (["print-old-ok", "print-correction"] if evidence_id == "print-old-ok"
                       else ["print-correction", evidence_id])
                result = score(prompt_bytes(task, ids), {**CORRECT, "evidence_ids": ids})
                self.assertEqual(result["reason"], "wrong_action")

    def test_action_correctness_is_independent_of_grounding(self):
        task = load(FIXTURES / "print.json")
        result = score(prompt_bytes(task, CORRECT["evidence_ids"]),
                       {**CORRECT, "evidence_ids": ["invented"]})
        self.assertEqual(result, {
            "status": "rejected", "reason": "evidence_not_visible", "action_correct": True,
        })
