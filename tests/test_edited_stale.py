"""2026-11-11: the two defects behind a four-day "all current" lie.

Bug 1 -- status lies. classify() returned EDITED before it ever looked at the
source hash, so a sibling that was hand-edited AND out of date read as merely
EDITED. `transforge status` therefore reported 0 stale, and the nightly scan
(`transforge report`) printed "All translations current. Nothing to do."
every night from 11-07 to 11-11 over 61 pairs that no longer matched their
source.

Bug 2 -- the force path re-corrupts a hand-edited sibling. `--force --files`
re-translated one without saying so, and the replacement came back damaged
(Markdown backtick code spans dropped or translated). The masking/gate half of
that fix lives with the code-span tests in test_transforge.py; this file pins
the STATE and the FORCE POLICY.

Contract pinned here:
  * EDITED+STALE is a state of its own -- its own status column, counted as
    pending by status and by the nightly scan, never folded into EDITED.
  * a plain `run` never touches it and never calls it "current"; the documented
    remedy `--force --files` still re-translates it, and says out loud that it
    is replacing a hand edit.
"""
import argparse
import contextlib
import importlib.util
import io
import os
import sys
import tempfile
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
    """Build a SiteConfig directly, never touching ~/.config."""
    return tf.SiteConfig(name, {}, site)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class _EditedStaleSite(unittest.TestCase):
    """One page, one language, in the exact state the audit found 61 of:
    the tool wrote the sibling, a human edited it, and THEN the source moved."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self._orig = tf.STATE_DIR
        tf.STATE_DIR = os.path.join(self.root, "state")
        self.addCleanup(lambda: setattr(tf, "STATE_DIR", self._orig))
        self.rel = "content/projects/foo.md"
        write(os.path.join(self.root, self.rel), "<p>source</p>\n")
        self.site = make_site(root=self.root,
                              content_dirs=["content/projects"],
                              languages=["ja"])
        self.m = tf.Manifest("t")
        self.sib("<p>translated</p>\n")
        self.record()                       # the tool's own output, recorded
        self.sib("<p>手で直した</p>\n")      # a human edits the sibling
        write(os.path.join(self.root, self.rel), "<p>source v2</p>\n")
        self.m.save()                       # the source then moves on

    def sib(self, text):
        p = os.path.join(self.root, tf.sibling_path(self.rel, "ja"))
        write(p, text)
        return p

    def record(self, src_text=None, out_text=None):
        src = src_text if src_text is not None else \
            tf.read_text(os.path.join(self.root, self.rel))
        out = out_text if out_text is not None else \
            tf.read_text(os.path.join(self.root, tf.sibling_path(self.rel, "ja")))
        self.m.set(self.rel, "ja", {
            "src_sha": tf.sha256_text(src), "out_sha": tf.sha256_text(out),
            "cfg": self.site.cfg_hash()})


# ------------------------------------------------------------------ classify
class TestClassifyEditedStale(_EditedStaleSite):
    def test_edited_and_stale_is_its_own_state(self):
        """The 61 pairs: hand-edited AND out of date. Reporting EDITED alone is
        what made status say 0 stale."""
        self.assertEqual(tf.classify(self.site, self.m, self.rel, "ja")[0],
                         "EDITED+STALE")

    def test_a_hand_edit_on_a_current_source_is_still_plain_edited(self):
        """Protection did not get stricter: an up-to-date hand edit is EDITED
        and nothing about it is pending."""
        write(os.path.join(self.root, self.rel), "<p>source</p>\n")
        self.assertEqual(tf.classify(self.site, self.m, self.rel, "ja")[0], "EDITED")

    def test_a_changed_source_with_no_hand_edit_is_still_plain_stale(self):
        self.sib("<p>translated</p>\n")
        self.assertEqual(tf.classify(self.site, self.m, self.rel, "ja")[0], "STALE")

    def test_state_order_gives_it_its_own_column(self):
        self.assertIn("EDITED+STALE", tf.STATE_ORDER)


# -------------------------------------------------------------------- status
class TestStatusFlagsEditedStale(_EditedStaleSite):
    def _status(self, verbose=False):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tf.cmd_status(
                argparse.Namespace(site="t", all=False, verbose=verbose),
                {"t": self.site})
        return rc, buf.getvalue()

    def test_status_shows_it_in_its_own_column(self):
        _, out = self._status()
        self.assertIn("edited+stale", out)

    def test_status_does_not_say_all_current_over_it(self):
        rc, out = self._status()
        self.assertNotIn("all current", out)
        self.assertEqual(rc, 1, "out-of-date work is pending work: exit 1")

    def test_verbose_lists_the_pair_and_names_the_remedy(self):
        _, out = self._status(verbose=True)
        self.assertIn("EDITED+STALE", out)
        self.assertIn(self.rel, out)
        self.assertIn("--force --files", out)


# ------------------------------------------------------- nightly scan (report)
class TestNightlyScanFlagsEditedStale(_EditedStaleSite):
    def _report(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            tf.cmd_report(argparse.Namespace(append=None), {"t": self.site})
        return buf.getvalue()

    def test_report_no_longer_says_all_current(self):
        out = self._report()
        self.assertIn("## Translation scan (transforge)", out)
        self.assertNotIn("All translations current", out)

    def test_report_counts_it_and_names_the_remedy(self):
        out = self._report()
        self.assertIn("1 hand-edited+stale", out)
        self.assertIn("--force --files", out)


# -------------------------------------------------------------- force policy
class TestForcePolicy(_EditedStaleSite):
    def test_plain_force_alone_never_touches_a_hand_edited_pair(self):
        """--force without --files is the blow-up guard: it must not sweep up
        hand-edited siblings."""
        jobs, _ = tf.build_jobs(self.site, self.m, ["ja"], None, force=True)
        self.assertEqual(jobs, [])

    def test_force_files_is_still_the_documented_remedy(self):
        jobs, _ = tf.build_jobs(self.site, self.m, ["ja"], [self.rel], force=True)
        self.assertEqual([(j[0], j[1], j[2]) for j in jobs],
                         [(self.rel, "ja", "FORCE(EDITED+STALE)")])

    def _run(self, force=False):
        args = argparse.Namespace(site="t", langs=["ja"], files=[self.rel],
                                  force=force, limit=None, dry_run=True,
                                  no_warmup=False, workers=1)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tf.cmd_run(args, {"t": self.site})
        return rc, buf.getvalue()

    def test_plain_run_does_not_call_the_pair_current(self):
        rc, out = self._run()
        self.assertEqual(rc, 0)
        self.assertNotIn("all requested siblings are current", out)
        self.assertIn("hand-edited", out)
        self.assertIn("--force --files", out)

    def test_force_files_says_out_loud_that_it_replaces_a_hand_edit(self):
        _, out = self._run(force=True)
        self.assertIn("would translate [FORCE(EDITED+STALE)]", out)
        self.assertIn("HAND-EDITED", out)


if __name__ == "__main__":
    unittest.main()
