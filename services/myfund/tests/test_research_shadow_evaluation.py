"""Regression gate for the anonymized research-mode shadow corpus."""

from __future__ import annotations

import unittest

from scripts.evaluate_research_shadow import DEFAULT_CORPUS, evaluate_rows, load_corpus


class ResearchShadowCorpusTests(unittest.TestCase):
    def test_corpus_is_large_reproducible_and_protects_quick_queries(self) -> None:
        rows = load_corpus(DEFAULT_CORPUS)
        summary = evaluate_rows(rows)
        self.assertGreaterEqual(summary["samples"], 20)
        self.assertGreaterEqual(summary["counts"]["quick_samples"], 8)
        self.assertGreaterEqual(summary["counts"]["deep_samples"], 8)
        self.assertEqual(summary["counts"]["quick_false_upgrades"], 0)
        self.assertGreaterEqual(summary["metrics"]["orchestrated_precision"], 0.95)


if __name__ == "__main__":
    unittest.main()
