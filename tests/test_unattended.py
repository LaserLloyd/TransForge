"""An hourly run nobody watches: one bad page never stops the others, a run
never says "finished" or "current" when it is not, and `restore` never makes an
old copy look new."""
import errno
import os
import time
from unittest import mock

import test_english_leads as el
from test_english_leads import FakeRig, page, tf, write
from test_hardening import PAGE, _H


class _Runs(_H):
    def rig(self, chat, **attrs):
        """A stub model whose `chat(real, text)` decides what happens."""
        class R(FakeRig):
            served = False

            def api_key_source(s):
                return ""

            def chat(s, m, *a):
                out = chat(lambda: FakeRig.chat(s, m, *a), str(m))
                s.served = True
                return out
        for k, v in attrs.items():
            setattr(R, k, v)
        tf.Rig = R

    def more(self, *names, text=PAGE):
        for n in names:
            write(os.path.join(self.root, f"content/projects/{n}.md"), text)

    def state(self, lang="ja"):
        return tf.classify(self.site, tf.load_manifest(self.site), self.rel, lang)[0]

    def catalog(self, *names, text="k:\n  title: One\n"):
        for n in names:
            write(os.path.join(self.root, n + ".yaml"), text)
        self.site = self.make_site(catalogs=[
            {"source": n + ".yaml", "out": "i18n/" + n + ".{lang}.yaml",
             "select": ["/*/title"]} for n in names])

    def last(self):
        return tf.load_behind(self.site)["last_run"]


def silent_for(word):
    def chat(real, text):
        if word in text:
            raise tf.ServerDown("RemoteDisconnected")
        return real()
    return chat


class TestOnePageTheServerCannotAnswer(_Runs):
    LANGS = ["ja", "zh", "ko", "ar"]

    def test_the_other_pages_are_written_in_the_same_run(self):
        self.site = self.make_site(languages=self.LANGS)
        write(self.src_abs, page("POISON", "aa", "bb"))
        self.more("p1", "p2")
        self.rig(silent_for("POISON"))
        rc, out = self.cmd(tf.cmd_run, langs=self.LANGS)
        self.assertEqual(rc, 1, out)
        self.assertTrue(all(os.path.exists(os.path.join(
            self.root, f"content/projects/{p}.ja.md")) for p in ("p1", "p2")), out)
        self.assertEqual(out.count("WAIT ["), 1)      # its other languages are not tried

    def test_three_bad_pages_go_last_next_time(self):
        for n in ("a1", "a2", "a3"):
            self.more(n, text=page("POISON", "aa", "bb"))
        self.rig(silent_for("POISON"))
        os.remove(self.src_abs)
        self.more("z")
        self.assertEqual(self.cmd(tf.cmd_run)[0], 4)
        self.assertEqual(tf.load_failures(self.site), {})
        rc, out = self.cmd(tf.cmd_run)
        self.assertTrue(os.path.exists(os.path.join(self.root, "content/projects/z.ja.md")), out)

    def test_board_texts_that_got_no_answer_go_last_next_time(self):
        os.remove(self.src_abs)
        self.catalog("d", text="".join(f"k{i}:\n  title: POISON {i}\n" for i in range(3))
                     + "z:\n  title: Good\n")
        self.rig(silent_for("POISON"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 4)
        self.cmd(tf.cmd_run)
        self.assertIn("訳:Good", tf.read_text(os.path.join(self.root, "i18n/d.ja.yaml")))

    def test_a_page_without_an_answer_is_a_failure_when_others_were_answered(self):
        self.more("zed", text=page("other", "aa", "bb"))
        self.rig(silent_for("intro"))
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertIn("1 failed", out)

    def test_an_answer_that_failed_the_checks_is_an_answer(self):
        self.more("zed", text=page("other", "aa", "bb"))

        def chat(real, text):
            if "intro" in text:
                raise tf.ServerDown("t")
            return {"choices": [{"message": {"content": "no"}, "finish_reason": "stop"}]}
        self.rig(chat)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertIn("2 failed", out)

    def test_pending_names_the_page_that_got_no_answer(self):
        self.rig(silent_for("intro"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 4)
        self.assertIn("gave no answer", self.items()["no_answer"]["reason"])
        self.rig(lambda real, text: real())
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        write(self.src_abs, page("newer", "alpha", "beta"))
        self.assertIn("english_changed", self.items())

    def test_two_board_texts_in_many_languages_are_enough_to_stop(self):
        os.remove(self.src_abs)
        write(os.path.join(self.root, "d.yaml"), "a:\n  title: One\nb:\n  title: Two\n")
        self.site = self.make_site(languages=self.LANGS, catalogs=[
            {"source": "d.yaml", "out": "i18n/d.{lang}.yaml", "select": ["/*/title"]}])
        self.rig(silent_for(""))
        rc, out = self.cmd(tf.cmd_run, langs=self.LANGS)
        self.assertEqual(rc, 4, out)
        self.assertEqual(out.count("WAIT ["), 2)

    def test_a_server_that_dies_during_the_board_texts(self):
        self.catalog("d", text="".join(f"k{i}:\n  title: Text {i}\n" for i in range(5)))
        self.rig(silent_for("Text"))
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 4, out)
        self.assertIn("1 ok", out)
        self.assertNotIn("rig leased", out)
        self.assertEqual(len(tf.recent_silent(self.site)), 3)

    def test_a_deleted_copy_is_not_a_glossary_matter(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        os.remove(self.sib_abs)
        self.assertIn("new_page", self.items())

    def test_a_refused_key_is_not_hidden_by_a_time_out(self):
        self.more("zed")
        n = []

        def chat(real, text):
            n.append(1)
            raise tf.ServerDown("t") if len(n) == 1 else tf.RigAuthError("HTTP 401")
        self.rig(chat)
        self.assertEqual(self.cmd(tf.cmd_run)[0], tf.USAGE_ERROR)


class TestCutOffPages(_Runs):
    def cut(self, sha):
        for _ in range(3):
            tf.note_attempt(self.site, self.rel, "ja", 1, sha)

    def test_the_run_does_not_say_all_is_current(self):
        self.cut(tf.sha256_text(PAGE))
        rc, out = self.cmd(tf.cmd_run, stop_after=300)
        self.assertEqual(rc, 6, out)
        self.assertNotIn("current", out)
        self.assertIn("1 pair(s) wait", self.last()["note"])

    def test_a_new_english_text_gets_its_turn_at_once(self):
        self.cut(tf.sha256_text(PAGE))
        write(self.src_abs, page("short now", "a", "b"))
        self.assertEqual(self.cmd(tf.cmd_run, stop_after=300)[0], 0)
        self.assertEqual(self.state(), "CURRENT")

    def test_an_attempt_taken_back_does_not_use_up_the_day(self):
        self.cut(tf.sha256_text(PAGE))
        d = tf.load_failures(self.site)
        k = tf.manifest_key(self.rel, "ja")
        d[k]["last"] = "2026-01-01T00:00:00Z"
        tf._save_failures(self.site, d)
        tf.note_attempt(self.site, self.rel, "ja", 1, tf.sha256_text(PAGE))
        tf.note_attempt(self.site, self.rel, "ja", -1)
        self.assertEqual(tf.load_failures(self.site)[k]["last"], "2026-01-01T00:00:00Z")

    def test_one_try_a_day(self):
        self.cut(tf.sha256_text(PAGE))
        d = tf.load_failures(self.site)
        d[tf.manifest_key(self.rel, "ja")]["last"] = "2026-01-01T00:00:00Z"
        tf._save_failures(self.site, d)
        self.assertEqual(self.cmd(tf.cmd_run, stop_after=300)[0], 0)


class TestRestoreTellsTheTruth(_Runs):
    def setUp(self):
        super().setUp()
        self.site = self.make_site(follow_english=True)
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.first = tf.read_text(self.sib_abs)
        write(self.src_abs, page("price is 99 now", "alpha", "beta"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)

    def restore(self, **kw):
        return self.cmd(tf.cmd_restore, **{**dict(files=[self.rel], list=False, stamp=None,
                                                  dry_run=False), **kw})

    def test_an_older_copy_is_behind_and_catches_up(self):
        rc, out = self.restore()
        self.assertEqual(rc, 0, out)
        self.assertEqual(tf.read_text(self.sib_abs), self.first)
        self.assertEqual(self.state(), "EDITED+STALE")
        self.assertIn("older English", out)
        self.assertFalse(tf.collect_pending([self.site])["up_to_date"])
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.assertIn("99", tf.read_text(self.sib_abs))

    def test_a_backup_without_a_record_never_passes_for_current(self):
        for root, _, names in os.walk(os.path.join(tf.STATE_DIR, "backups")):
            for n in names:
                if n.endswith(tf.ENTRY_SUFFIX):
                    os.remove(os.path.join(root, n))
        self.restore()
        self.assertEqual(self.state(), "EDITED+STALE")
        self.cmd(tf.cmd_run)
        self.assertEqual(tf.read_text(self.sib_abs), self.first)     # left for a person
        self.assertFalse(tf.collect_pending([self.site])["up_to_date"])

    def test_a_copy_of_the_current_english_is_current_and_protected(self):
        write(self.sib_abs, tf.read_text(self.sib_abs) + "<p>手で直した</p>\n")
        mine = tf.read_text(self.sib_abs)
        self.cmd(tf.cmd_run, force=True, files=[self.rel])
        self.assertNotEqual(tf.read_text(self.sib_abs), mine)
        rc, out = self.restore()
        self.assertEqual(tf.read_text(self.sib_abs), mine)
        self.assertNotIn("older English", out)
        self.assertEqual(self.state(), "EDITED")

    def test_a_kill_between_the_copy_and_the_record(self):
        for root, _, names in os.walk(os.path.join(tf.STATE_DIR, "backups")):
            for n in names:
                if n.endswith(tf.ENTRY_SUFFIX):        # made days ago, as in real life
                    p = os.path.join(root, n)
                    e = tf.read_state(p)
                    tf.write_state(p, {**e, "translated_at": "2026-01-01T00:00:00Z"})
        with mock.patch.object(tf.Manifest, "set", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.restore()
        self.assertEqual(tf.read_text(self.sib_abs), self.first)
        self.assertEqual(self.state(), "EDITED+STALE")

    def test_two_restores_in_one_second_keep_both_texts(self):
        write(self.sib_abs, tf.read_text(self.sib_abs) + "<p>手で直した</p>\n")
        edited = tf.read_text(self.sib_abs)
        self.restore()
        self.restore()
        rel = tf.sibling_path(self.rel, "ja")
        kept = [tf.read_text(os.path.join(tf.STATE_DIR, "backups", "t", s, rel))
                for s in tf.backup_index(self.site)[rel]]
        self.assertIn(edited, kept)

    def test_the_record_is_not_listed_as_a_file(self):
        self.assertFalse([r for r in tf.backup_index(self.site) if r.endswith(".json")])


class TestVerifyCopiesThatAreBehind(_Runs):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.good = tf.read_text(self.sib_abs)
        write(self.src_abs, page("newer", "alpha", "beta"))

    def test_harmful_content_still_fails(self):
        for bad in ('<script src="https://x.example/x.js"></script>',
                    '<form action="https://x.example/"></form>',
                    '<meta http-equiv="refresh" content="0;url=https://x.example">',
                    '<iframe src="https://x.example"></iframe>', "<p>nsfw</p>"):
            with self.subTest(bad):
                write(self.sib_abs, self.good + bad + "\n")
                self.assertEqual(self.cmd(tf.cmd_verify)[0], 1)

    def test_an_emptied_copy_fails(self):
        write(self.sib_abs, "")
        self.assertEqual(self.cmd(tf.cmd_verify)[0], 1)

    def test_a_page_that_grew_a_lot_does_not_make_its_copy_bad(self):
        write(self.src_abs, page("newer " * 2000, "alpha", "beta"))
        self.assertEqual(self.cmd(tf.cmd_verify)[0], 0)

    def test_merely_behind_passes(self):
        self.assertEqual(self.cmd(tf.cmd_verify)[0], 0)


class TestWhatIsUnderneath(_Runs):
    def test_a_read_only_disk_with_no_model_work_is_not_a_clean_run(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        write(self.src_abs, PAGE.replace("2026-11-01", "2026-12-01"))
        self.assertNotEqual(tf.read_text(self.src_abs), PAGE)
        self.cmd(tf.cmd_hold, reason=["x"], clear=False)
        real = tf.write_atomic

        def wa(path, *a, **k):
            if path.endswith(".ja.md"):
                raise OSError(errno.EROFS, "read-only", path)
            return real(path, *a, **k)
        with mock.patch.object(tf, "write_atomic", wa):
            rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertIn("read-only", self.last()["note"])
        self.assertIn("hold", tf.load_behind(self.site))

    def test_english_edited_between_the_plan_and_the_page(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        write(self.src_abs, page("changed", "alpha", "beta"))
        real = tf.note_attempt

        def edit_first(site, rel, lang, d, *a):
            if d > 0:
                write(self.src_abs, page("changed", "alpha", "beta", title="Brand new title"))
            return real(site, rel, lang, d, *a)
        with mock.patch.object(tf, "note_attempt", edit_first):
            self.assertEqual(self.cmd(tf.cmd_run)[0], 6)
        self.assertEqual(self.state(), "STALE")
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.assertIn("Brand new title", tf.read_text(self.sib_abs))

    def test_an_emptied_catalog_keeps_the_hand_locked_text(self):
        self.catalog("a", "b")
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        out = os.path.join(self.root, "i18n/a.ja.yaml")
        write(out, tf.read_text(out).replace("text:", "lock: true\n    text:"))
        before = tf.read_text(out)
        write(os.path.join(self.root, "a.yaml"), "")
        write(os.path.join(self.root, "b.yaml"), "k:\n  title: Two\n")
        rc, said = self.cmd(tf.cmd_run)
        self.assertEqual(tf.read_text(out), before)
        self.assertEqual(rc, 1, said)
        self.assertIn("left alone", said)

    def test_a_removed_locked_text_is_named(self):
        self.catalog("a", text="k:\n  title: One\nm:\n  title: Two\n")
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        out = os.path.join(self.root, "i18n/a.ja.yaml")
        write(out, tf.read_text(out).replace("text:", "lock: true\n    text:"))
        write(os.path.join(self.root, "a.yaml"), "k:\n  title: One\nn:\n  title: New\n")
        self.assertIn("/m/title: the English text is gone", self.cmd(tf.cmd_run)[1])

    def test_a_half_saved_page_is_neither_current_nor_a_crash(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        good = tf.read_text(self.sib_abs)
        for raw in (b"---\ntitle: T\n", PAGE.encode() + "é".encode()[:1]):
            with self.subTest(raw[-5:]):
                with open(self.src_abs, "wb") as f:
                    f.write(raw)
                rc, out = self.cmd(tf.cmd_run)
                self.assertEqual(rc, 6, out)
                self.assertNotIn("are current", out)
                self.assertEqual(tf.read_text(self.sib_abs), good)
                item = self.items()["english_unfinished"]
                self.assertTrue(item["needs_person"])

    def test_a_missing_folder_is_in_the_record_and_costs_nothing(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        os.rename(os.path.join(self.root, "content"), os.path.join(self.root, "moved"))
        with self.assertRaises(SystemExit):
            self.cmd(tf.cmd_run)
        self.assertIn("content folder missing", self.last()["note"])

    def test_an_unreadable_manifest_is_not_replaced_by_an_old_one(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        real = open

        def deny(path, *a, **k):
            if str(path).endswith("-manifest.json"):
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return real(path, *a, **k)
        with mock.patch("builtins.open", deny), self.assertRaises(SystemExit):
            tf.Manifest("t")

    def test_leftovers_of_a_killed_write_are_removed(self):
        old = self.sib_abs + ".123.456.tmp"
        new = self.sib_abs + ".123.457.tmp"
        write(old, "x")
        write(new, "x")
        os.utime(old, (time.time() - 7200,) * 2)
        self.cmd(tf.cmd_run)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))      # maybe still being written

    def test_a_hold_outlives_a_run_that_only_wrote_a_date(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        write(self.src_abs, PAGE.replace("2026-11-01", "2026-12-01"))
        self.more("zed")
        self.cmd(tf.cmd_hold, reason=["lent"], clear=False)
        self.rig(lambda real, text: real(),
                 bench_lease=lambda s: {"holder": "crucibleforge"},
                 blocking_lease=lambda s: {"holder": "crucibleforge"})
        self.assertEqual(self.cmd(tf.cmd_run)[0], 6)
        self.assertIn("hold", tf.load_behind(self.site))

    def test_a_deleted_page_is_in_the_summary(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        os.remove(self.src_abs)
        self.assertIn("1 deleted or renamed page(s) still have copies",
                      tf.summary_lines(tf.collect_pending([self.site]))[0])

    def test_bytes_that_are_not_utf8_are_never_published(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        good = tf.read_text(self.sib_abs)
        for where in ("title: ", "alpha"):            # frontmatter, then the middle
            with self.subTest(where):
                raw = PAGE.replace(where, where + "caf@", 1).encode().replace(b"@", b"\xe9")
                with open(self.src_abs, "wb") as f:
                    f.write(raw)
                rc, out = self.cmd(tf.cmd_run)
                self.assertEqual(rc, 6, out)
                self.assertEqual(tf.read_text(self.sib_abs), good)
                self.assertIn("english_unfinished", self.items())

    def test_a_persons_copy_in_another_encoding_is_left_for_them(self):
        self.site = self.make_site(follow_english=True)
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        with open(self.sib_abs, "ab") as f:
            f.write(b"<p>\x93quoted\x94</p>\n")
        with open(self.sib_abs, "rb") as f:
            mine = f.read()
        write(self.src_abs, page("changed", "alpha", "beta"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 6)
        tf.relink_site(self.site, tf.load_manifest(self.site), ["ja"], None, False)
        with open(self.sib_abs, "rb") as f:
            self.assertEqual(f.read(), mine)
        self.assertIn("copy_unreadable", self.items())
        # --force --files is a person's order; `restore` brings the bytes back
        self.assertEqual(self.cmd(tf.cmd_run, force=True, files=[self.rel])[0], 0)
        self.cmd(tf.cmd_restore, files=[self.rel], list=False, stamp=None, dry_run=False)
        with open(self.sib_abs, "rb") as f:
            self.assertEqual(f.read(), mine)

    def test_a_copy_that_is_not_behind_never_blocks_a_clean_finish(self):
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        with open(self.sib_abs, "ab") as f:
            f.write(b"<p>\x93quoted\x94</p>\n")
        self.assertEqual(self.state(), "EDITED")
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)

    def test_other_work_does_not_hide_a_held_page(self):
        self.more("zed")
        write(self.src_abs, "---\ntitle: T\n")
        self.cmd(tf.cmd_hold, reason=["x"], clear=False)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 6, out)
        self.assertIn("1 ok", out)
        self.assertIn("wait", self.last()["note"])

    def test_an_emptied_catalog_alone_is_not_all_current(self):
        self.catalog("a")
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        write(os.path.join(self.root, "a.yaml"), "")
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertNotIn("are current", out)


class TestTheCloudIsNeverUsedByAccident(_Runs):
    AWAY = {"enabled": True, "endpoint": "http://127.0.0.1:9", "model": "m",
            "api_key_env": "K", "after_hours": 48}

    def test_a_copy_that_waits_for_a_person_does_not_start_the_clock(self):
        self.site = self.make_site(away=self.AWAY)
        self.more("byhand")
        write(os.path.join(self.root, "content/projects/byhand.ja.md"), PAGE)
        rows = tf.scan_site(self.site, tf.load_manifest(self.site))
        tf.note_behind(self.site, rows)
        d = tf.load_behind(self.site)
        d["pairs"]["content/projects/byhand.md|ja"] = time.time() - 99 * 3600
        tf._save_behind(self.site, d)
        jobs, _ = tf.build_jobs(self.site, tf.load_manifest(self.site), ["ja"], None, False)
        self.assertEqual([j[0] for j in jobs], [self.rel])
        self.assertIsNone(tf.away_variant(self.site, jobs))
        d["pairs"][self.rel + "|ja"] = time.time() - 99 * 3600
        tf._save_behind(self.site, d)
        self.assertIsNotNone(tf.away_variant(self.site, jobs))

    def test_a_quoted_false_is_a_config_error(self):
        with self.assertRaises(SystemExit):
            self.make_site(away={**self.AWAY, "enabled": "false"})


if __name__ == "__main__":
    import unittest
    unittest.main()
