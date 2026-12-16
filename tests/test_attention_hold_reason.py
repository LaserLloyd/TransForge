"""A held pair names why it is held (2026-12-16).

Six copies of a page were held for a person because the English changed its
`seo_title`, a field the tool does not translate. The hold line read
"numbers still missing after 3 tries ()": the reader went looking for numbers
that were never missing. The line now names the frontmatter field.
"""
import unittest

from test_english_leads import tf


class AttentionHoldReason(unittest.TestCase):
    def entry(self, **att):
        att.setdefault("tries", tf.ATTENTION_MAX_TRIES)
        return {"src_sha": "s", "attention": att}

    def test_frontmatter_only_hold_names_the_field(self):
        why = tf._attention_hold(self.entry(numbers=[], frontmatter={"/seo_title": "h"}), "s")
        self.assertIn("/seo_title", why)
        self.assertIn("by hand in the copy", why)
        self.assertNotIn("numbers still missing", why)

    def test_number_hold_lists_numbers(self):
        why = tf._attention_hold(self.entry(numbers=["42"]), "s")
        self.assertIn("numbers still missing (42)", why)
        self.assertNotIn("frontmatter", why)

    def test_not_held_below_max_or_for_new_english(self):
        self.assertIsNone(tf._attention_hold(self.entry(numbers=["1"], tries=1), "s"))
        self.assertIsNone(tf._attention_hold(self.entry(numbers=["1"]), "other"))


if __name__ == "__main__":
    unittest.main()


class AttentionLabel(unittest.TestCase):
    """`status` names what a flagged pair waits for (2026-12-16: it said
    "written with a number of the English still missing" over six pairs
    flagged only for an untranslated `seo_title`)."""

    def test_field_only_flag_names_the_field_not_numbers(self):
        label = tf.attention_label({"numbers": [], "frontmatter": {"/seo_title": "h"}})
        self.assertIn("/seo_title", label)
        self.assertNotIn("numbers", label)

    def test_numbers_flag_names_the_numbers(self):
        self.assertIn("42", tf.attention_label({"numbers": ["42"]}))

    def test_both(self):
        label = tf.attention_label({"numbers": ["7"], "frontmatter": {"/x": "h"}})
        self.assertIn("7", label)
        self.assertIn("/x", label)
