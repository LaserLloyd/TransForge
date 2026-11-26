"""English leads: a sibling follows its English page, block by block.

What a visitor needs: every language shows the same facts as the English page,
soon after the English changes, without a human re-running or hand-fixing
anything. What was in the way:

  * a page was re-translated WHOLE when any byte of the English changed, so a
    one-line English edit re-rolled every paragraph (new wording, new chances
    to drop a number or break markup) and a hand correction anywhere on the
    page was thrown away -- or, if the sibling was hand-edited, the page was
    frozen forever (EDITED+STALE: protected, never updated);
  * nothing compared the NUMBERS of a page with its translation, the one fact
    class a benchmark site cannot get wrong;
  * hand-made siblings with no manifest record (UNTRACKED) could never become
    "out of date" at all;
  * a page that failed every night was retried first every night.

Contract pinned here:
  * the unit of reuse is an <h2> section; a section whose English text is
    unchanged keeps the sibling's text (hand edits included), only changed
    sections go to the model;
  * STALE pages do this by default (they carry no hand edit to lose);
    EDITED+STALE pages and hand-locked catalog strings follow English only
    behind `follow_english` (off by default);
  * numbers lost in translation are repaired by the run (see
    test_second_pass.py); a page whose number cannot be got across is written
    but never marked current.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest

import _netguard

_netguard.install(strict_exit=True)  # hermetic: no real sockets

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "transforge_el", os.path.join(REPO, "transforge.py"))
tf = importlib.util.module_from_spec(_spec)
sys.modules["transforge_el"] = tf
_spec.loader.exec_module(tf)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


FILLER = ("A long and steady paragraph of plain English prose that keeps every "
          "test page comfortably above the size floor the verifier applies to "
          "whole documents, so only the behaviour under test can fail it.")


def page(intro, sec_a, sec_b, title="Title"):
    return (f"---\ntitle: \"{title}\"\ndate: 2026-11-01\n---\n\n"
            f"<p>{intro}</p>\n<p>{FILLER}</p>\n\n<h2>Alpha</h2>\n<p>{sec_a}</p>\n\n"
            f"<h2>Beta</h2>\n<p>{sec_b}</p>\n")


def fake_ja(text):
    """A deterministic 'translation': tag the prose, keep the markup."""
    import re
    return re.sub(r">([^<>]+)<", lambda m: ">" + ("訳:" + m.group(1)
                  if m.group(1).strip() else m.group(1)) + "<", text)


class FakeRig:
    """Stands in for Rig inside cmd_run (no network); records every chunk."""

    def __init__(self, site):
        self.site = site
        self.sent = []

    def bench_lease(self):
        return None

    def blocking_lease(self):
        return None

    def live_parallel(self, model_id):
        return 1

    def release_lease(self):
        pass

    def chat(self, messages, max_tokens, temperature):
        user = messages[-1]["content"]
        if messages[0]["role"] == "system":
            src = messages[1]["content"]      # a corrective turn re-sends this chunk
        else:                                   # field-by-field / plain text
            src = user.split("\n\n", 1)[1] if "\n\n" in user else user
        self.sent.append(src)
        out = fake_ja(src) if "<" in src else "訳:" + src
        return {"choices": [{"message": {"content": out}, "finish_reason": "stop"}]}


class _Site(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self._state = tf.STATE_DIR
        tf.STATE_DIR = os.path.join(self.root, "_state")
        self.addCleanup(lambda: setattr(tf, "STATE_DIR", self._state))
        self._rig = tf.Rig
        self.rigs = []
        tf.Rig = lambda s: self.rigs.append(FakeRig(s)) or self.rigs[-1]
        self.addCleanup(lambda: setattr(tf, "Rig", self._rig))
        self.rel = "content/projects/foo.md"
        self.src_abs = os.path.join(self.root, self.rel)
        self.sib_abs = os.path.join(self.root, tf.sibling_path(self.rel, "ja"))
        self.site = self.make_site()

    def make_site(self, **kw):
        base = dict(root=self.root, content_dirs=["content/projects"],
                    languages=["ja"], translate_fields=["title"],
                    prompt_template="hunyuan-mt",
                    temperature=0.3, retry_on_verify_fail=0)
        base.update(kw)
        return tf.SiteConfig("t", {}, base)

    def cmd(self, fn, site=None, **kw):
        base = dict(site="t", langs=["ja"], files=None, force=False, dry_run=False,
                    workers=1, no_warmup=True, limit=None, verbose=False, all=False,
                    follow_english=False)
        base.update(kw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = fn(argparse.Namespace(**base), {"t": site or self.site})
        return rc, buf.getvalue()

    def sent(self):
        return [s for r in self.rigs for s in r.sent]

    def manifest(self):
        return tf.Manifest("t")


# ---------------------------------------------------------------- sections
class TestSections(unittest.TestCase):
    def test_cut_at_h2_lines_like_split_chunks(self):
        body = "<p>intro</p>\n\n<h2>A</h2>\n<p>a</p>\n\n<h2>B</h2>\n<p>b</p>"
        secs = tf.h2_sections(body)
        self.assertEqual(len(secs), 3)
        self.assertTrue(secs[1].startswith("<h2>A"))

    def test_leading_blank_lines_make_no_empty_section(self):
        self.assertEqual(len(tf.h2_sections("\n\n<h2>A</h2>\n<p>a</p>")), 1)

    def test_baseline_needs_matching_section_counts(self):
        site = tf.SiteConfig("t", {}, {"translate_fields": ["title"]})
        src = page("i", "a", "b")
        out = fake_ja(src)
        base = tf.section_baseline(site, src, out)
        self.assertEqual(len(base["src_sections"]), 3)
        self.assertIn("title", base["src_fields"])
        broken = out.replace("<h2>訳:Beta</h2>\n", "")
        self.assertEqual(tf.section_baseline(site, src, broken), {})


# --------------------------------------------------------- reuse on STALE
class TestStaleReusesUnchangedSections(_Site):
    def setUp(self):
        super().setUp()
        write(self.src_abs, page("intro 1", "alpha text", "beta text"))
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.first = list(self.sent())

    def test_first_run_records_a_section_baseline(self):
        e = self.manifest().get(self.rel, "ja")
        self.assertEqual(len(e["src_sections"]), 3)

    def test_only_the_changed_section_is_sent(self):
        write(self.src_abs, page("intro 1", "alpha text", "beta text CHANGED"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        new = self.sent()[n0:]
        self.assertEqual(len(new), 1, new)
        self.assertIn("beta text CHANGED", new[0])
        self.assertIn("REUSE", out)
        text = tf.read_text(self.sib_abs)
        self.assertIn("訳:beta text CHANGED", text)
        self.assertIn("訳:alpha text", text)

    def test_frontmatter_only_change_sends_nothing(self):
        write(self.src_abs, page("intro 1", "alpha text", "beta text").replace(
            "date: 2026-11-01", "date: 2026-11-02"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent()[n0:], [])
        self.assertIn("date: 2026-11-02", tf.read_text(self.sib_abs))
        self.assertEqual(tf.classify(self.site, self.manifest(), self.rel, "ja")[0],
                         "CURRENT")

    def test_changed_title_is_the_only_field_sent(self):
        write(self.src_abs, page("intro 1", "alpha text", "beta text", title="New"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent()[n0:], ["New"])

    def test_force_still_translates_from_scratch(self):
        write(self.src_abs, page("intro 1", "alpha text", "beta text CHANGED"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run, force=True, files=[self.rel])
        self.assertEqual(rc, 0, out)
        self.assertGreaterEqual(len(self.sent()[n0:]), 3)

    def test_a_section_whose_markup_no_longer_matches_is_still_kept(self):
        # the stored sibling section lost a link the English section has: its
        # English did not change, so it is not this run's to redo (second pass:
        # re-translating it threw hand corrections away)
        write(self.src_abs, page("intro 1", 'alpha <a href="/x/">l</a>', "beta text"))
        self.cmd(tf.cmd_run, force=True, files=[self.rel])
        sib = tf.read_text(self.sib_abs).replace('<a href="/x/">訳:l</a>', "訳:l")
        write(self.sib_abs, sib)
        m = self.manifest()
        e = m.get(self.rel, "ja")
        e["out_sha"] = tf.sha256_text(sib)
        m.set(self.rel, "ja", e)
        m.save()
        write(self.src_abs, page("intro 2", 'alpha <a href="/x/">l</a>', "beta text"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertFalse(any("alpha" in s for s in self.sent()[n0:]))
        self.assertIn("訳:intro 2", tf.read_text(self.sib_abs))


# ------------------------------------------------- blocks inside a section
class TestBlocks(unittest.TestCase):
    def test_a_code_listing_with_blank_lines_is_one_block(self):
        text = ("<p>a</p>\n\n<pre><code>x = 1\n\ny = 2\n</code></pre>\n\n"
                "<ul>\n<li>1</li>\n\n<li>2</li>\n</ul>\n\n```\nq\n\nr\n```")
        self.assertEqual(len(tf.text_blocks(text)), 4)


def flat_page(p1, p2, p3):
    """A page with no <h2>: one section, three paragraphs."""
    return (f"---\ntitle: \"Flat\"\n---\n\n<p>{p1}</p>\n\n<p>{FILLER}</p>\n\n"
            f"<p>{p2}</p>\n\n<p>{p3}</p>\n")


class TestBlockReuse(_Site):
    def setUp(self):
        super().setUp()
        write(self.src_abs, flat_page("one", "two", "three"))
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)

    def test_stale_flat_page_sends_only_the_changed_paragraph(self):
        write(self.src_abs, flat_page("one", "two", "three CHANGED"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent()[n0:], ["<p>three CHANGED</p>"])
        text = tf.read_text(self.sib_abs)
        self.assertIn("訳:three CHANGED", text)
        self.assertIn("訳:two", text)

    def test_follow_keeps_a_hand_fixed_paragraph_on_a_flat_page(self):
        sib = tf.read_text(self.sib_abs).replace("訳:one", "HAND one")
        write(self.sib_abs, sib)
        write(self.src_abs, flat_page("one", "two", "three v2"))
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        text = tf.read_text(self.sib_abs)
        self.assertIn("HAND one", text)
        self.assertIn("訳:three v2", text)
        self.assertEqual(self.sent()[-1:], ["<p>three v2</p>"])


# --------------------------------------------- hand edits: EDITED+STALE
class TestFollowEnglish(_Site):
    def setUp(self):
        super().setUp()
        write(self.src_abs, page("intro 1", "alpha text", "beta text"))
        self.cmd(tf.cmd_run)
        # a human corrects the Alpha section of the sibling
        sib = tf.read_text(self.sib_abs).replace("訳:alpha text", "HAND-FIXED alpha")
        write(self.sib_abs, sib)
        # then the English changes in Beta only
        write(self.src_abs, page("intro 1", "alpha text", "beta v2"))

    def test_without_the_switch_the_pair_stays_protected(self):
        self.assertEqual(tf.classify(self.site, self.manifest(), self.rel, "ja")[0],
                         "EDITED+STALE")
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent()[n0:], [])
        self.assertIn("HAND-FIXED alpha", tf.read_text(self.sib_abs))
        self.assertNotIn("beta v2", tf.read_text(self.sib_abs))

    def test_switch_follows_english_and_keeps_the_hand_fix(self):
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.sent()[n0:]), 1)
        text = tf.read_text(self.sib_abs)
        self.assertIn("HAND-FIXED alpha", text)
        self.assertIn("訳:beta v2", text)
        self.assertIn("FOLLOW(EDITED+STALE)", out)
        self.assertEqual(tf.classify(self.site, self.manifest(), self.rel, "ja")[0],
                         "CURRENT")

    def test_switch_from_config_works_too(self):
        site = self.make_site(follow_english=True)
        rc, out = self.cmd(tf.cmd_run, site=site)
        self.assertEqual(rc, 0, out)
        self.assertIn("訳:beta v2", tf.read_text(self.sib_abs))

    def test_switch_is_not_part_of_cfg_hash(self):
        self.assertEqual(self.make_site(follow_english=True).cfg_hash(),
                         self.site.cfg_hash())

    def test_a_pair_without_a_section_baseline_stays_protected(self):
        m = self.manifest()
        e = m.get(self.rel, "ja")
        e.pop("src_sections")
        m.set(self.rel, "ja", e)
        m.save()
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("beta v2", tf.read_text(self.sib_abs))
        self.assertIn("no section baseline", out)

    def test_dry_run_names_the_follow_job(self):
        rc, out = self.cmd(tf.cmd_run, follow_english=True, dry_run=True)
        self.assertIn("would translate [FOLLOW(EDITED+STALE)]", out)
        self.assertIn("1 of 3 section(s)", out)


# ------------------------------------------------------- baseline command
class TestBaseline(_Site):
    def setUp(self):
        super().setUp()
        self.v1 = page("intro 1", "alpha text", "beta text")
        write(self.src_abs, self.v1)
        self.cmd(tf.cmd_run)
        m = self.manifest()
        e = m.get(self.rel, "ja")
        for k in ("src_sections", "src_fields"):
            e.pop(k)
        m.set(self.rel, "ja", e)
        m.save()

    def baseline(self, **kw):
        base = dict(from_dirs=None, untracked_from=None, dry_run=False)
        base.update(kw)
        return self.cmd(tf.cmd_baseline, **base)

    def test_backfills_from_the_current_english_when_it_still_matches(self):
        rc, out = self.baseline()
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.manifest().get(self.rel, "ja")["src_sections"]), 3)

    def test_dry_run_writes_nothing(self):
        self.baseline(dry_run=True)
        self.assertNotIn("src_sections", self.manifest().get(self.rel, "ja"))

    def test_old_english_is_found_by_hash_in_a_backup_tree(self):
        snap = os.path.join(self.root, "_backup", "old", self.rel)
        write(snap, self.v1)
        write(self.src_abs, page("intro 1", "alpha text", "beta v2"))
        rc, out = self.baseline()
        self.assertNotIn("src_sections", self.manifest().get(self.rel, "ja"))
        rc, out = self.baseline(from_dirs=[os.path.join(self.root, "_backup")])
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.manifest().get(self.rel, "ja")["src_sections"]), 3)
        # and the next run re-sends only the changed section
        n0 = len(self.sent())
        self.cmd(tf.cmd_run)
        self.assertEqual(len(self.sent()[n0:]), 1)

    def test_untracked_hand_made_sibling_gets_a_protected_record(self):
        rel2 = "content/projects/bar.md"
        old = page("bar intro", "bar alpha", "bar beta")
        write(os.path.join(self.root, rel2), old)
        write(os.path.join(self.root, tf.sibling_path(rel2, "ja")),
              fake_ja(old).replace("訳:", "HAND:"))
        snapdir = os.path.join(self.root, "_snap")
        write(os.path.join(snapdir, rel2), old)
        write(os.path.join(self.root, rel2), page("bar intro", "bar alpha", "bar v2"))
        self.assertEqual(tf.classify(self.site, self.manifest(), rel2, "ja")[0], "UNTRACKED")
        rc, out = self.baseline(untracked_from=snapdir)
        self.assertEqual(rc, 0, out)
        m = self.manifest()
        self.assertTrue(m.get(rel2, "ja")["hand"])
        self.assertEqual(tf.classify(self.site, m, rel2, "ja")[0], "EDITED+STALE")
        # a plain run leaves it alone; the switch follows the English
        n0 = len(self.sent())
        self.cmd(tf.cmd_run, files=[rel2])
        self.assertEqual(self.sent()[n0:], [])
        self.cmd(tf.cmd_run, files=[rel2], follow_english=True)
        text = tf.read_text(os.path.join(self.root, tf.sibling_path(rel2, "ja")))
        self.assertIn("HAND:bar alpha", text)
        self.assertIn("訳:bar v2", text)

    def test_live_site_as_snapshot_only_for_siblings_newer_than_english(self):
        rel2 = "content/projects/bar.md"
        src2 = os.path.join(self.root, rel2)
        sib2 = os.path.join(self.root, tf.sibling_path(rel2, "ja"))
        old = page("bar intro", "bar alpha", "bar beta")
        write(src2, old)
        write(sib2, fake_ja(old))
        os.utime(src2, (1000, 1000))
        os.utime(sib2, (2000, 2000))
        rc, out = self.baseline(untracked_from=self.root, dry_run=True)
        self.assertIn("1 hand-made record(s)", out)
        os.utime(src2, (3000, 3000))          # English edited after the sibling
        rc, out = self.baseline(untracked_from=self.root, dry_run=True)
        self.assertIn("0 hand-made record(s)", out)
        self.assertIn("the English changed after the sibling was written", out)

    def test_hand_record_with_unchanged_english_is_plain_edited(self):
        rel2 = "content/projects/bar.md"
        old = page("bar intro", "bar alpha", "bar beta")
        write(os.path.join(self.root, rel2), old)
        write(os.path.join(self.root, tf.sibling_path(rel2, "ja")), fake_ja(old))
        snapdir = os.path.join(self.root, "_snap")
        write(os.path.join(snapdir, rel2), old)
        self.baseline(untracked_from=snapdir)
        self.assertEqual(tf.classify(self.site, self.manifest(), rel2, "ja")[0], "EDITED")


# ------------------------------------------------------------- numbers
class TestNumbers(unittest.TestCase):
    def test_lost_number_is_reported(self):
        self.assertEqual(tf.number_deltas("<p>It scored 21.7 at $0.32.</p>",
                                          "<p>Es erzielte 27,1 für 0,32 $.</p>", "de"),
                         ["21.7"])

    def test_local_number_formats_are_not_losses(self):
        src = "<p>1,915 tests on 2026-10-09, 159.2 s, 93/93</p>"
        for lang, out in (("de", "<p>1.915 Tests am 09.10.2026, 159,2 s, 93/93</p>"),
                          ("fr", "<p>1\u202f915 tests le 09/10/2026, 159,2 s, 93/93</p>"),
                          ("ar", "<p>١٬٩١٥ اختبار في 2026-10-09، ١٥٩٫٢ ث، 93/93</p>"),
                          ("ja", "<p>2026年10月9日に1915件、159.2秒、93/93</p>")):
            self.assertEqual(tf.number_deltas(src, out, lang), [], lang)

    def test_a_month_written_as_a_word_is_not_a_loss(self):
        self.assertEqual(tf.number_deltas("<p>as of 2026-11-26</p>",
                                          "<p>на 26 ноября 2026 года</p>", "ru"), [])
        self.assertEqual(tf.number_deltas("<p>as of 2026-11-26</p>",
                                          "<p>на 25 ноября 2026 года</p>", "ru"), ["26"])

    def test_cjk_billions_are_not_losses(self):
        self.assertEqual(tf.number_deltas("<p>a 120B model and a 30B MoE</p>",
                                          "<p>1200億パラメータと300億のMoE</p>", "ja"), [])

    def test_code_urls_and_attributes_are_ignored(self):
        src = ('<p>See <a href="/p/v2-2026/">it</a> and <code>port 8188</code>'
               ' at https://x.example/123456 <img src="a-640.png" width="640"></p>')
        self.assertEqual(tf.number_deltas(src, "<p>見て</p>", "ja"), [])

    def test_single_digits_are_ignored(self):
        self.assertEqual(tf.number_deltas("<p>5 of 7</p>", "<p>五つ</p>", "ja"), [])

    def test_frontmatter_fields_are_checked_too(self):
        site = tf.SiteConfig("t", {}, {"translate_fields": ["title"]})
        src = '---\ntitle: "Scores 15.3"\n---\n\n<p>x</p>\n'
        out = '---\ntitle: "Punktzahl"\n---\n\n<p>x</p>\n'
        self.assertEqual(tf.number_problems(src, out, "de", site), ["15.3"])


class TestChunkRetriesOnLostNumbers(unittest.TestCase):
    class Rig:
        def __init__(self, replies):
            self.replies = list(replies)
            self.calls = 0

        def chat(self, messages, max_tokens, temperature):
            self.calls += 1
            return {"choices": [{"message": {"content": self.replies.pop(0)},
                                 "finish_reason": "stop"}]}

    def site(self):
        return tf.SiteConfig("t", {}, {"temperature": 0.3})

    def test_one_retry_fixes_a_dropped_number(self):
        rig = self.Rig(["<p>スコアは高い</p>", "<p>スコアは21.7</p>"])
        out = tf.Translator(self.site(), rig).translate_chunk("<p>Score 21.7</p>", "ja")
        self.assertEqual(out, "<p>スコアは21.7</p>")
        self.assertEqual(rig.calls, 2)

    def test_a_number_loss_never_fails_the_chunk(self):
        rig = self.Rig(["<p>スコアは高い</p>", "<p>スコアはとても高い</p>"])
        out = tf.Translator(self.site(), rig).translate_chunk("<p>Score 21.7</p>", "ja")
        self.assertEqual(out, "<p>スコアは高い</p>")
        self.assertEqual(rig.calls, 2)


class TestRunFlagsLostNumbers(_Site):
    def test_flag_in_output_manifest_and_report(self):
        write(self.src_abs, page("score 21.7", "a", "b"))

        class NumberEater(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                r = super().chat(messages, max_tokens, temperature)
                c = r["choices"][0]["message"]["content"]
                r["choices"][0]["message"]["content"] = c.replace("21.7", "high")
                return r
        tf.Rig = lambda s: self.rigs.append(NumberEater(s)) or self.rigs[-1]
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertIn("numbers still missing", out)
        self.assertEqual(self.manifest().get(self.rel, "ja")["attention"]["numbers"],
                         ["21.7"])
        rc, rep = self.cmd(tf.cmd_report, append=None)
        self.assertIn("NEED ATTENTION", rep)


# ------------------------------------------------- failure memory / order
class TestRepeatFailuresGoLast(_Site):
    def test_failed_pair_is_ordered_after_fresh_ones(self):
        for name in ("aaa", "zzz"):
            write(os.path.join(self.root, f"content/projects/{name}.md"),
                  page(name, "a", "b"))
        tf.record_failure(self.site, "content/projects/aaa.md", "ja", "boom")
        jobs, _ = tf.build_jobs(self.site, self.manifest(), ["ja"], None, False)
        self.assertEqual([j[0] for j in jobs][-1], "content/projects/aaa.md")

    def test_run_records_and_clears_failures(self):
        write(self.src_abs, page("i", "a", "b"))

        class Broken(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                return {"choices": [{"message": {"content": "<p>x"},
                                     "finish_reason": "stop"}]}
        tf.Rig = lambda s: self.rigs.append(Broken(s)) or self.rigs[-1]
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        fails = tf.load_failures(self.site)
        self.assertEqual(fails[tf.manifest_key(self.rel, "ja")]["n"], 1)
        rc, rep = self.cmd(tf.cmd_report, append=None)
        self.assertIn("failing", rep)
        tf.Rig = lambda s: self.rigs.append(FakeRig(s)) or self.rigs[-1]
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertEqual(tf.load_failures(self.site), {})


# ------------------------------------------------------- status summary
class TestStatusSaysWhatTheVisitorSees(_Site):
    def test_summary_line(self):
        write(self.src_abs, page("i", "a", "b"))
        self.cmd(tf.cmd_run)
        rc, out = self.cmd(tf.cmd_status)
        self.assertIn("ja: 1 of 1 match the current English", out)
        write(self.src_abs, page("i", "a", "b2"))
        rc, out = self.cmd(tf.cmd_status)
        self.assertIn("ja: 0 of 1 match the current English", out)


# ------------------------------------------------- catalogs: locked strings
class TestLockedCatalogStrings(_Site):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.root, "c/ui.en.yaml"), "a:\n  text: Hello world friend\n")
        self.site = self.make_site(catalogs=[{"source": "c/ui.en.yaml",
                                              "out": "c/ui.{lang}.yaml",
                                              "select": ["/*/text"]}])
        self.cmd(tf.cmd_run)
        p = os.path.join(self.root, "c/ui.ja.yaml")
        doc = tf._load_data(p)
        doc["strings"]["/a/text"]["text"] = "手で直した"
        doc["strings"]["/a/text"]["lock"] = True
        tf.write_catalog_out(self.site, tf.catalog_specs(self.site)[0], "ja",
                             ["/a/text"], doc["strings"])
        write(os.path.join(self.root, "c/ui.en.yaml"), "a:\n  text: Hello new world\n")

    def entry(self):
        return tf._load_data(os.path.join(self.root, "c/ui.ja.yaml"))["strings"]["/a/text"]

    def test_lock_holds_without_the_switch(self):
        self.cmd(tf.cmd_run)
        self.assertEqual(self.entry()["text"], "手で直した")

    def test_switch_retranslates_and_keeps_the_hand_text_for_reference(self):
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        e = self.entry()
        self.assertEqual(e["text"], "訳:Hello new world")
        self.assertNotIn("lock", e)
        self.assertEqual(e["hand_prev"]["text"], "手で直した")


if __name__ == "__main__":
    unittest.main()
