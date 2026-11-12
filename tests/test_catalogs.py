"""String catalogs (2026-11-12, MakoBench i18n).

A site can declare YAML/JSON files whose STRING LEAVES are translated one by one
into a per-language catalog file, instead of whole pages:

    [[catalogs]]                      # inline, or in the site's catalog_index file
    source = "content/x/explainers.yaml"
    out    = "content/x/i18n/explainers.{lang}.yaml"
    select = ["/*/title", "/*/short"]  # JSON Pointer, '*' = any one key/index
    skip_if = {class = "legal"}        # optional: skip a leaf whose parent has class: legal

Contract pinned here:
  * only selected string leaves ever reach the model (board numbers / names never do);
  * the out file records, per string, the hash of the EN text it came from; a string
    whose EN text is unchanged is never sent again, a changed one is re-sent ALONE,
    a removed one is dropped, a `lock: true` entry is never overwritten;
  * every string is verified ({placeholders}, link targets, tags, digits); a string
    that keeps failing is left out (the site falls back to English for it) and the
    run exits 1;
  * plan/status/report list catalogs in the page format, and `run --files <source>`
    runs just that catalog, so the nightly's per-item queue picks them up.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest

import yaml

import _netguard

_netguard.install(strict_exit=True)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "transforge_cat", os.path.join(REPO, "transforge.py"))
tf = importlib.util.module_from_spec(_spec)
sys.modules["transforge_cat"] = tf
_spec.loader.exec_module(tf)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


EXPLAINERS = """\
total:
  title: >-
    Total
  short: >-
    Code plus Chat, up to {ceil_code} points. See [the tests](/makobench/tests/).
judges:
  some-id: Some Judge
"""

FUNDING = """\
a.ui:
  class: ui
  text: "{ranked} ranked of {total} models"
a.legal:
  class: legal
  text: "Refunds are not possible."
"""

BOARD = {"rows": [{"model": "Secret-Model-7B", "total": 17.25}],
         "columns": [{"key": "total", "label": "Total", "title": "Code + Chat"}],
         "legend": ["Class is a coarse band on Total: S >= 16."]}


class FakeStringRig:
    """Answers each request with a scripted function of the source string."""

    def __init__(self, fn):
        self.fn = fn
        self.sent = []

    def chat(self, messages, max_tokens, temperature):
        prompt = messages[-1]["content"]
        src = prompt.split("\n\n", 1)[1] if "\n\n" in prompt else prompt
        self.sent.append(src)
        return {"choices": [{"message": {"content": self.fn(src)},
                             "finish_reason": "stop"}]}


def ja(src):
    """A faithful fake: prefix with kana, keep every token."""
    return "テスト " + src


class CatalogSite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        write(os.path.join(self.root, "c/explainers.yaml"), EXPLAINERS)
        write(os.path.join(self.root, "c/i18n/funding.en.yaml"), FUNDING)
        write(os.path.join(self.root, "c/board.json"), json.dumps(BOARD))
        write(os.path.join(self.root, "c/i18n/catalogs.toml"), """
[[catalog]]
source = "c/board.json"
out = "c/i18n/board.{lang}.yaml"
select = ["/columns/*/label", "/columns/*/title", "/legend/*"]
""")
        self.site = tf.SiteConfig("t", {}, {
            "root": self.root, "languages": ["ja", "ar"], "model": "m/x",
            "content_dirs": [], "retry_on_verify_fail": 1,
            "catalog_index": "c/i18n/catalogs.toml",
            "catalogs": [
                {"source": "c/explainers.yaml", "out": "c/i18n/explainers.{lang}.yaml",
                 "select": ["/*/title", "/*/short"]},
                {"source": "c/i18n/funding.en.yaml", "out": "c/i18n/funding.{lang}.yaml",
                 "select": ["/*/text"], "skip_if": {"class": "legal"}},
            ]})

    def tearDown(self):
        self.tmp.cleanup()

    def specs(self):
        return {s["source"]: s for s in tf.catalog_specs(self.site)}

    def out(self, rel):
        with open(os.path.join(self.root, rel), encoding="utf-8") as f:
            return yaml.safe_load(f)

    def run_catalogs(self, fn=ja, langs=None, files=None, force=False):
        rig = FakeStringRig(fn)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            res = tf.run_catalogs(self.site, rig, langs or ["ja"], files=files,
                                  force=force, workers=1)
        return rig, res, buf.getvalue()


class TestSelection(CatalogSite):
    def test_pointer_round_trip_escapes(self):
        self.assertEqual(tf.make_pointer(["a/b", "c~d", 3]), "/a~1b/c~0d/3")
        self.assertEqual(tf.split_pointer("/a~1b/c~0d/3"), ["a/b", "c~d", "3"])

    def test_select_only_string_leaves_in_document_order(self):
        doc = yaml.safe_load(EXPLAINERS)
        got = tf.select_strings(doc, ["/*/title", "/*/short"])
        self.assertEqual([p for p, _ in got], ["/total/title", "/total/short"])
        self.assertEqual(got[0][1], "Total")

    def test_skip_if_drops_legal_strings(self):
        doc = yaml.safe_load(FUNDING)
        got = dict(tf.select_strings(doc, ["/*/text"], {"class": "legal"}))
        self.assertIn("/a.ui/text", got)
        self.assertNotIn("/a.legal/text", got)

    def test_board_selectors_never_pick_scores_or_names(self):
        got = dict(tf.select_strings(BOARD, ["/columns/*/label", "/columns/*/title", "/legend/*"]))
        joined = " ".join(got.values())
        self.assertNotIn("Secret-Model-7B", joined)
        self.assertNotIn("17.25", joined)
        self.assertEqual(len(got), 3)

    def test_inline_and_index_catalogs_are_both_read(self):
        self.assertEqual(set(self.specs()),
                         {"c/explainers.yaml", "c/i18n/funding.en.yaml", "c/board.json"})

    def test_a_bad_catalog_entry_is_skipped_not_fatal(self):
        self.site.catalogs.append({"source": "c/explainers.yaml"})   # no out/select
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            specs = tf.catalog_specs(self.site)
        self.assertEqual(len(specs), 3)
        self.assertIn("catalog", buf.getvalue())

    def test_out_path_must_name_lang_and_stay_under_root(self):
        self.site.catalogs.append({"source": "c/explainers.yaml", "out": "../x.yaml",
                                   "select": ["/*/title"]})
        self.site.catalogs.append({"source": "c/explainers.yaml", "out": "c/x.yaml",
                                   "select": ["/*/title"]})
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(len(tf.catalog_specs(self.site)), 3)


class TestRun(CatalogSite):
    def test_first_run_translates_every_selected_string_and_records_hashes(self):
        rig, res, _ = self.run_catalogs()
        self.assertEqual(res["fail"], 0)
        out = self.out("c/i18n/explainers.ja.yaml")
        ent = out["strings"]["/total/short"]
        self.assertTrue(ent["text"].startswith("テスト "))
        self.assertEqual(ent["src"], tf.string_sha(yaml.safe_load(EXPLAINERS)["total"]["short"]))
        self.assertNotIn("Refunds", " ".join(rig.sent))       # legal never sent
        self.assertNotIn("Secret-Model-7B", " ".join(rig.sent))
        self.assertEqual(out["source"], "c/explainers.yaml")
        self.assertEqual(out["lang"], "ja")

    def test_second_run_sends_nothing(self):
        self.run_catalogs()
        rig, res, _ = self.run_catalogs()
        self.assertEqual(rig.sent, [])
        self.assertEqual(res["ok"], 0)

    def test_only_the_changed_string_is_resent(self):
        self.run_catalogs()
        write(os.path.join(self.root, "c/explainers.yaml"),
              EXPLAINERS.replace("    Total\n", "    Grand total\n"))
        rig, res, _ = self.run_catalogs()
        self.assertEqual(rig.sent, ["Grand total"])
        out = self.out("c/i18n/explainers.ja.yaml")["strings"]
        self.assertEqual(out["/total/title"]["text"], "テスト Grand total")

    def test_removed_strings_are_dropped(self):
        self.run_catalogs()
        write(os.path.join(self.root, "c/explainers.yaml"),
              "total:\n  title: Total\n")
        self.run_catalogs()
        out = self.out("c/i18n/explainers.ja.yaml")["strings"]
        self.assertEqual(list(out), ["/total/title"])

    def test_locked_entry_is_never_overwritten(self):
        self.run_catalogs()
        path = os.path.join(self.root, "c/i18n/explainers.ja.yaml")
        doc = self.out("c/i18n/explainers.ja.yaml")
        doc["strings"]["/total/title"] = {"src": "0" * 16, "text": "合計", "lock": True}
        write(path, yaml.safe_dump(doc, allow_unicode=True))
        rig, _, _ = self.run_catalogs()
        self.assertEqual(rig.sent, [])
        self.assertEqual(self.out("c/i18n/explainers.ja.yaml")["strings"]["/total/title"]["text"], "合計")
        st = tf.catalog_state(self.site, self.specs()["c/explainers.yaml"], "ja")
        self.assertEqual(st["locked_stale"], ["/total/title"])

    def test_a_string_that_drops_a_placeholder_is_left_out_and_fails(self):
        def bad(src):
            return "テスト " + src.replace("{0}", "ランク")   # the model only sees stand-ins
        _, res, _ = self.run_catalogs(bad, files=["c/i18n/funding.en.yaml"])
        self.assertEqual(res["fail"], 1)
        path = os.path.join(self.root, "c/i18n/funding.ja.yaml")
        out = self.out("c/i18n/funding.ja.yaml")["strings"] if os.path.exists(path) else {}
        self.assertNotIn("text", out.get("/a.ui/text", {}))     # no translation: the site shows English

    def test_retry_recovers_a_bad_first_answer(self):
        calls = {"n": 0}

        def flaky(src):
            calls["n"] += 1
            return "テスト ランク" if calls["n"] == 1 else ja(src)
        _, res, _ = self.run_catalogs(flaky, files=["c/i18n/funding.en.yaml"])
        self.assertEqual(res["fail"], 0)

    def test_link_target_is_copied_from_the_source(self):
        def mangle(src):
            return ja(src).replace("/makobench/tests/", "/makobench/test/")
        self.run_catalogs(mangle, files=["c/explainers.yaml"])
        out = self.out("c/i18n/explainers.ja.yaml")["strings"]
        self.assertIn("](/makobench/tests/)", out["/total/short"]["text"])

    def test_files_filter_runs_one_catalog(self):
        rig, _, _ = self.run_catalogs(files=["c/board.json"])
        self.assertTrue(os.path.exists(os.path.join(self.root, "c/i18n/board.ja.yaml")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "c/i18n/explainers.ja.yaml")))

    def test_force_resends_unlocked_strings(self):
        self.run_catalogs(files=["c/board.json"])
        rig, _, _ = self.run_catalogs(files=["c/board.json"], force=True)
        self.assertEqual(len(rig.sent), 3)

    def test_unreadable_out_file_is_rebuilt(self):
        write(os.path.join(self.root, "c/i18n/board.ja.yaml"), ": : not yaml [")
        _, res, _ = self.run_catalogs(files=["c/board.json"])
        self.assertEqual(res["fail"], 0)
        self.assertEqual(len(self.out("c/i18n/board.ja.yaml")["strings"]), 3)


class TestFailedRemembered(CatalogSite):
    """A string that fails verification stays English and is not re-sent every night; a changed
    English or a --force run tries it again."""

    def drop(self, src):
        return "テスト " + src.replace("{0}", "")

    def test_failed_string_is_remembered_and_not_resent(self):
        _, res, _ = self.run_catalogs(self.drop, files=["c/i18n/funding.en.yaml"])
        self.assertEqual(res["fail"], 1)
        ent = self.out("c/i18n/funding.ja.yaml")["strings"]["/a.ui/text"]
        self.assertNotIn("text", ent)
        self.assertEqual(ent["src"], tf.string_sha("{ranked} ranked of {total} models"))
        self.assertIn("placeholders", ent["failed"])
        st = tf.catalog_state(self.site, self.specs()["c/i18n/funding.en.yaml"], "ja")
        self.assertEqual((st["state"], st["pending"], st["failed"]), ("CURRENT", [], ["/a.ui/text"]))
        rig, _, _ = self.run_catalogs(files=["c/i18n/funding.en.yaml"])
        self.assertEqual(rig.sent, [])

    def test_force_or_a_changed_english_retries_it(self):
        self.run_catalogs(self.drop, files=["c/i18n/funding.en.yaml"])
        rig, res, _ = self.run_catalogs(files=["c/i18n/funding.en.yaml"], force=True)
        self.assertEqual(res["ok"], 1)
        self.assertIn("text", self.out("c/i18n/funding.ja.yaml")["strings"]["/a.ui/text"])
        self.run_catalogs(self.drop, files=["c/i18n/funding.en.yaml"], force=True)
        write(os.path.join(self.root, "c/i18n/funding.en.yaml"), FUNDING.replace("models", "models total"))
        rig, res, _ = self.run_catalogs(files=["c/i18n/funding.en.yaml"])
        self.assertEqual(len(rig.sent), 1)
        self.assertEqual(res["ok"], 1)

    def test_a_rig_error_is_not_remembered_as_a_failure(self):
        def boom(src):
            raise RuntimeError("connection reset")
        self.run_catalogs(boom, files=["c/i18n/funding.en.yaml"])
        path = os.path.join(self.root, "c/i18n/funding.ja.yaml")
        strings = self.out("c/i18n/funding.ja.yaml")["strings"] if os.path.exists(path) else {}
        self.assertNotIn("/a.ui/text", strings)


class TestPlaceholderMask(CatalogSite):
    """Hy-MT2 translates placeholder NAMES ({funded} -> {Financiado}). The model only ever sees
    numbered stand-ins; the real names go back in after it answers."""

    def test_model_never_sees_placeholder_names_and_names_come_back(self):
        def translating(src):          # translates any word in braces, keeps {0}-style tokens
            return "テスト " + re.sub(r"\{([A-Za-z_]\w*)\}", lambda m: "{" + m.group(1).upper() + "X}", src)
        rig, res, _ = self.run_catalogs(fn=translating)
        self.assertEqual(res["fail"], 0)
        self.assertFalse([s for s in rig.sent if re.search(r"\{[A-Za-z_]", s)], rig.sent)
        ent = self.out("c/i18n/funding.ja.yaml")["strings"]["/a.ui/text"]
        self.assertEqual(ent["text"], "テスト {ranked} ranked of {total} models")

    def test_a_dropped_stand_in_still_fails(self):
        rig, res, _ = self.run_catalogs(fn=lambda s: "テスト " + re.sub(r"\{\d+\}", "", s))
        self.assertGreater(res["fail"], 0)
        self.assertNotIn("text", self.out("c/i18n/funding.ja.yaml")["strings"]["/a.ui/text"])

    def test_mask_round_trip(self):
        masked, names = tf.mask_placeholders("Funding goal {goal}, {funded} so far ({goal}).")
        self.assertEqual(masked, "Funding goal {0}, {1} so far ({0}).")
        self.assertEqual(tf.unmask_placeholders("目標 {0}、{1}（{0}）", names), "目標 {goal}、{funded}（{goal}）")
        self.assertEqual(tf.mask_placeholders("no slots"), ("no slots", []))
        # a source that already has numeric braces is left alone (no ambiguity)
        self.assertEqual(tf.mask_placeholders("{0} and {name}"), ("{0} and {name}", []))


class TestVerify(unittest.TestCase):
    def test_faithful(self):
        self.assertEqual(tf.string_problems("Up to {n} of 20 [x](/a/)", "最大 {n} / 20 [x](/a/)", "ja"), [])

    def test_placeholder_lost(self):
        self.assertTrue(tf.string_problems("{n} models", "モデル", "ja"))

    def test_digit_lost(self):
        self.assertTrue(tf.string_problems("S >= 16 points", "S は点数です", "ja"))

    def test_arabic_indic_digits_count(self):
        self.assertEqual(tf.string_problems("Up to 20 points total", "ما يصل إلى ٢٠ نقطة", "ar"), [])

    def test_tag_lost(self):
        self.assertTrue(tf.string_problems("<strong>Columns</strong> picks", "列を選ぶ", "ja"))

    def test_echoed_sentence_fails_script_check(self):
        self.assertTrue(tf.string_problems("Search for a model below please", "Search for a model below please", "ja"))

    def test_short_label_may_stay_english(self):
        self.assertEqual(tf.string_problems("tok/s", "tok/s", "ja"), [])

    def test_added_explanation_line_fails(self):
        self.assertTrue(tf.string_problems("Total", "合計\n(Note: this means the sum)", "ja"))


class TestPlanStatusFiles(CatalogSite):
    def args(self, **kw):
        base = dict(site="t", langs=None, files=None, force=False)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_plan_lines_use_the_page_shape(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            tf.print_catalog_plan(self.site, ["ja"], None, False)
        lines = [l.split() for l in buf.getvalue().splitlines() if "->" in l]
        self.assertTrue(lines)
        for f in lines:
            self.assertEqual(f[3], "->")
            self.assertEqual(f[1], "ja")
        self.assertIn(["MISSING(2)", "ja", "c/explainers.yaml", "->", "c/i18n/explainers.ja.yaml"], lines)

    def test_resolve_files_accepts_a_catalog_source(self):
        self.assertEqual(tf.resolve_files(self.site, ["c/board.json"]), ["c/board.json"])

    def test_catalog_pending_counts(self):
        self.assertEqual(tf.catalog_pending(self.site, ["ja"]), 6)
        self.run_catalogs()
        self.assertEqual(tf.catalog_pending(self.site, ["ja"]), 0)


if __name__ == "__main__":
    unittest.main()


class FakeRunRig:
    """Stands in for Rig inside cmd_run (no network)."""

    def __init__(self, site):
        self.site = site
        self.sent = []

    def bench_lease(self):
        return None

    def live_parallel(self, model_id):
        return 1

    def chat(self, messages, max_tokens, temperature):
        src = messages[-1]["content"].split("\n\n", 1)[1]
        self.sent.append(src)
        return {"choices": [{"message": {"content": ja(src)}, "finish_reason": "stop"}]}


class TestCmdRun(CatalogSite):
    def setUp(self):
        super().setUp()
        self._state = tf.STATE_DIR
        tf.STATE_DIR = os.path.join(self.root, "_state")
        self._rig = tf.Rig
        self.rigs = []
        tf.Rig = lambda s: self.rigs.append(FakeRunRig(s)) or self.rigs[-1]

    def tearDown(self):
        tf.STATE_DIR = self._state
        tf.Rig = self._rig
        super().tearDown()

    def cmd(self, fn, **kw):
        base = dict(site="t", langs=["ja"], files=None, force=False, dry_run=False,
                    workers=1, no_warmup=True, limit=None, verbose=False, all=False)
        base.update(kw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = fn(argparse.Namespace(**base), {"t": self.site})
        return rc, buf.getvalue()

    def test_run_translates_catalogs_then_reports_nothing_to_do(self):
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertIn("6 catalog string(s)", out)
        self.assertTrue(os.path.exists(os.path.join(self.root, "c/i18n/board.ja.yaml")))
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0)
        self.assertIn("nothing to do", out)

    def test_run_files_names_one_catalog(self):
        rc, out = self.cmd(tf.cmd_run, files=["c/board.json"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.rigs[0].sent), 3)

    def test_dry_run_sends_nothing(self):
        rc, out = self.cmd(tf.cmd_run, dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(self.rigs, [])
        self.assertIn("c/explainers.yaml -> c/i18n/explainers.ja.yaml", out)

    def test_status_exits_1_while_strings_are_pending(self):
        rc, out = self.cmd(tf.cmd_status, site="t")
        self.assertEqual(rc, 1)
        self.assertIn("pending 6", out)
        self.cmd(tf.cmd_run, langs=["ja", "ar"])
        rc, out = self.cmd(tf.cmd_status, site="t")
        self.assertIn("pending 0", out)
