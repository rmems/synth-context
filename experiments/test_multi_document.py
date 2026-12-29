import json
import unittest

from multi_document import (
    BUDGET, PACK, bundle, checked_inputs, evaluate, project, simulate, verify,
)
from resume_teacher import canonical, digest


class MultiDocumentTests(unittest.TestCase):
    def setUp(self):
        self.cases = json.loads((PACK / "cases.json").read_bytes())
        self.keys = json.loads((PACK / "answer-key.json").read_bytes())

    def test_split_rejects_reused_lineage_or_document(self):
        self.cases[1]["lineage"] = self.cases[0]["lineage"]
        with self.assertRaisesRegex(ValueError, "Duplicate lineage"):
            checked_inputs(self.cases, self.keys)
        self.cases[1]["lineage"] = "Another lineage"
        self.cases[1]["documents"].append(self.cases[0]["documents"][-1])
        with self.assertRaisesRegex(ValueError, "Overlapping document IDs"):
            checked_inputs(self.cases, self.keys)

    def test_budget_and_prompt_boundary(self):
        for case in self.cases:
            key = self.keys[case["id"]]
            with self.subTest(case=case["id"]):
                self.assertIsNone(project(case, "full_at_budget"))
                for strategy in ("tail", "selection"):
                    prompt = project(case, strategy)
                    self.assertEqual(prompt["document_budget"], BUDGET)
                    self.assertEqual(len(prompt["documents"]), BUDGET)
                    self.assertEqual(
                        set(prompt), {"question", "response_format", "document_budget", "documents"},
                    )
                    self.assertNotIn(canonical(key["answer"]), canonical(prompt))

    def test_verdicts_and_independent_scores(self):
        for case in self.cases:
            key = self.keys[case["id"]]
            runs = evaluate(case, key)
            with self.subTest(case=case["id"]):
                for strategy in ("full_reference", "selection"):
                    result = runs[strategy]["proposals"]["visible_document_baseline"]["verification"]
                    self.assertTrue(result["answer_correct"])
                    self.assertCountEqual(result["retained_evidence"], key["evidence"])
                    self.assertEqual(result["verdict"], "passing")
                selected = runs["selection"]
                negative = selected["proposals"]["unsupported_success"]["verification"]
                self.assertEqual(negative["verdict"], "rejected")
                if key["answer"]["status"] == "abstain":
                    self.assertIn("false_success_missing_decisive_evidence", negative["reasons"])
                self.assertEqual(
                    selected["proposals"]["missing_response"]["verification"]["verdict"], "unverified",
                )
                proposal = simulate(case["family"], selected["prompt"])
                proposal["evidence_ids"].append("invisible")
                result = verify(selected["prompt"], key, proposal)
                self.assertTrue(result["answer_correct"])
                self.assertEqual(result["reasons"], ["citation_not_visible"])
                tail = runs["tail"]["proposals"]["visible_document_baseline"]["verification"]
                self.assertFalse(tail["answer_correct"])
                self.assertEqual(tail["retained_evidence"], [])

    def test_bundle_hash_and_development_candidates(self):
        result = bundle()
        output_hash = result.pop("output_payload_sha256")
        self.assertEqual(output_hash, digest(canonical(result)))
        for record in result["records"].values():
            candidates = record["review_candidates"]
            if record["split"] == "held-out":
                self.assertEqual(candidates, {})
            else:
                self.assertEqual(set(candidates), {"sft", "dpo", "reward"})
                self.assertNotIn("missing_response", candidates["reward"])
