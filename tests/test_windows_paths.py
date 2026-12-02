"""Relative site paths use '/' on every OS.

On Windows, os.path.normpath and os.path.relpath return backslashes. Paths
that entered the tool that way were stored, compared, printed and used as
keys with '\\': catalog specs were keyed 'c\\board.json' (KeyError on
'c/board.json'), `run --force --files content/projects/foo.md` selected no
job, and plan/status lines differed from the documented ones.

Every relative site path now passes through site_rel() where it enters
(discovery, catalog specs, --files). These tests feed the Windows spellings
(PureWindowsPath strings, backslash config values) to each boundary, so a
Linux run covers the same logic a Windows run does.
"""
import contextlib
import io
import os
import unittest
from pathlib import PureWindowsPath

import test_catalogs as cat
import test_edited_stale as es


def win(rel):
    """The spelling Windows path functions give for a '/' relative path."""
    return str(PureWindowsPath(rel))


class TestSiteRel(unittest.TestCase):
    def test_windows_spelling_becomes_slashes(self):
        self.assertEqual(win("content/projects/foo.md"), "content\\projects\\foo.md")
        self.assertEqual(cat.tf.site_rel(win("content/projects/foo.md")),
                         "content/projects/foo.md")

    def test_mixed_and_dotted_spellings_meet(self):
        for spelling in ("content/projects\\foo.md", ".\\content\\projects\\foo.md",
                         "content//projects/./foo.md", "content/x/../projects/foo.md"):
            self.assertEqual(cat.tf.site_rel(spelling), "content/projects/foo.md", spelling)

    def test_manifest_key_is_built_from_the_same_form(self):
        self.assertEqual(cat.tf.manifest_key(win("content/projects/foo.md"), "ja"),
                         "content/projects/foo.md|ja")


class TestCatalogSpecsWindowsSpelling(cat.CatalogSite):
    def setUp(self):
        super().setUp()
        # the same inline catalogs, written the way a Windows user might
        for c in self.site.catalogs:
            c["source"], c["out"] = win(c["source"]), win(c["out"])

    def test_specs_are_keyed_with_slashes(self):
        specs = self.specs()
        self.assertEqual(set(specs),
                         {"c/explainers.yaml", "c/i18n/notices.en.yaml", "c/board.json"})
        self.assertEqual(specs["c/explainers.yaml"]["out"], "c/i18n/explainers.{lang}.yaml")
        self.assertEqual(cat.tf.catalog_out_rel(specs["c/explainers.yaml"], "ja"),
                         "c/i18n/explainers.ja.yaml")

    def test_plan_prints_slashes(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cat.tf.print_catalog_plan(self.site, ["ja"], None, False)
        self.assertIn("c/explainers.yaml -> c/i18n/explainers.ja.yaml", buf.getvalue())
        self.assertNotIn("\\", buf.getvalue())

    def test_files_given_the_windows_way_run_that_catalog(self):
        files = cat.tf.resolve_files(self.site, [win("c/board.json")])
        self.assertEqual(files, ["c/board.json"])
        _, res, _ = self.run_catalogs(files=files)
        self.assertEqual(res["fail"], 0)
        out = self.out("c/i18n/board.ja.yaml")
        self.assertEqual(out["source"], "c/board.json")
        self.assertEqual(len(out["strings"]), 3)
        self.assertFalse(os.path.exists(os.path.join(self.root, "c/i18n/explainers.ja.yaml")))


class TestFilesWindowsSpelling(es._EditedStaleSite):
    def test_discovery_returns_slashes(self):
        self.assertEqual(es.tf.discover_sources(self.site), ["content/projects/foo.md"])

    def test_every_spelling_of_the_page_resolves_to_one_key(self):
        for spec in (self.rel, win(self.rel), os.path.join(self.root, self.rel),
                     "foo", "foo.md"):
            self.assertEqual(es.tf.resolve_files(self.site, [spec]), [self.rel], spec)
        self.assertEqual(es.tf.normalize_files(self.site, [win(self.rel)]), [self.rel])

    def test_a_path_outside_the_root_is_left_exactly_as_given(self):
        # a sibling folder sharing the root's name prefix, Windows-spelled:
        # rejected (not made site-relative) and not rewritten either
        other = self.root + "-backup\\content\\x.md"
        self.assertEqual(es.tf.normalize_files(self.site, [other]), [other])

    def test_force_files_with_a_windows_spelling_selects_the_job(self):
        files = es.tf.resolve_files(self.site, [win(self.rel)])
        jobs, _ = es.tf.build_jobs(self.site, self.m, ["ja"], files, force=True)
        self.assertEqual([(j[0], j[1], j[2]) for j in jobs],
                         [(self.rel, "ja", "FORCE(EDITED+STALE)")])

    def test_spellings_of_one_page_collapse_to_one_key(self):
        specs = ["foo", win(self.rel), self.rel, os.path.join(self.root, win(self.rel))]
        self.assertEqual(es.tf.resolve_files(self.site, specs), [self.rel])

    def test_absolute_path_under_the_root_becomes_a_slash_key(self):
        # what os.path.relpath gives on Windows is backslashed; the key is not
        abs_win = os.path.join(self.root, win(self.rel))
        self.assertEqual(es.tf.normalize_files(self.site, [abs_win]), [self.rel])

    def test_plan_scoped_by_a_windows_spelling_prints_slashes(self):
        import argparse
        args = argparse.Namespace(site="t", langs=None, files=[win(self.rel)],
                                  force=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            es.tf.cmd_plan(args, {"t": self.site})
        self.assertIn(self.rel, out.getvalue())
        self.assertNotIn("\\", out.getvalue())


if __name__ == "__main__":
    unittest.main()
