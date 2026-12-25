"""Things that break underneath a run, injected one at a time: what a person is
told, and that nothing is lost or left half-written."""
import errno
import json
import os
import time
import unittest
from unittest import mock

import test_english_leads as el
from _fakesf import FakeStudioForge
from test_english_leads import page, tf, write

PAGE = page("intro", "alpha", "beta")


def reply(text, finish="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish}]}


class _H(el._Site):
    def setUp(self):
        super().setUp()
        for target, value in ((tf, "CONFIG_PATH"),):
            p = mock.patch.object(target, value, os.path.join(self.root, "config.toml"))
            p.start()
            self.addCleanup(p.stop)
        write(self.src_abs, PAGE)

    def names(self):
        return sorted(os.listdir(os.path.dirname(self.src_abs)))

    def items(self):
        return {i["code"]: i for i in tf.collect_pending([self.site])["items"]}


class _Served(_H):
    """A real HTTP server behind the cloud-style backend."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"TF_K": "k"})
        env.start()
        self.addCleanup(env.stop)
        nap = mock.patch.object(tf.time, "sleep")       # no real back-off waits
        nap.start()
        self.addCleanup(nap.stop)
        self.sf = FakeStudioForge().__enter__()
        self.addCleanup(lambda: self.sf.__exit__(None, None, None))
        tf.Rig = self._rig
        self.site = self.cloud()
        self.sf.route("GET", "/v1/models", 200, {"data": [{"id": "stub"}]})

    def cloud(self, **kw):
        return self.make_site(backend="openai", endpoint=self.sf.url, model="stub",
                              api_key_env="TF_K", concurrency=1, **kw)

    def answer(self, status, payload):
        self.sf.route("POST", "/v1/chat/completions", status, payload)


class TestModelServer(_Served):
    def run_warm(self, **kw):
        return self.cmd(tf.cmd_run, no_warmup=False, **kw)

    def assert_nothing_happened(self, rc, out):
        self.assertEqual(rc, 4, out)
        self.assertFalse(os.path.exists(self.sib_abs), out)
        self.assertEqual(tf.load_failures(self.site), {}, "not the page's fault")

    def test_unreachable(self):
        self.site.endpoint = "http://127.0.0.1:9"
        rc, out = self.run_warm()
        self.assert_nothing_happened(rc, out)
        self.assertIn("unreachable", out)

    def test_answers_that_are_no_answer(self):
        for status, payload in ((200, b"<html>gateway error</html>"), (503, {}),
                                (200, {"unexpected": 1})):
            self.answer(status, payload)
            rc, out = self.cmd(tf.cmd_run)
            self.assert_nothing_happened(rc, out)
            self.assertIn("WAIT [", out)

    def test_it_stops_after_three_instead_of_walking_every_page(self):
        for n in range(8):
            write(os.path.join(self.root, f"content/projects/p{n}.md"), PAGE)
        self.answer(503, {})
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 4, out)
        self.assertEqual(out.count("WAIT ["), 3, out)
        self.assertIn("stopped answering", out)

    def test_board_texts_stop_too_and_the_run_says_unreachable(self):
        os.remove(self.src_abs)
        write(os.path.join(self.root, "d.yaml"),
              "".join(f"k{i}:\n  title: Text {i}\n" for i in range(6)))
        self.site = self.cloud(catalogs=[{"source": "d.yaml", "out": "i18n/d.{lang}.yaml",
                                          "select": ["/*/title"]}])
        self.answer(503, {"error": "busy"})
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 4, out)
        self.assertEqual(out.count("WAIT ["), 3)
        self.assertIn("stopped answering", out)

    def test_an_oversized_reply_is_refused(self):
        self.answer(200, b"x" * (tf.MAX_REPLY_BYTES + 10))
        rc, out = self.cmd(tf.cmd_run)
        self.assert_nothing_happened(rc, out)

    def test_cut_off_or_wrong_language_is_never_written(self):
        for text, finish in (("<p>訳", "length"), ("This is all still in English.", "stop")):
            self.answer(200, reply(text, finish))
            rc, out = self.cmd(tf.cmd_run)
            self.assertEqual(rc, 1, out)
            self.assertFalse(os.path.exists(self.sib_abs), out)


class TestDiskFull(_H):
    def full(self, match):
        real = tf.write_atomic

        def write_atomic(path, text, *a, **k):
            if path.endswith(match):
                raise OSError(errno.ENOSPC, "No space left on device", path)
            return real(path, text, *a, **k)
        return mock.patch.object(tf, "write_atomic", write_atomic)

    def test_writing_a_page(self):
        with self.full(".ja.md"):
            rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertIn("the disk is full", out)
        self.assertFalse(os.path.exists(self.sib_abs))
        self.assertEqual(tf.load_failures(self.site).get(f"{self.rel}|ja", {}).get("n", 0), 0)

    def test_writing_the_manifest_is_recovered_from_the_note(self):
        with self.full("-manifest.json"):
            rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertIn("the disk is full", out)
        m = tf.load_manifest(self.site)
        self.assertEqual(tf.classify(self.site, m, self.rel, "ja")[0], "CURRENT")

    def test_writing_a_catalog(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: One\n")
        self.site = self.make_site(catalogs=[{"source": "d.yaml", "out": "i18n/d.{lang}.yaml",
                                              "select": ["/*/title"]}])
        with self.full("d.ja.yaml"):
            rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertIn("the disk is full", out)
        self.assertFalse(os.path.exists(os.path.join(self.root, "i18n/d.ja.yaml")))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)      # room again: it catches up
        self.assertTrue(os.path.exists(os.path.join(self.root, "i18n/d.ja.yaml")))

    def test_no_backup_no_overwrite(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        before = tf.read_text(self.sib_abs)
        write(self.src_abs, page("changed", "alpha", "beta"))
        with mock.patch.object(tf.shutil, "copy2",
                               side_effect=OSError(errno.ENOSPC, "full", "x")):
            rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertEqual(tf.read_text(self.sib_abs), before)

    def test_a_failed_write_leaves_no_litter_and_the_old_file(self):
        write(self.sib_abs, "old")
        with mock.patch.object(tf.os, "replace", side_effect=OSError(errno.ENOSPC, "full")):
            with self.assertRaises(OSError):
                tf.write_atomic(self.sib_abs, "new")
        self.assertEqual(tf.read_text(self.sib_abs), "old")
        self.assertEqual([n for n in self.names() if n.endswith(".tmp")], [])


class TestDamagedState(_H):
    def test_each_state_file_falls_back_to_its_previous_good_copy(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        write(self.src_abs, page("changed", "alpha", "beta"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        m = tf.Manifest("t")
        write(m.path, "{half a fi")
        self.assertIsNotNone(tf.Manifest("t").get(self.rel, "ja"))
        tf.record_failure(self.site, self.rel, "ja", "a")
        tf.record_failure(self.site, self.rel, "ja", "b")
        write(tf._failures_path(self.site), "\0\0\0")
        self.assertEqual(tf.load_failures(self.site)[f"{self.rel}|ja"]["why"], "a")


class TestTwoAtOnce(_H):
    @unittest.skipIf(os.name == "nt", "native Windows has no fcntl: the site lock "
                     "only warns there")
    def test_the_second_writer_stands_down(self):
        with tf.site_lock("t"):
            with self.assertRaises(SystemExit) as e, tf.site_lock("t"):
                pass
        self.assertEqual(e.exception.code, tf.SITE_BUSY)


class TestSiteUnderneath(_H):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.copy = tf.read_text(self.sib_abs)

    def test_an_empty_or_half_saved_english_page_wipes_nothing(self):
        for text in ("", "---\ntitle: T\n"):
            write(self.src_abs, text)
            rc, out = self.cmd(tf.cmd_run)
            self.assertIn("empty, half-written", out)
            self.assertEqual(tf.read_text(self.sib_abs), self.copy)

    def test_a_missing_content_folder_forgets_nothing(self):
        moved = os.path.join(self.root, "moved")
        os.rename(os.path.join(self.root, "content/projects"), moved)
        with self.assertRaises(SystemExit) as e:
            self.cmd(tf.cmd_run)
        self.assertEqual(e.exception.code, 2)
        self.cmd(tf.cmd_status)
        self.assertIsNotNone(tf.Manifest("t").get(self.rel, "ja"))

    def test_english_edited_while_it_is_translated(self):
        src = self.src_abs
        write(src, page("changed once", "alpha", "beta"))

        class Edits(el.FakeRig):
            def chat(self, *a):
                write(src, page("changed twice", "alpha", "beta"))
                return super().chat(*a)
        tf.Rig = lambda s: Edits(s)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 6, out)
        self.assertEqual(tf.read_text(self.sib_abs), self.copy)

    def test_a_deleted_or_renamed_page_is_named_and_its_record_kept(self):
        os.rename(self.src_abs, self.src_abs.replace("foo", "bar"))
        self.cmd(tf.cmd_run)
        self.assertIsNotNone(tf.Manifest("t").get(self.rel, "ja"))
        item = self.items()["orphan"]
        self.assertEqual((item["page"], item["needs_person"]), (self.rel, True))


class TestClockJumps(_H):
    def test_times_in_the_future_do_not_stick(self):
        key = f"{self.rel}|ja"
        write(os.path.join(tf.STATE_DIR, "t-behind.json"),
              json.dumps({"pairs": {key: time.time() + 9 * 86400}, "catalogs": {}, "seeded": True}))
        rows = tf.scan_site(self.site, self.manifest())
        self.assertLessEqual(tf.behind_since(self.site, rows, {})[1][key], time.time())
        order = tf._job_order({key: {"n": 1, "last": "2999-01-01T00:00:00+00:00"}}, {})
        self.assertEqual(order((self.rel, "ja"))[1], 0)


class TestOnHold(_H):
    def test_pending_says_why_nothing_runs_until_a_run_writes(self):
        self.cmd(tf.cmd_hold, reason=["the", "card", "is", "lent", "out"], clear=False)
        lines = "\n".join(tf.summary_lines(tf.collect_pending([self.site])))
        self.assertEqual(lines.count("On hold for less than a day: the card is lent out."), 1)
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.assertEqual(tf.collect_pending([self.site])["holds"], {})

    def test_a_clean_run_with_nothing_to_do_ends_the_hold(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.cmd(tf.cmd_hold, reason=["lent"], clear=False)
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.assertEqual(tf.collect_pending([self.site])["holds"], {})


class TestAway(_Served):
    def setUp(self):
        super().setUp()
        self.answer(200, reply("x"))
        self.cloud_server = FakeStudioForge().__enter__()
        self.addCleanup(lambda: self.cloud_server.__exit__(None, None, None))
        self.cloud_server.route("GET", "/v1/models", 200, {"data": [{"id": "far"}]})
        self.cloud_server.route("POST", "/v1/chat/completions", 500, {})

    def away_site(self, **away):
        base = dict(endpoint=self.cloud_server.url, model="far", api_key_env="TF_K",
                    after_hours=24, usd_per_million_tokens=2.0, concurrency=1)
        site = self.cloud(away={**base, **away})
        site.endpoint = "http://127.0.0.1:9"            # the local model is away
        return site

    def waited(self, hours):
        os.utime(self.src_abs, (time.time() - hours * 3600,) * 2)

    def asked(self):
        return [r for r in self.cloud_server.requests if r["method"] == "POST"]

    def test_off_unless_switched_on(self):
        self.waited(99)
        rc, out = self.cmd(tf.cmd_run, no_warmup=False, site=self.away_site())
        self.assertEqual(rc, 4, out)
        self.assertIn("configured but off", out)
        self.assertEqual(self.cloud_server.requests, [])

    def test_on_but_nothing_has_waited_long_enough(self):
        self.waited(1)
        rc, out = self.cmd(tf.cmd_run, no_warmup=False, site=self.away_site(enabled=True))
        self.assertEqual(rc, 4, out)
        self.assertEqual(self.cloud_server.requests, [])

    def test_on_and_waited_says_the_cost_and_uses_it(self):
        self.waited(99)
        rc, out = self.cmd(tf.cmd_run, no_warmup=False, site=self.away_site(enabled=True))
        self.assertIn("AWAY: the local model cannot be used; sending 1 page job(s) to far", out)
        self.assertIn("USD", out)
        self.assertTrue(self.asked())

    def test_the_cap_holds(self):
        self.waited(99)
        rc, out = self.cmd(tf.cmd_run, no_warmup=False, site=self.away_site(enabled=True, max_chars=10))
        self.assertEqual((rc, self.asked()), (4, []), out)


class TestRestore(_H):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.first = tf.read_text(self.sib_abs)
        write(self.src_abs, page("changed", "alpha", "beta"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.second = tf.read_text(self.sib_abs)

    def restore(self, **kw):
        base = dict(files=[self.rel], list=False, stamp=None, dry_run=False)
        base.update(kw)
        return self.cmd(tf.cmd_restore, **base)

    def test_list_dry_run_then_restore_and_it_stays(self):
        self.assertIn("content/projects/foo.ja.md: ", self.restore(list=True)[1])
        self.restore(dry_run=True)
        self.assertEqual(tf.read_text(self.sib_abs), self.second)
        rc, out = self.restore()
        self.assertEqual(rc, 0, out)
        self.assertEqual(tf.read_text(self.sib_abs), self.first)
        write(self.src_abs, page("changed again", "alpha", "beta"))
        self.assertEqual(tf.classify(self.site, tf.Manifest("t"), self.rel, "ja")[0],
                         "EDITED+STALE")

    def test_what_it_replaced_can_be_had_back(self):
        self.restore()
        stamp = [s for s in tf.backup_index(self.site)[tf.sibling_path(self.rel, "ja")]
                 if s.endswith("-restore")][0]
        self.restore(stamp=stamp)
        self.assertEqual(tf.read_text(self.sib_abs), self.second)

    def test_no_backup_is_said(self):
        rc, out = self.restore(stamp="19990101-000000")
        self.assertEqual(rc, 1)
        self.assertIn("no backup of", out)

    def test_a_catalog_file_is_backed_up_and_restorable(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: One\n")
        self.site = self.make_site(catalogs=[{"source": "d.yaml", "out": "i18n/d.{lang}.yaml",
                                              "select": ["/*/title"]}])
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        out_abs = os.path.join(self.root, "i18n/d.ja.yaml")
        old = tf.read_text(out_abs)
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: Two\n")
        time.sleep(1.1)
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.assertEqual(self.restore(files=["d.yaml"])[0], 0)
        self.assertEqual(tf.read_text(out_abs), old)


class TestAccept(_H):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        write(self.sib_abs, tf.read_text(self.sib_abs) + "<p>手で直した</p>\n")

    def entry(self):
        return tf.Manifest("t").get(self.rel, "ja")

    def test_a_corrected_copy_stays_protected(self):
        rc, out = self.cmd(tf.cmd_accept, files=[self.rel], release=False)
        self.assertIn("still protected", out)
        self.assertTrue(self.entry()["hand"])

    def test_release_hands_it_back(self):
        self.cmd(tf.cmd_accept, files=[self.rel], release=True)
        self.assertNotIn("hand", self.entry())


class TestStuckPageInTimerRuns(_H):
    def test_it_is_left_for_a_hand_run(self):
        tf.note_attempt(self.site, self.rel, "ja", 3)
        rc, out = self.cmd(tf.cmd_run, stop_after=300)
        self.assertIn("HELD [", out)
        self.assertFalse(os.path.exists(self.sib_abs))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.assertTrue(os.path.exists(self.sib_abs))


class TestNewModel(_H):
    def test_a_string_the_old_model_failed_is_tried_once_more(self):
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: One\n")
        site = self.make_site(model="new", catalogs=[
            {"source": "d.yaml", "out": "i18n/d.{lang}.yaml", "select": ["/*/title"]}])
        spec = tf.catalog_specs(site)[0]
        tf.write_catalog_out(site, spec, "ja", ["/a/title"], {"/a/title": {
            "src": tf.string_sha("One"), "failed": "x", "model": "old"}})
        self.assertEqual(len(tf.catalog_state(site, spec, "ja")["pending"]), 1)


class TestVerifyJudgesWhatItCan(_H):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)

    def changed_copy(self, old, new):
        write(self.sib_abs, tf.read_text(self.sib_abs).replace(old, new, 1))

    def test_a_copy_waiting_for_a_run_is_behind_not_broken(self):
        write(self.src_abs, PAGE + "<p>A new paragraph with a <a href=\"/x/\">link</a>.</p>\n")
        rc, out = self.cmd(tf.cmd_verify)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"BEHIND {self.rel}: ja", out)

    def test_an_added_paragraph_warns_a_lost_one_fails_with_the_command(self):
        self.changed_copy("</p>", "</p>\n<p>そして。</p>")
        rc, out = self.cmd(tf.cmd_verify)
        self.assertEqual(rc, 0, out)
        self.assertIn("WARN ja", out)
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("<p>", "").replace("</p>", ""))
        rc, out = self.cmd(tf.cmd_verify)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"fix: transforge run --force --site t --files {self.rel} --langs ja", out)

    def test_harmless_differences(self):
        self.assertEqual(tf.link_target_problems('<a href="https://a.example/">x</a>',
                                                 '<a href="https://a.example">x</a>', "ja",
                                                 self.site), [])
        self.assertEqual(tf.foreign_addresses("[x](https://a.example/)",
                                              "[x](https://a.example)", "ja"), [])
        self.assertEqual(tf.html_shape_deltas('<text x="1">a</text>',
                                              '<text x="1" text-anchor="end">a</text>'), [])


class TestAllLanguagesInTheHint(_H):
    def test_accept_names_every_flagged_language(self):
        english = ("<p>This is the paragraph that says what the machine does when you run "
                   "it for the whole of the night with all the cards.</p>\n")
        other = ("<p>Der Rest steht hier in ganz normalem Deutsch für die Leser der Seite, damit "
                 "sie alles verstehen, was auf dieser Seite gesagt wird.</p>\n") * 2
        rest = english.replace("This is the paragraph", "There is one more which") * 2
        write(self.src_abs, "---\ntitle: T\n---\n\n" + english + rest)
        self.site = self.make_site(languages=["de", "fr"])
        m = self.manifest()
        for lang in ("de", "fr"):
            sib = "---\ntitle: T\n---\n\n" + english + other
            write(os.path.join(self.root, tf.sibling_path(self.rel, lang)), sib)
            m.set(self.rel, lang, {"src_sha": tf.sha256_text(tf.read_text(self.src_abs)),
                                   "out_sha": tf.sha256_text(sib), "cfg": self.site.cfg_hash()})
        m.save()
        self.assertIn("--langs de fr", self.items()["looks_incomplete"]["next"])


if __name__ == "__main__":
    unittest.main()
