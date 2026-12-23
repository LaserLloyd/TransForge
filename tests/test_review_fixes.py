"""Regressions for the failure modes a review of the timer-run behaviour named."""
import json
import os
import subprocess
import sys
import textwrap
import time
import unittest
from unittest import mock

import test_english_leads as el
from _fakesf import FakeStudioForge
from test_english_leads import page, tf, write

HERE = os.path.dirname(os.path.abspath(__file__))


class _S(el._Site):
    def src(self, name):
        return os.path.join(self.root, f"content/projects/{name}.md")

    def state_of(self, name, lang="ja", site=None):
        return tf.classify(site or self.site, tf.load_manifest(site or self.site),
                           f"content/projects/{name}.md", lang)[0]

    def behind(self):
        with open(os.path.join(tf.STATE_DIR, "t-behind.json"), encoding="utf-8") as f:
            return json.load(f)

    def items(self, site=None):
        return tf.collect_pending([site or self.site])["items"]


# ------------------------------------------------- a page too long for a slot
SLOT = textwrap.dedent("""
    import argparse, os, sys
    sys.path.insert(0, {tests!r})
    import test_english_leads as el
    tf = el.tf
    root = sys.argv[1]
    tf.STATE_DIR = os.path.join(root, "_state")
    class Slow(el.FakeRig):
        def chat(self, messages, max_tokens, temperature):
            if "TOOLONG" in messages[-1]["content"]:
                os._exit(137)                  # the scheduler's hard kill
            return super().chat(messages, max_tokens, temperature)
    tf.Rig = Slow
    site = tf.SiteConfig("t", {{}}, dict(root=root, content_dirs=["content/projects"],
        languages=["ja"], translate_fields=["title"], prompt_template="hunyuan-mt",
        temperature=0.3, retry_on_verify_fail=0))
    sys.exit(tf.cmd_run(argparse.Namespace(site="t", langs=["ja"], files=None,
        force=False, dry_run=False, workers=1, no_warmup=True, limit=None,
        follow_english=False), {{"t": site}}))
""")


class TestTooLongForASlot(_S):
    def slot(self):
        return subprocess.run([sys.executable, "-c", SLOT.format(tests=HERE), self.root],
                              capture_output=True, text=True, timeout=60).returncode

    def test_it_cannot_block_the_pages_behind_it(self):
        write(self.src("aaa"), page("TOOLONG", "a", "b"))       # oldest of all
        os.utime(self.src("aaa"), (time.time() - 9 * 86400,) * 2)
        for name in ("bbb", "ccc"):
            write(self.src(name), page("i", "a", "b"))
        self.assertEqual(self.slot(), 137)
        self.assertEqual(self.slot(), 137)      # the others first, then it again
        self.assertEqual((self.state_of("bbb"), self.state_of("ccc")), ("CURRENT", "CURRENT"))
        (item,) = self.items()
        self.assertEqual((item["code"], item["needs_person"]), ("cut_off", False))
        self.assertIn("cut off 2 time(s)", item["reason"])
        self.assertEqual(self.slot(), 137)
        (item,) = self.items()
        self.assertIn("cut off 3 times", item["reason"])
        self.assertTrue(item["needs_person"])
        self.assertEqual(item["command"],
                         "transforge run --site t --files content/projects/aaa.md --langs ja")

    def test_a_deferred_page_is_not_counted_as_cut_off(self):
        write(self.src("aaa"), page("i", "a", "b"))

        class Leased(el.FakeRig):
            def chat(self, *a):
                raise tf.RigLeased("x", {"holder": "h"}, None)
        tf.Rig = lambda s: Leased(s)
        self.assertEqual(self.cmd(tf.cmd_run)[0], 6)
        self.assertEqual(tf.load_failures(self.site), {})


# ------------------------------------------------------------------ 403
class TestForbidden(_S):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"TF_TEST_KEY": "k"})
        env.start()
        self.addCleanup(env.stop)
        self.sf = FakeStudioForge().__enter__()
        self.addCleanup(lambda: self.sf.__exit__(None, None, None))
        self.site = self.make_site(backend="openai", endpoint=self.sf.url, concurrency=1,
                                   api_key_env="TF_TEST_KEY")
        tf.Rig = self._rig
        write(self.src("aaa"), page("i", "a", "b"))
        write(self.src("bbb"), page("i", "a", "b"))
        self.sf.route("POST", "/v1/chat/completions", 403, {"error": {}})

    def test_one_refused_input_fails_only_its_page(self):
        self.sf.route("GET", "/v1/models", 200, {"data": [{"id": self.site.model}]})
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertEqual(out.count("FAIL ["), 2, out)
        self.assertNotIn("STOP [", out)

    def test_a_403_on_everything_is_the_key(self):
        self.sf.route("GET", "/v1/models", 403, {})
        self.assertTrue(tf.Rig(self.site).key_refused())
        with self.assertRaises(tf.RigAuthError):
            tf.Rig(self.site).chat([{"role": "user", "content": "x"}], 10, 0.1)


class TestRedirect(_S):
    def test_keys_test_never_follows_one(self):
        with FakeStudioForge() as there, FakeStudioForge() as here:
            here.route("GET", "/api/leases", 302, {}, {"Location": there.url + "/x"})
            there.route("GET", "/x", 200, {})
            self.assertEqual(tf._probe(here.url + "/api/leases", "k")[0], "untested")
            self.assertEqual(there.requests, [])


# ------------------------------------------------------------- repetition
class TestRepetition(unittest.TestCase):
    def test_equal_cells_and_items_are_content(self):
        for src, out in [
            ("<tr>" + "<td>not tested</td>" * 4 + "</tr>",
             "<tr>" + "<td>nicht getestet</td>" * 4 + "</tr>"),
            ("| not tested | not tested | not tested | not tested |",
             "| nicht getestet | nicht getestet | nicht getestet | nicht getestet |"),
            ("- not tested\n" * 5, "- nicht getestet\n" * 5)]:
            self.assertEqual(tf.chatter_and_loops(src, out), [], out)

    def test_short_loops_and_repeated_blocks(self):
        for out in ("<p>" + "これは良い。" * 20 + "</p>", "<p>" + "wort " * 90 + "</p>",
                    "<li>Das ist ein Punkt.</li>\n" * 5):
            self.assertIn("repeated itself",
                          "; ".join(tf.chatter_and_loops("<li>One point.</li>", out)), out)

    def test_a_translated_sentence_starting_like_chatter(self):
        self.assertEqual(tf.chatter_and_loops("x", "<p>以下是翻译模型的排名。</p>"), [])
        self.assertTrue(tf.chatter_and_loops("x", "以下是翻译：\n内容"))


# ---------------------------------------------------- verify and pending
class TestExistingCopies(_S):
    def setUp(self):
        super().setUp()
        self.text = ("<p>This is the paragraph that says what the machine does when you run "
                     "it for the whole of the night with all the cards.</p>\n")
        other = ("<p>Der Rest steht hier in ganz normalem Deutsch für die Leser der Seite, damit sie "
                 "alles verstehen, was auf dieser Seite über die Maschine gesagt wird.</p>\n") * 2
        rest = self.text.replace("This is the paragraph", "There is one more paragraph which") * 2
        write(self.src_abs, "---\ntitle: T\n---\n\n" + self.text + rest)
        sib = "---\ntitle: T\n---\n\n" + self.text + other     # one paragraph never translated
        sib_de = os.path.join(self.root, tf.sibling_path(self.rel, "de"))
        write(sib_de, sib)
        self.site = self.make_site(languages=["de"])
        m = self.manifest()
        m.set(self.rel, "de", {"src_sha": tf.sha256_text(tf.read_text(self.src_abs)),
                               "out_sha": tf.sha256_text(sib), "cfg": self.site.cfg_hash()})
        m.save()

    def test_verify_warns_and_does_not_hold_a_publish(self):
        rc, out = self.cmd(tf.cmd_verify)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"WARN de {self.rel}: looks incomplete", out)
        self.assertNotIn("BAD ", out)

    def test_pending_names_it_with_the_command(self):
        data = tf.collect_pending([self.site])
        (item,) = data["items"]
        self.assertEqual((item["code"], data["up_to_date"], data["counts"]["incomplete"]),
                         ("looks_incomplete", True, 1))
        self.assertIn("--force --site t --files", item["command"])
        self.assertIn("1 published copy(ies) look incomplete", tf.summary_lines(data)[0])


class TestProseCache(_S):
    def test_findings_are_reused_until_a_text_changes(self):
        write(self.src_abs, page("i", "a", "b"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        with mock.patch.object(tf, "prose_problems", return_value=["x"]) as judge:
            self.assertEqual(self.items(), [])
            judge.assert_not_called()
            write(self.src_abs, page("i", "a", "b"))
            write(self.sib_abs, tf.read_text(self.sib_abs) + "<p>x</p>\n")
            self.assertEqual([i["code"] for i in self.items()], ["looks_incomplete"])


class TestStatusWritesNothing(_S):
    def test_the_manifest_is_left_alone(self):
        m = self.manifest()
        m.set("content/projects/gone.md", "ja", {"src_sha": "x"})
        m.save()
        before = tf.read_text(m.path)
        self.cmd(tf.cmd_status)
        self.assertEqual(tf.read_text(m.path), before)


class TestRetryFailed(_S):
    def test_only_the_failed_catalog_string_is_sent_again(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: Good one\nb:\n  title: Bad one\n")
        self.site = self.make_site(catalogs=[{"source": "d.yaml", "out": "i18n/d.{lang}.yaml",
                                              "select": ["/*/title"]}])
        spec = tf.catalog_specs(self.site)[0]
        tf.write_catalog_out(self.site, spec, "ja", ["/a/title", "/b/title"], {
            "/a/title": {"src": tf.string_sha("Good one"), "text": "良い"},
            "/b/title": {"src": tf.string_sha("Bad one"), "failed": "nope"}})
        (item,) = [i for i in self.items() if i["kind"] == "catalog"]
        self.assertEqual(item["command"],
                         "transforge run --retry-failed --site t --files d.yaml --langs ja")
        rc, out = self.cmd(tf.cmd_run, files=["d.yaml"], retry_failed=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent(), ["Bad one"])


# ---------------------------------------------------------------- journal
class TestJournal(_S):
    def setUp(self):
        super().setUp()
        write(self.src_abs, page("i", "a", "b"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.journal = os.path.join(tf.STATE_DIR, "t-inflight.json")

    def entry(self, **kw):
        return {**self.manifest().get(self.rel, "ja"), **kw}

    def test_saved_records_leave_the_journal(self):
        self.assertFalse(os.path.exists(self.journal))

    def test_a_file_that_is_not_what_was_to_be_written_is_not_taken_over(self):
        m = self.manifest()
        m.intend(self.rel, "ja", self.entry(out_sha="0" * 64, src_sha="new",
                                            translated_at="2999-01-01T00:00:00Z"))
        self.assertEqual(tf.Manifest("t").recover(self.site), 0)

    def test_an_older_note_never_replaces_a_newer_record(self):
        m = self.manifest()
        m.intend(self.rel, "ja", self.entry(src_sha="old",
                                            translated_at="2000-01-01T00:00:00Z"))
        fresh = tf.Manifest("t")
        self.assertEqual(fresh.recover(self.site), 0)
        self.assertNotEqual(fresh.get(self.rel, "ja")["src_sha"], "old")

    def test_relink_notes_the_copy_before_writing_it(self):
        write(os.path.join(self.root, "content/projects/bar.md"), page("i", "a", "b"))
        write(os.path.join(self.root, "content/projects/bar.ja.md"), "x")
        self.site = self.make_site(link_dirs=["projects"])
        sib = tf.read_text(self.sib_abs) + '<a href="/projects/bar/">l</a>\n'
        write(self.sib_abs, sib)
        real = tf.write_atomic

        def die_after(path, text, *a, **kw):
            real(path, text, *a, **kw)
            if path == self.sib_abs:
                raise KeyboardInterrupt
        with mock.patch.object(tf, "write_atomic", die_after), \
                self.assertRaises(KeyboardInterrupt):
            tf.relink_site(self.site, self.manifest(), ["ja"], None, False)
        with open(self.journal) as f:
            noted = json.load(f)[f"{self.rel}|ja"]
        self.assertEqual(noted["out_sha"], tf.sha256_text(tf.read_text(self.sib_abs)))


# ----------------------------------------------------- the rest of the net
class TestSmallGuards(_S):
    def test_a_refused_key_is_not_swallowed_by_the_nested_retries(self):
        class Dropper(el.FakeRig):
            def chat(self, messages, max_tokens, temperature):
                text = messages[-1]["content"] + messages[1 if len(messages) > 1 else 0]["content"]
                if "12" in text and "34" in text:
                    return {"choices": [{"message": {"content": "<ul>\n<li>訳</li>\n<li>訳"
                                         "</li>\n</ul>"}, "finish_reason": "stop"}]}
                raise tf.RigAuthError("refused")
        tr = tf.Translator(self.site, Dropper(self.site))
        chunk = "<ul>\n<li>There are 12 cards.</li>\n<li>There are 34 runs.</li>\n</ul>"
        with self.assertRaises(tf.RigAuthError):
            tr.translate_chunk(chunk, "ja")
        with mock.patch.object(tr, "translate_chunk", side_effect=tf.RigAuthError("no")), \
                self.assertRaises(tf.RigAuthError):
            tr._repair_by_pieces(chunk, chunk.replace("12", "").replace("34", ""), "ja")

    def test_a_refused_key_stops_the_catalogs(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: One\nb:\n  title: Two\n")
        site = self.make_site(catalogs=[{"source": "d.yaml", "out": "i18n/d.{lang}.yaml",
                                         "select": ["/*/title"]}])
        calls = []

        class Refused(el.FakeRig):
            def chat(self, *a):
                calls.append(1)
                raise tf.RigAuthError("refused")
        res = tf.run_catalogs(site, Refused(site), ["ja"])
        self.assertEqual((len(calls), res["fail"], res.get("auth")), (1, 0, True))

    def test_catalogs_take_one_turn(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: One\n")
        self.site = self.make_site(catalogs=[{"source": "d.yaml", "out": "i18n/d.{lang}.yaml",
                                              "select": ["/*/title"]}])
        write(self.src_abs, page("i", "a", "b"))
        tf.note_run(self.site, {}, catalogs_deferred=True)
        self.assertEqual(self.cmd(tf.cmd_run, stop_after=1e-9)[0], 6)
        self.assertFalse(self.behind()["catalogs_deferred"])

    def test_a_damaged_state_file_is_seeded_again_from_the_english(self):
        write(self.src_abs, page("i", "a", "b"))
        os.utime(self.src_abs, (time.time() - 9 * 86400,) * 2)
        write(os.path.join(tf.STATE_DIR, "t-behind.json"), '{"seeded": true, "pairs": 3}')
        self.cmd(tf.cmd_report, append=None)
        self.assertAlmostEqual((time.time() - self.behind()["pairs"][f"{self.rel}|ja"]) / 86400,
                               9, places=1)

    def test_recording_never_changes_the_outcome_of_a_run(self):
        write(self.src_abs, page("i", "a", "b"))
        with mock.patch.object(tf, "note_run", side_effect=RuntimeError("boom")):
            rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertIn("could not record", out)

    def test_an_unwritable_state_file_at_the_start_does_not_stop_the_run(self):
        write(self.src_abs, page("i", "a", "b"))
        with mock.patch.object(tf, "note_behind", side_effect=OSError("full")):
            rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.state_of("foo"), "CURRENT")

    def test_last_worked_needs_a_real_model_call(self):
        write(self.src_abs, page("i", "a", "b"))
        self.cmd(tf.cmd_run)
        with mock.patch.dict(os.environ, {"STUDIOFORGE_API_KEY": "k"}):
            write(self.src_abs, page("i", "a", "b").replace("2026-11-01", "2026-11-02"))
            with mock.patch.object(tf, "note_key") as note:
                self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        note.assert_not_called()

    def test_a_run_that_got_an_answer_records_the_key(self):
        with FakeStudioForge() as sf, mock.patch.dict(os.environ, {"TF_TEST_KEY": "k"}):
            site = self.make_site(backend="openai", endpoint=sf.url, concurrency=1,
                                  api_key_env="TF_TEST_KEY")
            sf.route("GET", "/v1/models", 200, {"data": [{"id": site.model}]})
            sf.route("POST", "/v1/chat/completions", 200,
                     {"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}]})
            tf.Rig = self._rig
            write(self.src_abs, page("i", "a", "b"))
            self.cmd(tf.cmd_run, site=site)
        self.assertIn("last_worked", tf.load_keys_seen()["TF_TEST_KEY"])

    def test_env_file_comments_are_not_part_of_the_key(self):
        path = os.path.join(self.root, "k.env")
        write(path, "A=abc  # the old one\nB='d # e' # note\n")
        self.assertEqual(tf.env_file_value([path], "A")[0], "abc")
        self.assertEqual(tf.env_file_value([path], "B")[0], "d # e")


# ------------------------------------------------------------ second review
class TestRunsOfEqualBlocks(unittest.TestCase):
    def cells(self, words):
        return "<tr>" + "".join(f"<td>{w}</td>" for w in words) + "</tr>"

    def test_short_equal_cells_are_content_whatever_their_length(self):
        for en, out in [(["No"] * 5, ["Nein"] * 5), (["Yes"] * 4, ["Evet"] * 4),
                        (["n/a"] * 4, ["nicht zutreffend"] * 4),
                        (["none", "no", "None", "not any"], ["keine"] * 4)]:
            self.assertEqual(tf.chatter_and_loops(self.cells(en), self.cells(out)), [], out)

    def test_one_translation_for_different_long_prose_is_a_loop(self):
        en = [f"Point number {w} is about something else entirely, as you can see."
              for w in ("one", "two", "three", "four")]
        self.assertTrue(tf.chatter_and_loops(self.cells(en), self.cells(["Ein Punkt hier."] * 4)))


class TestCatalogsAfterAKill(_S):
    def test_a_killed_page_gives_the_catalogs_the_next_turn(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: One\n")
        self.site = self.make_site(catalogs=[{"source": "d.yaml", "out": "i18n/d.{lang}.yaml",
                                              "select": ["/*/title"]}])
        write(self.src("aaa"), page("TOOLONG", "a", "b"))

        class Killed(el.FakeRig):
            def chat(self, *a):
                raise KeyboardInterrupt
        tf.Rig = lambda s: Killed(s)
        with mock.patch.object(tf, "_finish_run"), self.assertRaises(KeyboardInterrupt):
            self.cmd(tf.cmd_run)
        self.assertTrue(self.behind()["catalogs_deferred"])

    def test_a_cut_run_keeps_the_hand_text_of_a_string_not_yet_sent(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: New English\nb:\n  title: Locked new\n")
        site = self.make_site(follow_english=True, catalogs=[
            {"source": "d.yaml", "out": "i18n/d.{lang}.yaml", "select": ["/*/title"]}])
        spec = tf.catalog_specs(site)[0]
        have = {"/a/title": {"src": tf.string_sha("New English"), "failed": "x",
                             "hand_prev": {"src": "1", "text": "手書き"}},
                "/b/title": {"src": "old", "text": "手で固定", "lock": True}}
        tf.write_catalog_out(site, spec, "ja", list(have), have)
        tf.run_catalogs(site, el.FakeRig(site), ["ja"], gate=lambda: True,
                        follow=True, retry_failed=True)
        out = tf.read_catalog_out(os.path.join(self.root, "i18n/d.ja.yaml"))
        self.assertEqual(out, have)


class TestStuckPage(_S):
    def setUp(self):
        super().setUp()
        for name in ("aaa", "bbb"):
            write(self.src(name), page("i", "a", "b"))
        os.utime(self.src("aaa"), (time.time() - 9 * 86400,) * 2)
        self.rel_a = "content/projects/aaa.md"

    def stuck(self, n, pid=None):
        tf.note_attempt(self.site, self.rel_a, "ja", n)
        d = tf.load_failures(self.site)
        d[f"{self.rel_a}|ja"].update(last="2000-01-01T00:00:00+00:00", pid=pid)
        tf._save_failures(self.site, d)

    def test_it_stays_last_however_old_its_last_try(self):
        self.stuck(3)
        jobs, _ = tf.build_jobs(self.site, self.manifest(), ["ja"], None, False)
        self.assertEqual(os.path.basename(jobs[-1][0]), "aaa.md")

    def test_a_running_attempt_does_not_hide_three_cuts(self):
        with mock.patch.object(tf, "site_busy", return_value=True):
            self.stuck(4, os.getpid())
            code = {i["page"]: i["code"] for i in self.items()}[self.rel_a]
            self.assertEqual(code, "cut_off")
            tf.clear_failure(self.site, self.rel_a, "ja")
            self.stuck(1, os.getpid())
            code = {i["page"]: i["code"] for i in self.items()}[self.rel_a]
            self.assertEqual(code, "in_progress")


class TestPublicModelList(_S):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"TF_TEST_KEY": "bad"})
        env.start()
        self.addCleanup(env.stop)
        self.sf = FakeStudioForge().__enter__()
        self.addCleanup(lambda: self.sf.__exit__(None, None, None))
        self.site = self.make_site(backend="openai", endpoint=self.sf.url, concurrency=1,
                                   api_key_env="TF_TEST_KEY")
        tf.Rig = self._rig
        # never the machine's own config: it may name a real review service
        cfg = mock.patch.object(tf, "CONFIG_PATH", os.path.join(self.root, "config.toml"))
        cfg.start()
        self.addCleanup(cfg.stop)
        self.sf.route("GET", "/v1/models", 200, {"data": [{"id": self.site.model}]})

    def test_keys_test_does_not_claim_what_it_cannot_prove(self):
        rc, out = self.cmd(tf.cmd_keys, test=True, json=False)
        self.assertIn("TF_TEST_KEY: PRESENT (not proven", out)
        self.assertNotIn("ACCEPTED", out)

    def test_a_key_that_only_ever_gets_403_stops_the_run(self):
        self.sf.route("POST", "/v1/chat/completions", 403, {})
        for name in ("aaa", "bbb", "ccc", "ddd"):
            write(self.src(name), page("i", "a", "b"))
        tf.Rig = self._rig
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 2, out)
        self.assertEqual(out.count("FAIL ["), 2, out)


class TestDismiss(TestExistingCopies):
    def test_a_person_can_say_the_copy_is_right(self):
        (item,) = tf.collect_pending([self.site])["items"]
        self.assertIn("transforge accept --site t --files", item["next"])
        self.assertNotIn("BY HAND", item["next"])
        self.cmd(tf.cmd_accept, files=[self.rel], langs=["de"])
        self.assertEqual(tf.collect_pending([self.site])["items"], [])
        self.assertNotIn("WARN", self.cmd(tf.cmd_verify)[1])

    def test_a_hand_made_copy_is_named_as_one(self):
        m = self.manifest()
        m.set(self.rel, "de", {**m.get(self.rel, "de"), "hand": True})
        m.save()
        (item,) = tf.collect_pending([self.site])["items"]
        self.assertIn("BY HAND", item["next"])


class TestJournalKeepsTheUnsaved(_S):
    def test_save_drops_only_what_it_recorded(self):
        m = self.manifest()
        m.intend("content/projects/a.md", "ja", {"out_sha": "1"})
        m.intend("content/projects/b.md", "ja", {"out_sha": "2"})
        m.set("content/projects/a.md", "ja", {"out_sha": "1"})
        m.save()
        self.assertEqual(list(m._read_journal()), ["content/projects/b.md|ja"])


if __name__ == "__main__":
    unittest.main()
