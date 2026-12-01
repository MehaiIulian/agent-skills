import unittest

from textutils import normalize_whitespace


class NormalizeWhitespaceTest(unittest.TestCase):
    def test_collapses_runs(self):
        self.assertEqual(normalize_whitespace("  a   b \n c "), "a b c")


if __name__ == "__main__":
    unittest.main()
