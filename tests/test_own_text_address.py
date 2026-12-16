"""A dead link in the copy's own frontmatter text is a job for a person, not
for a second model (2026-12-16).

The English About page moved a link inside `specialists[].text`, a nested
field the tool never translates (the copy's own text, kept as it is). Every
copy still carried the old address, so the structure check failed it -- right
-- but the run then handed the page to the fallback model, which cannot touch
that text either, every hour, in twelve languages, and the FAIL line never
said where the address was. Now such a page fails at once, naming the field.
"""
import unittest

from test_transforge import CLEAN, _bleed_site, tf
from test_transforge import ScriptedTranslator as _Scripted


class ScriptedTranslator(_Scripted):
    def translate_document_checked(self, source_text, lang, **kw):   # takes own=
        return super().translate_document_checked(source_text, lang)

OLD = "/projects/run-crucibleforge-on-your-own-models/"
PROBLEM = "address not in the English page: " + OLD
OWN = {"fm": {"title": "x", "specialists": [
    {"id": "a", "text": "plain"},
    {"id": "benchmark", "text": f"[run the engine]({OLD}) on your hardware"}]},
    "base": {}, "flagged": {}}
FALLBACK = "unsloth/Qwen3.8-27B-GGUF/Qwen3.8-27B-Q5_K_S"


def run(site, script, own):
    seen = []
    it = iter(script)
    out = tf.translate_with_recovery(
        site, None, "<p>A page.</p>", "zh", own=own,
        make_translator=lambda s: ScriptedTranslator(s, [next(it)], seen))
    return out, seen


class OwnTextAddress(unittest.TestCase):
    def test_address_in_own_frontmatter_skips_the_fallback_and_names_the_field(self):
        site = _bleed_site(fallback_model=FALLBACK)
        seen = []
        it = iter([(CLEAN, [PROBLEM]), (CLEAN, [])])
        with self.assertRaises(RuntimeError) as cm:
            tf.translate_with_recovery(
                site, None, "<p>A page.</p>", "zh", own=OWN,
                make_translator=lambda s: ScriptedTranslator(s, [next(it)], seen))
        msg = str(cm.exception)
        self.assertEqual(len(seen), 1, "no fallback model call: it cannot fix kept text")
        self.assertIn("/specialists/1/text", msg)
        self.assertIn(OLD, msg)
        self.assertIn("by hand", msg)

    def test_a_new_address_the_copy_did_not_have_still_gets_the_fallback(self):
        # the model mangled a link: a different model is worth a try
        site = _bleed_site(fallback_model=FALLBACK)
        (out, via), seen = run(site, [(CLEAN, ["address not in the English page: /mangled/"]),
                                      (CLEAN, [])], OWN)
        self.assertEqual(via, "fallback-model")
        self.assertEqual(len(seen), 2)

    def test_mixed_problems_still_get_the_fallback(self):
        site = _bleed_site(fallback_model=FALLBACK)
        (out, via), seen = run(site, [(CLEAN, [PROBLEM, "inline code: 3 -> 5"]),
                                      (CLEAN, [])], OWN)
        self.assertEqual(via, "fallback-model")

    def test_without_own_frontmatter_nothing_changes(self):
        site = _bleed_site(fallback_model=FALLBACK)
        (out, via), seen = run(site, [(CLEAN, [PROBLEM]), (CLEAN, [])], None)
        self.assertEqual(via, "fallback-model")


if __name__ == "__main__":
    unittest.main()
