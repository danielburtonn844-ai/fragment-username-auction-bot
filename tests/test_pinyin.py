import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spb import pinyin


class PinyinTests(unittest.TestCase):
    def test_split_is_case_insensitive_and_rejects_non_pinyin(self):
        self.assertIn(("bei", "jing"), pinyin.split2("BEIJING"))
        for invalid in ("beijing1", "北京", "", "a" * 10000):
            self.assertEqual(pinyin.split2(invalid), [])

    def test_cached_splits_cannot_be_mutated(self):
        result = pinyin.split2("beijing")
        result.clear()
        self.assertIn(("bei", "jing"), pinyin.split2("beijing"))

    def test_word_lookup_matches_username_case_behavior(self):
        self.assertTrue(pinyin.is_word("BEIJING"))
        self.assertEqual(pinyin.word_text("BEIJING"), pinyin.word_text("beijing"))

    def test_provided_assets_are_valid_and_subset_is_independent(self):
        self.assertEqual(len(pinyin.SYL), 411)
        subset = pinyin.subset57()
        self.assertEqual(len(subset), 95055)
        self.assertEqual(len(subset), len(set(subset)))
        subset.clear()
        self.assertEqual(len(pinyin.subset57()), 95055)
        self.assertEqual(len(pinyin._words()), 54140)

    def test_asset_summary_preflights_expected_dictionary_sizes(self):
        self.assertEqual(pinyin.asset_summary(), {"syllables": 411, "words": 54140,
                         "subset_names": 95055, "words_not_in_subset": 99})

    def test_missing_assets_fail_loudly_instead_of_silent_empty_preload(self):
        with tempfile.TemporaryDirectory() as directory, patch("spb.pinyin.ASSETS", Path(directory)):
            pinyin._subset.cache_clear()
            try:
                with self.assertRaises(FileNotFoundError):
                    pinyin.subset57()
            finally:
                pinyin._subset.cache_clear()

    def test_invalid_subset_shape_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory, patch("spb.pinyin.ASSETS", Path(directory)):
            Path(directory, "subset57.json").write_text(json.dumps(["beijing", "beijing"]))
            pinyin._subset.cache_clear()
            try:
                with self.assertRaises(ValueError):
                    pinyin.subset57()
            finally:
                pinyin._subset.cache_clear()


if __name__ == "__main__":
    unittest.main()
