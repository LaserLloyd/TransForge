"""`pending`: a person can read what waits, why, how long, and what to do."""
import json
import os
import time
import unittest

import test_english_leads as el
from test_english_leads import page, tf, write


class _Pending(el._Site):
    def setUp(self):
        super().setUp()
        self.site = self.make_site(languages=["ja", "de"])
        write(self.src_abs, page("intro", "alpha", "beta"))

    def run_cmd(self, **kw):
        return self.cmd(tf.cmd_run, langs=["ja", "de"], **kw)

    def data(self):
        rc, out = self.cmd(tf.cmd_pending, json=True)
        self.assertEqual(rc, 0, out)
        return json.loads(out)

    def text(self):
        return self.cmd(tf.cmd_pending, json=False)[1]


class TestPlainWords(_Pending):
    def test_a_new_page_is_one_item_for_all_languages(self):
        d = self.data()
        self.assertFalse(d["up_to_date"])
        (item,) = d["items"]
        self.assertEqual((item["code"], item["langs"], item["all_languages"]),
                         ("new_page", ["de", "ja"], True))
        self.assertEqual((d["counts"]["pages"], d["counts"]["pairs"], d["needs_person"]),
                         (1, 2, 0))
        out = self.text()
        self.assertIn(f"{self.rel} (all 2 languages), waiting less than a day", out)
        self.assertIn("new page, not translated yet", out)
        self.assertIn("the next run retries it", out)

    def test_up_to_date_and_the_last_run(self):
        self.assertEqual(self.run_cmd()[0], 0)
        d = self.data()
        self.assertTrue(d["up_to_date"], d)
        self.assertEqual(d["behind_days_max"], 0)
        self.assertEqual(d["last_run"]["exit"], 0)
        self.assertIn("everything is up to date", self.text())
        self.assertIn("Last run less than an hour ago: finished (2 written", self.text())

    def test_how_long_and_hand_edited_copy_needs_a_person(self):
        self.assertEqual(self.run_cmd()[0], 0)
        sib = os.path.join(self.root, tf.sibling_path(self.rel, "de"))
        write(sib, tf.read_text(sib) + "\n<p>von Hand</p>\n")
        write(self.src_abs, page("intro 2", "alpha", "beta"))
        self.cmd(tf.cmd_report, append=None)
        path = os.path.join(tf.STATE_DIR, "t-behind.json")
        with open(path) as f:
            d = json.load(f)
        d["pairs"] = {k: time.time() - 3.2 * 86400 for k in d["pairs"]}
        write(path, json.dumps(d))
        data = self.data()
        self.assertAlmostEqual(data["behind_days_max"], 3.2, places=1)
        person = [i for i in data["items"] if i["needs_person"]]
        self.assertEqual([(i["code"], i["langs"]) for i in person], [("hand_edited", ["de"])])
        self.assertEqual(person[0]["command"],
                         f"transforge run --force --site t --files {self.rel} --langs de")
        self.assertIn("since", person[0])
        self.assertIn("waiting 3 days", self.text())

    def test_a_failing_page_says_how_often_and_why(self):
        tf.record_failure(self.site, self.rel, "ja", "body chunk still truncated")
        tf.record_failure(self.site, self.rel, "ja", "body chunk still truncated")
        item = [i for i in self.data()["items"] if i["langs"] == ["ja"]][0]
        self.assertEqual(item["code"], "check_failed")
        self.assertIn("failed the checks 2 time(s), last: body chunk still truncated",
                      item["reason"])

    def test_pending_writes_no_state(self):
        self.data()
        self.assertFalse(os.path.exists(os.path.join(tf.STATE_DIR, "t-behind.json")))

    def test_status_starts_with_the_same_words_and_keeps_its_table(self):
        rc, out = self.cmd(tf.cmd_status)
        first = out.splitlines()
        self.assertTrue(first[0].startswith("Translations: NOT up to date: 1 page(s)"), out)
        self.assertEqual(first[1], "Last run: none recorded.")
        self.assertIn("  lang        missing", out)
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
