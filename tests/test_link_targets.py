"""2026-11-11: link targets are copied from the source, never carried by the model.

The bug this pins is the third face of the same defect the nightly and
EDITED+STALE work fixed: a `--force --files` re-translation could return a page
whose href VALUES had been re-written by the model -- `guide` -> `guise`,
`llm` -> `llM`, and a dropped /<lang>/ prefix -- while every COUNT stayed the
same, so the structural gate saw nothing. Three publish attempts died on it on
2026-11-11 (ALERT FINDINGS 4, 15, 22, 23) and every content-tree fix was
overwritten by the next sweep.

Contract pinned here:
  * a URL/path is not prose: after translation every href/src value equals the
    SOURCE's value (plus the deterministic /<lang>/ prefix for internal links);
  * verify_structure rejects a changed target even when all counts match;
  * a count mismatch is left alone -- the existing count gate owns that case.
"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest

import _netguard

_netguard.install(strict_exit=True)  # hermetic: no real sockets

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "transforge_mod", os.path.join(REPO, "transforge.py"))
tf = importlib.util.module_from_spec(_spec)
sys.modules["transforge_mod"] = tf
_spec.loader.exec_module(tf)


def make_site(name="t", **site):
    return tf.SiteConfig(name, {}, site)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


PAD = "この記事は長い説明を必要とします。" * 12

SRC = (
    '<p>Read the <a href="/projects/deepseek-running-locally-a-4-step-guide-'
    'no-experience-needed/">guide</a> first.</p>\n'
    '<p>Edit <code>config.toml</code>; see '
    '<a href="https://example.com/x">the docs</a>.</p>\n'
    '<p><img src="/img/board.png" alt="board"></p>\n'
    f"<p>{PAD}</p>\n"
)

# The exact damage the sweep produced: "guide" -> "guise", and the same span
# count, so no structural check above sees it.
OUT_MANGLED = (
    '<p>まず<a href="/projects/deepseek-running-locally-a-4-step-guise-'
    'no-experience-needed/">ガイド</a>を読んでください。</p>\n'
    '<p><code>config.toml</code>を編集し、'
    '<a href="https://example.com/x">ドキュメント</a>を参照してください。</p>\n'
    '<p><img src="/img/board.png" alt="ボード"></p>\n'
    f"<p>{PAD}</p>\n"
)

# The "llM" case: only the case of a slug segment changed.
SRC_LLM = ('<p>See <a href="/projects/how-to-have-an-llm-adapt-any-project-to-'
           'your-system/">this</a> for the migration.</p>\n' + f"<p>{PAD}</p>\n")
OUT_LLM = ('<p><a href="/projects/how-to-have-an-llM-adapt-any-project-to-'
           'your-system/">こちら</a>をご覧ください。</p>\n' + f"<p>{PAD}</p>\n")


class TestRestoreLinkTargets(unittest.TestCase):
    def test_mangled_slug_is_copied_back_from_the_source(self):
        fixed = tf.restore_link_targets(SRC, OUT_MANGLED)
        self.assertIn(
            'href="/projects/deepseek-running-locally-a-4-step-guide-'
            'no-experience-needed/"', fixed)
        self.assertNotIn("guise", fixed)

    def test_case_mangled_slug_is_copied_back(self):
        fixed = tf.restore_link_targets(SRC_LLM, OUT_LLM)
        self.assertIn('href="/projects/how-to-have-an-llm-adapt-any-project-to-'
                      'your-system/"', fixed)
        self.assertNotIn("llM", fixed)

    def test_src_attributes_are_restored_too(self):
        out = OUT_MANGLED.replace('src="/img/board.png"', 'src="/img/board.jpeg"')
        fixed = tf.restore_link_targets(SRC, out)
        self.assertIn('src="/img/board.png"', fixed)
        self.assertNotIn("board.jpeg", fixed)

    def test_prose_and_markup_are_otherwise_untouched(self):
        fixed = tf.restore_link_targets(SRC, OUT_MANGLED)
        self.assertEqual(
            fixed, OUT_MANGLED.replace("guise", "guide"))

    def test_count_mismatch_is_left_to_the_count_gate(self):
        out = OUT_MANGLED.replace(
            'href="https://example.com/x"', "")   # one href dropped
        self.assertEqual(tf.restore_link_targets(SRC, out), out)

    def test_clean_output_is_unchanged(self):
        self.assertEqual(tf.restore_link_targets(SRC, SRC), SRC)


class TestVerifyLinkTargets(unittest.TestCase):
    def setUp(self):
        self.site = make_site(link_dirs=[])

    def test_changed_target_is_a_problem_even_when_counts_match(self):
        problems = tf.verify_structure(SRC, OUT_MANGLED, "ja", self.site)
        self.assertTrue(any("link target" in p for p in problems), problems)

    def test_identical_targets_pass(self):
        self.assertEqual(tf.verify_structure(SRC, SRC, "fr", self.site), [])

    def test_language_prefixed_internal_target_is_accepted(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = tmp.name
        write(os.path.join(root, "content/projects/foo.md"), "<p>x</p>\n")
        write(os.path.join(root, "content/projects/foo.ja.md"), "<p>x</p>\n")
        site = make_site(root=root, content_dirs=["content/projects"],
                         pages_dir="content/pages", link_dirs=["projects"],
                         languages=["ja"])
        src = '<p><a href="/projects/foo/">foo</a> ' + PAD + "</p>\n"
        out = '<p><a href="/ja/projects/foo/">フー</a> ' + PAD + "</p>\n"
        self.assertEqual(tf.verify_structure(src, out, "ja", site), [])

    def test_rewritten_external_url_is_not_excused(self):
        out = OUT_MANGLED.replace("https://example.com/x", "https://example.com/y")
        problems = tf.verify_structure(SRC, out, "ja", self.site)
        self.assertTrue(any("link target" in p for p in problems), problems)


class TestDocumentKeepsSourceTargets(unittest.TestCase):
    """The whole-document path: a translator that mangles every href, as the
    rig does, must still produce the source's targets."""

    def setUp(self):
        self.site = make_site(link_dirs=[], languages=["ja"], name="t")

    def test_translate_document_restores_targets_before_verifying(self):
        tr = tf.Translator(self.site, rig=None)

        def fake_body(self_, body, lang):
            return OUT_MANGLED

        tr.translate_body = types.MethodType(fake_body, tr)
        out, problems = tr.translate_document_checked(SRC, "ja")
        self.assertIn('href="/projects/deepseek-running-locally-a-4-step-guide-'
                      'no-experience-needed/"', out)
        self.assertEqual([p for p in problems if "link target" in p], [])

    def test_frontmatter_is_not_judged_by_the_body_link_contract(self):
        src = "---\ntitle: T\nimage: /img/x.png\n---\n\n" + SRC
        tr = tf.Translator(self.site, rig=None)
        tr.translate_body = types.MethodType(lambda s_, b, l: OUT_MANGLED, tr)
        tr.translate_frontmatter = types.MethodType(
            lambda s_, f, l: 'title: T\nimage: /img/x.png', tr)
        out, problems = tr.translate_document_checked(src, "ja")
        self.assertEqual([p for p in problems if "link target" in p], [])


if __name__ == "__main__":
    unittest.main()
