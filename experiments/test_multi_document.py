import json
import re
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from multi_document import (
    BUDGET, PACK, RESPONSE_FIELDS, SOURCES, bundle, checked_inputs, evaluate,
    main, project, simulate, verify,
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

    def test_missing_support_negative_uses_latest_visible_primary(self):
        missing_support = [
            case for case in self.cases
            if self.keys[case["id"]]["answer"]["reason"] == "missing_support"
        ]
        self.assertEqual(len(missing_support), 2)
        for case in missing_support:
            key = self.keys[case["id"]]
            selected = evaluate(case, key)["selection"]
            negative = selected["proposals"]["unsupported_success"]
            primary_source, _ = SOURCES[case["family"]]
            primaries = [
                doc for doc in selected["prompt"]["documents"]
                if doc["source"] == primary_source
            ]
            self.assertEqual(len(primaries), 2)
            latest = max(primaries, key=lambda doc: doc["revision"])
            self.assertEqual(negative["response"]["value"], latest["claim"])
            self.assertEqual(negative["response"]["evidence_ids"], [latest["id"]])
            self.assertEqual(
                negative["verification"]["reasons"], ["false_success_missing_decisive_evidence"],
            )

    def test_document_ids_are_opaque_in_prompts_and_key(self):
        for case in self.cases:
            ids = {doc["id"] for doc in project(case, "full_reference")["documents"]}
            self.assertTrue(all(re.fullmatch(r"[0-9a-f]{32}", doc_id) for doc_id in ids))
            self.assertLessEqual(set(self.keys[case["id"]]["evidence"]), ids)

    def test_prompt_response_contract(self):
        case = self.cases[0]
        key = self.keys[case["id"]]
        prompt = project(case, "full_reference")
        instructions = prompt["response_format"]
        self.assertIn(f"exactly these fields: {', '.join(RESPONSE_FIELDS)}", instructions)
        self.assertIn("unique document ID strings", instructions)
        self.assertIn("Cite only", instructions)
        self.assertIn("empty array", instructions)
        answer = {**key["answer"], "evidence_ids": key["evidence"]}
        self.assertEqual(verify(prompt, key, answer)["verdict"], "passing")
        extra = case["documents"][-1]["id"]
        for fields, reason in (
            ({"evidence_ids": None}, "invalid_citation_payload"),
            ({"evidence_ids": []}, "missing_decisive_citation"),
            ({"evidence_ids": key["evidence"] + [extra]}, "non_decisive_citation"),
            ({"evidence_ids": key["evidence"] * 2}, "duplicate_citation"),
            ({"explanation": "extra field"}, "invalid_proposal"),
        ):
            with self.subTest(reason=reason):
                result = verify(prompt, key, {**answer, **fields})
                self.assertTrue(result["answer_correct"])
                self.assertEqual(result["verdict"], "rejected")
                self.assertEqual(result["reasons"], [reason])

    def test_cli_rejects_prior_commit(self):
        # This commit predates the current opaque fixture IDs.
        prior_revision = "a0c2d5f2f1b0719e73d08e2d904231f3366c4056"
        stderr = StringIO()
        with patch("sys.argv", ["multi_document.py", "--source-revision", prior_revision]):
            with redirect_stderr(stderr), self.assertRaises(SystemExit) as failure:
                main()
        self.assertEqual(failure.exception.code, 2)
        self.assertIn("must match fixture checkout HEAD", stderr.getvalue())

    def test_bundle_hash_and_development_candidates(self):
        result = bundle("a" * 40)
        self.assertEqual(result["source_revision"], "a" * 40)
        output_hash = result.pop("output_payload_sha256")
        self.assertEqual(output_hash, digest(canonical(result)))
        for record in result["records"].values():
            candidates = record["review_candidates"]
            if record["split"] == "held-out":
                self.assertEqual(candidates, {})
            else:
                self.assertEqual(set(candidates), {"sft", "dpo", "reward"})
                self.assertNotIn("missing_response", candidates["reward"])
