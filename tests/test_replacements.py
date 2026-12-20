import unittest

from fluxer_patch_bridge.replacements import (
    APPLIED,
    MISSING,
    READY,
    apply_change,
    change_count,
    change_state,
    is_regex,
    new_text_present,
    replacement_problem,
)


class ReplacementTests(unittest.TestCase):
    def test_literal_change(self):
        change = {"old": "value=1", "new": "value=2", "old_count": 1}
        self.assertFalse(is_regex(change))
        self.assertEqual(change_count("a(value=1)", change), 1)
        self.assertEqual(apply_change("a(value=1)", change), "a(value=2)")
        self.assertEqual(change_state("a(value=1)", change), READY)
        self.assertEqual(change_state("a(value=2)", change), APPLIED)
        self.assertEqual(change_state("a(value=3)", change), MISSING)

    def test_deletion_uses_empty_new(self):
        change = {"old": '<meta name="display" content="standalone">', "new": "", "old_count": 1}
        self.assertEqual(change_state('<head><meta name="display" content="standalone"></head>', change), READY)
        self.assertEqual(apply_change('<head><meta name="display" content="standalone"></head>', change), "<head></head>")
        self.assertEqual(change_state("<head></head>", change), APPLIED)

    def test_regex_expands_captured_identifier(self):
        change = {
            "old_regex": r'foo\(([\w$]+)\.bar\)',
            "new": "foo({{1}}.barbaz)",
            "old_count": 1,
        }
        self.assertTrue(is_regex(change))
        self.assertEqual(apply_change("x=foo(tt.bar)", change), "x=foo(tt.barbaz)")
        self.assertEqual(change_state("x=foo(tt.bar)", change), READY)
        self.assertEqual(change_state("x=foo(tt.barbaz)", change), APPLIED)
        # A different minified identifier still matches the applied form.
        self.assertTrue(new_text_present("x=foo(QQ.barbaz)", change))

    def test_replacement_problem_catches_missing_text(self):
        change = {"old": "not there", "new": "x", "old_count": 1}
        self.assertIn("was not found", replacement_problem("abc", [change]) or "")

    def test_replacement_problem_catches_wrong_count(self):
        change = {"old": "ab", "new": "x", "old_count": 1}
        self.assertIn("expected 1 occurrence(s), found 2", replacement_problem("abab", [change]) or "")

    def test_replacement_problem_rejects_bad_group_reference(self):
        change = {"old_regex": r"foo\((\w+)\)", "new": "foo({{2}})", "old_count": 1}
        self.assertIn("group {{2}}", replacement_problem("foo(tt)", [change]) or "")

    def test_replacement_problem_chains_replacements(self):
        changes = [
            {"old": "alpha=1", "new": "alpha=2", "old_count": 1},
            {"old": "alpha=2", "new": "alpha=3", "old_count": 1},
        ]
        self.assertIsNone(replacement_problem("alpha=1", changes))
        self.assertEqual(change_state(apply_change(apply_change("alpha=1", changes[0]), changes[1]), changes[1]), APPLIED)

    def test_change_state_when_old_is_substring_of_new(self):
        change = {
            "old": "noiseSuppressionBackendPrefV1=null;",
            "new": "noiseSuppressionBackendPrefV1=null;receiveNoiseSuppression=!0;",
            "old_count": 1,
        }
        before = "a=1;noiseSuppressionBackendPrefV1=null;b=2;"
        after = apply_change(before, change)
        self.assertEqual(change_state(before, change), READY)
        self.assertEqual(change_state(after, change), APPLIED)

        multi = {"old": "x=1;", "new": "x=1;y=2;", "old_count": 2}
        self.assertEqual(change_state("x=1; x=1;", multi), READY)
        self.assertEqual(change_state("x=1;y=2; x=1;", multi), MISSING)
        self.assertEqual(change_state("x=1;y=2; x=1;y=2;", multi), APPLIED)


if __name__ == "__main__":
    unittest.main()
