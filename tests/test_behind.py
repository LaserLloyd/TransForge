"""How long a copy has been behind, and who gets the next turn.

What a visitor needs: the pages that have been wrong longest are fixed first,
the site's own labels are not left English for ever, and a person hears about
a copy that stays behind -- however often the English is touched meanwhile.
"""
import json
import os
import time
import unittest

import test_english_leads as el
from test_english_leads import page, tf, write

DAY = 86400


class _Behind(el._Site):
    def state(self):
        with open(os.path.join(tf.STATE_DIR, "t-behind.json"), encoding="utf-8") as f:
            return json.load(f)

    def age_file(self, path, days):
        t = time.time() - days * DAY
        os.utime(path, (t, t))

    def set_since(self, key, days):
        d = self.state()
        d["pairs"][key] = time.time() - days * DAY
        with open(os.path.join(tf.STATE_DIR, "t-behind.json"), "w") as f:
            json.dump(d, f)

    def report(self):
        return self.cmd(tf.cmd_report, append=None)[1]


class TestAge(_Behind):
    def setUp(self):
        super().setUp()
        write(self.src_abs, page("intro", "alpha", "beta"))
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)

    def test_a_later_english_edit_does_not_reset_the_clock(self):
        write(self.src_abs, page("intro 2", "alpha", "beta"))
        self.report()
        self.set_since(f"{self.rel}|ja", 9)
        write(self.src_abs, page("intro 3", "alpha", "beta"))     # mtime = now
        out = self.report()
        self.assertIn("1 pair(s) behind an English change made 7+ days ago (oldest 9 days)", out)

    def test_first_run_seeds_from_the_english_mtime(self):
        os.remove(os.path.join(tf.STATE_DIR, "t-behind.json"))
        write(self.src_abs, page("intro 2", "alpha", "beta"))
        self.age_file(self.src_abs, 12)
        self.assertIn("(oldest 12 days)", self.report())

    def test_a_damaged_state_file_is_tolerated(self):
        write(os.path.join(tf.STATE_DIR, "t-behind.json"), "{not json")
        write(self.src_abs, page("intro 2", "alpha", "beta"))
        self.report()
        self.assertEqual(list(self.state()["pairs"]), [f"{self.rel}|ja"])

    def test_the_entry_goes_when_the_copy_matches_again(self):
        write(self.src_abs, page("intro 2", "alpha", "beta"))
        self.report()
        self.assertEqual(self.cmd(tf.cmd_run)[0], 0)
        self.assertEqual(self.state()["pairs"], {})

    def test_a_dry_run_writes_nothing(self):
        os.remove(os.path.join(tf.STATE_DIR, "t-behind.json"))
        write(self.src_abs, page("intro 2", "alpha", "beta"))
        self.cmd(tf.cmd_run, dry_run=True)
        self.assertFalse(os.path.exists(os.path.join(tf.STATE_DIR, "t-behind.json")))


class TestOrder(_Behind):
    def setUp(self):
        super().setUp()
        for name in ("aaa", "zzz"):
            write(os.path.join(self.root, f"content/projects/{name}.md"), page("i", "a", "b"))
        self.report()
        self.set_since("content/projects/zzz.md|ja", 5)

    def order(self):
        jobs, _ = tf.build_jobs(self.site, self.manifest(), ["ja"], None, False)
        return [os.path.basename(j[0]) for j in jobs]

    def test_oldest_behind_first_not_alphabetical(self):
        self.assertEqual(self.order(), ["zzz.md", "aaa.md"])

    def test_a_fresh_failure_goes_last_but_gets_a_turn_again(self):
        tf.record_failure(self.site, "content/projects/zzz.md", "ja", "nope")
        self.assertEqual(self.order(), ["aaa.md", "zzz.md"])
        f = tf.load_failures(self.site)
        f["content/projects/zzz.md|ja"]["last"] = "2000-01-01T00:00:00+00:00"
        tf._save_failures(self.site, f)
        self.assertEqual(self.order(), ["zzz.md", "aaa.md"])


class TestCatalogTurn(_Behind):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.root, "data/labels.yaml"), "a:\n  title: Score table\n")
        self.site = self.make_site(catalogs=[{"source": "data/labels.yaml",
                                              "out": "data/i18n/labels.{lang}.yaml",
                                              "select": ["/*/title"]}])
        write(self.src_abs, page("intro", "alpha", "beta"))

    def test_catalogs_left_by_a_cut_run_go_first_next_time(self):
        rc, out = self.cmd(tf.cmd_run, stop_after=-1)   # already over: a clock can stand still for 15 ms
        self.assertEqual(rc, 6, out)
        self.assertTrue(self.state()["catalogs_deferred"])
        self.assertIn("put off", self.state()["last_run"]["note"])
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent()[0], "Score table", self.sent())
        self.assertFalse(self.state()["catalogs_deferred"])

    def test_a_kept_english_string_has_an_age_in_the_report(self):
        class Refuser(el.FakeRig):
            def chat(self, messages, max_tokens, temperature):
                return {"choices": [{"message": {"content": "点"}, "finish_reason": "stop"}]}
        write(os.path.join(self.root, "data/labels.yaml"), "a:\n  title: Score of {total}\n")
        tf.run_catalogs(self.site, Refuser(self.site), ["ja"])
        self.report()
        d = self.state()
        self.assertEqual(len(d["catalogs"]), 1)
        d["catalogs"] = {k: time.time() - 4 * DAY for k in d["catalogs"]}
        with open(os.path.join(tf.STATE_DIR, "t-behind.json"), "w") as f:
            json.dump(d, f)
        self.assertIn("1 catalog text(s) kept English after failing the checks (oldest 4 days)",
                      self.report())


if __name__ == "__main__":
    unittest.main()
