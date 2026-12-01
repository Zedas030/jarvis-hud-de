"""
His own words (learning.teach_word / apply_words): "Mucke" for "Musik". Said by him it holds at once,
noticed by Claude from the second time. No Home Assistant, nothing is switched.

    .venv\\Scripts\\python.exe -m unittest tests.test_learn_words -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolate import TMP  # noqa: E402,F401  (must come before any Jarvis module)

import jarvis_mcp      # noqa: E402
import learning        # noqa: E402
import policy          # noqa: E402
import skill_factory as sf   # noqa: E402


class Words(unittest.TestCase):
    def setUp(self):
        for p in (learning.PATH, sf.HISTORY):
            if p.exists():
                p.unlink()
        learning._CACHE["mtime"] = None

    def test_said_holds_at_once(self):
        state, text = learning.teach_word("Gedudel", "Musik", how="gesagt")
        self.assertEqual(state, "active")
        self.assertIn("Gemerkt", text)
        self.assertEqual(learning.apply_words(" mach das gedudel an "), " mach das musik an ")

    def test_claude_needs_it_twice(self):
        self.assertEqual(learning.teach_word("Gedudel", "Musik", how="claude")[0], "draft")
        self.assertEqual(learning.apply_words(" gedudel an "), " gedudel an ")
        self.assertEqual(learning.teach_word("gedudel", "musik", how="claude")[0], "active")
        self.assertEqual(learning.apply_words(" gedudel an "), " musik an ")
        self.assertEqual(learning.teach_word("gedudel", "musik", how="claude")[0], "known")

    def test_a_different_meaning_starts_again(self):
        learning.teach_word("gedudel", "musik", how="claude")
        self.assertEqual(learning.teach_word("gedudel", "radio", how="claude")[0], "draft")
        self.assertEqual(learning.load()["word_drafts"]["gedudel"]["seen"], 1)

    def test_builtin_mucke(self):
        self.assertEqual(learning.apply_words(" mucke an "), " musik an ")
        self.assertEqual(learning.apply_words(" spiel meine lieblingsmucke "), " spiel meine lieblingssongs ")

    def test_whole_words_and_phrases(self):
        learning.teach_word("das licht oben", "deckenlampe", how="gesagt")
        learning.teach_word("oben", "flur", how="gesagt")
        self.assertEqual(learning.apply_words(" mach das licht oben an "), " mach deckenlampe an ")
        self.assertEqual(learning.apply_words(" obendrein "), " obendrein ")

    def test_refuses_command_words(self):
        for heard, means in (("nicht", "doch"), ("an", "aus"), ("ich", "du"), ("musik", "musik an"),
                             ("ein sehr langer satz mit vielen wörtern", "x"), ("", "musik")):
            self.assertEqual(learning.teach_word(heard, means, how="gesagt")[0], "invalid", heard)
        self.assertNotIn("words", learning.load())

    def test_forget_and_undo(self):
        learning.teach_word("gedudel", "musik", how="gesagt")
        self.assertIn("Vergessen", learning.forget_word("gedudel"))
        self.assertEqual(learning.apply_words(" gedudel "), " gedudel ")
        self.assertIsNone(learning.forget_word("gedudel"))
        learning.teach_word("gedudel", "musik", how="gesagt")
        self.assertIn("Vergessen", sf.undo("das mit dem gedudel"))

    def test_listing_shows_words(self):
        learning.teach_word("gedudel", "musik", how="gesagt")
        learning.teach_word("geklimper", "musik", how="claude")
        text = sf.listing()
        self.assertIn("„gedudel“ heißt „musik“", text)
        self.assertIn("Wort-Entwurf", text)

    def test_tool(self):
        self.assertEqual(policy.action_class("learn_word"), policy.LIMITED_WRITE)
        self.assertIn("learn_word", jarvis_mcp.GROUPS["memory"])
        self.assertIn("learn_word", {t["name"] for t in jarvis_mcp.TOOLS})


if __name__ == "__main__":
    unittest.main()
