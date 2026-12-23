"""A run killed between writing a copy and recording it (a scheduler's hard
timeout) must not turn the tool's own text into a "hand edit" that is then
protected and never updated again."""
import os
import subprocess
import sys
import textwrap
import unittest

import test_english_leads as el
from test_english_leads import page, tf, write

HERE = os.path.dirname(os.path.abspath(__file__))

# A real process, really killed (os._exit) right after the copy hits the disk.
CHILD = textwrap.dedent("""
    import argparse, os, sys
    sys.path.insert(0, {tests!r})
    import test_english_leads as el
    tf = el.tf
    root = sys.argv[1]
    tf.STATE_DIR = os.path.join(root, "_state")
    tf.Rig = el.FakeRig
    real = tf.write_atomic
    def write_then_die(path, text, mode=0o644, **kw):
        real(path, text, mode, **kw)
        if path.endswith(".ja.md"):
            os._exit(137)
    tf.write_atomic = write_then_die
    site = tf.SiteConfig("t", {{}}, dict(root=root, content_dirs=["content/projects"],
        languages=["ja"], translate_fields=["title"], prompt_template="hunyuan-mt",
        temperature=0.3, retry_on_verify_fail=0))
    tf.cmd_run(argparse.Namespace(site="t", langs=["ja"], files=None, force=False,
        dry_run=False, workers=1, no_warmup=True, limit=None, follow_english=False),
        {{"t": site}})
""")


class _Killed(el._Site):
    def killed_run(self):
        r = subprocess.run([sys.executable, "-c", CHILD.format(tests=HERE), self.root],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 137, r.stdout + r.stderr)

    def state_of(self):
        m = tf.load_manifest(self.site)
        return tf.classify(self.site, m, self.rel, "ja")[0]


class TestNewPage(_Killed):
    def test_a_first_copy_is_not_left_untracked(self):
        write(self.src_abs, page("intro", "alpha", "beta"))
        self.killed_run()
        self.assertEqual(self.state_of(), "CURRENT")


class TestChangedPage(_Killed):
    def setUp(self):
        super().setUp()
        write(self.src_abs, page("intro", "alpha", "beta"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        write(self.src_abs, page("intro two", "alpha", "beta"))
        self.killed_run()

    def test_the_tools_own_text_is_not_a_hand_edit(self):
        self.assertEqual(self.state_of(), "CURRENT")
        rc, out = self.cmd(tf.cmd_run)
        self.assertIn("recovered the record of 1 copy", out)
        self.assertFalse(os.path.exists(os.path.join(tf.STATE_DIR, "t-inflight.json")))

    def test_a_copy_a_person_changed_since_is_never_taken_over(self):
        write(self.sib_abs, tf.read_text(self.sib_abs) + "\n<p>手で直した</p>\n")
        self.assertIn("EDITED", self.state_of())
        self.cmd(tf.cmd_run)
        self.assertIn("手で直した", tf.read_text(self.sib_abs))


class TestCatalogFile(el._Site):
    """The catalog writer keeps each string's English hash in the file it
    writes, in one atomic replace: there is no second record to lose."""

    def test_a_written_catalog_needs_no_other_record(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: Score table\n")
        site = self.make_site(catalogs=[{"source": "d.yaml", "out": "i18n/d.{lang}.yaml",
                                         "select": ["/*/title"]}])
        spec = tf.catalog_specs(site)[0]
        tf.write_catalog_out(site, spec, "ja", ["/a/title"],
                             {"/a/title": {"src": tf.string_sha("Score table"), "text": "表"}})
        self.assertEqual(tf.catalog_state(site, spec, "ja")["state"], "CURRENT")


if __name__ == "__main__":
    unittest.main()
