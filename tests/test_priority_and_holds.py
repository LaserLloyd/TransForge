"""`--priority` reaches every request to the GPU server, and a hold for more
urgent work is waited out and then deferred (exit 6), never reported as a server
that is down (exit 4) or as a failed page.

Every test runs the real command line against a scripted StudioForge.

Run from the repo root:  python -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import sys
import time
from unittest import mock

import test_english_leads as el
from _fakesf import FakeStudioForge
from test_english_leads import fake_ja, tf, write
from test_hardening import PAGE

HOLD = (503, {"error": {"code": "priority_hold", "studioforge": {"retry_after_s": 20}}},
        {"Retry-After": "20"})
LOAD, CHAT, LEASE = "/api/models/vendor%2Fm/load", "/v1/chat/completions", "/api/leases"


class _Rig(FakeStudioForge):
    """A small StudioForge: one card, leases, a load, a model that answers.
    `hold[path]`: how many answers to that path are `refusal` first."""

    def __init__(self):
        super().__init__()
        self.hold, self.refusal, self.loaded = {}, HOLD, False
        self.script = None        # script(path, body) -> True: held
        self._srv.lookup = self.lookup

    def lookup(self, method, path):
        body = self.requests[-1]["body"]
        if method == "POST" and self.script:
            held = self.script(path, body)
            if held:
                return self.refusal
        if method == "POST" and self.hold.get(path, 0) > 0:
            self.hold[path] -= 1
            return self.refusal
        if (method, path) == ("GET", LEASE):
            return 200, {"leases": []}, {}
        if (method, path) == ("GET", "/v1/models"):
            return 200, {"data": [{"id": "vendor/m"}]}, {}
        if (method, path) == ("GET", "/api/status"):
            return 200, {"loaded": [{
                "model_id": "vendor/m", "state": "ready",
                "plan": {"parallel": 1, "ctx_per_slot": 16384, "devices": self.loaded}}]
                if self.loaded else []}, {}
        if (method, path) == ("POST", LEASE):
            return 200, {"lease_id": "L1"}, {}
        if (method, path) == ("POST", LOAD):
            self.loaded = body["devices"]
        if (method, path) == ("POST", CHAT):
            m = body["messages"]
            src = m[1]["content"] if m[0]["role"] == "system" else m[-1]["content"]
            return 200, {"model": "vendor/m", "choices": [{
                "message": {"content": fake_ja(src)}, "finish_reason": "stop"}]}, {}
        return 200, {}, {}

    def sent(self, path):
        return [r["body"] for r in self.requests
                if r["method"] == "POST" and r["path"] == path]


class _Cli(el._Site):
    def setUp(self):
        super().setUp()
        tf.Rig = self._rig                       # the real client
        self.sf = _Rig().__enter__()
        self.addCleanup(lambda: self.sf.__exit__(None, None, None))
        env = {**os.environ, "TRANSFORGE_LLM_API_KEY": "k",
               "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        self.now = 0.0                           # a clock that only sleep() moves
        real = time.monotonic

        def sleep(s):
            self.now += s
        for p in (mock.patch.dict(os.environ, env, clear=True),
                  mock.patch.object(tf, "CONFIG_PATH", os.path.join(self.root, "c.toml")),
                  mock.patch.object(tf.time, "sleep", sleep),
                  mock.patch.object(tf.time, "monotonic", lambda: real() + self.now),
                  mock.patch.object(tf, "_install_sigterm_exit", lambda: None),
                  mock.patch.object(tf.atexit, "register", lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)
        write(self.src_abs, PAGE)
        self.config()

    def config(self, extra=""):
        write(os.path.join(self.root, "c.toml"),
              f'[defaults]\nendpoint = "{self.sf.url}"\nmodel = "vendor/m"\n'
              f'devices = [1]\nconcurrency = 1\n[sites.t]\nroot = {json.dumps(self.root)}\n'
              f'content_dirs = ["content/projects"]\nlanguages = ["ja"]\n{extra}')

    def cli(self, *argv):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["transforge", *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                self.assertRaises(SystemExit) as cm:
            tf.main()
        return cm.exception.code, out.getvalue()

    def tiers(self):
        return {p: {b.get("priority") for b in self.sf.sent(p)} for p in (LEASE, LOAD, CHAT)}


class TestPriorityFlag(_Cli):
    def test_run_sends_it_with_lease_load_and_chat(self):
        rc, out = self.cli("run", "--priority", "2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.tiers(), {LEASE: {2}, LOAD: {2}, CHAT: {2}})

    def test_it_beats_a_tier_hidden_in_the_extra_parameters(self):
        self.config("[sites.t.extra_params]\npriority = 3\n")
        self.assertEqual(self.cli("run", "--priority", "1")[0], 0)
        self.assertEqual(self.tiers()[CHAT], {1})

    def test_without_the_flag_the_config_counts(self):
        self.assertEqual(self.cli("run")[0], 0)
        self.assertEqual(self.tiers(), {LEASE: {3}, LOAD: {3}, CHAT: {3}})

    def test_single_and_repair_take_it_too(self):
        rc, out = self.cli("single", self.src_abs, "--lang", "ja", "--priority", "1",
                           "--out", os.path.join(self.root, "x.md"))
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.tiers(), {LEASE: {1}, LOAD: {1}, CHAT: {1}})
        with mock.patch.object(tf, "_cmd_run", side_effect=lambda a, *r: a.priority):
            self.assertEqual(self.cli("repair", "--priority", "2")[0], 2)

    def test_it_never_makes_a_page_look_out_of_date(self):
        self.assertEqual(self.cli("run", "--priority", "1")[0], 0)
        self.assertEqual(self.cli("status", "--all")[0], 0)

    def test_only_the_three_tiers(self):
        self.assertEqual(self.cli("run", "--priority", "4")[0], 2)
        self.assertEqual(self.sf.requests, [])


class TestHolds(_Cli):
    def test_a_long_hold_on_any_request_is_waited_out(self):
        for path in (LEASE, LOAD, CHAT):
            with self.subTest(path):
                self.sf.hold = {path: 12}         # 4 minutes: beyond every retry count
                self.sf.loaded = False
                if os.path.exists(self.sib_abs):
                    os.remove(self.sib_abs)
                rc, out = self.cli("run", "--stop-after", "1200")
                self.assertEqual(rc, 0, out)
                self.assertEqual(out.count("waiting:"), 1, "said once, not every 20 s")

    def assert_deferred(self, rc, out):
        self.assertEqual(rc, 6, out)
        self.assertNotIn("unreachable", out)
        self.assertNotIn("time budget reached", out)
        self.assertIn("rig leased by 'more urgent work'", out)     # what a scheduler reads
        self.assertFalse(os.path.exists(self.sib_abs))
        self.assertEqual(tf.load_failures(self.site), {}, "not the page's fault")
        self.assertTrue(any(r["method"] == "DELETE" for r in self.sf.requests)
                        or not self.sf.sent(LOAD), "the card is given back")

    def test_a_hold_that_outlasts_the_run_defers_it(self):
        for path in (LEASE, LOAD, CHAT):
            with self.subTest(path):
                self.sf.hold, self.sf.loaded = {path: 10 ** 6}, False
                t0 = self.now
                rc, out = self.cli("run", "--stop-after", "900")
                self.assert_deferred(rc, out)
                self.assertGreaterEqual(self.now - t0, 890)
                self.assertLess(self.now - t0, 1000)

    def test_the_other_pages_are_deferred_with_it(self):
        write(self.src_abs.replace("foo", "bar"), PAGE)
        self.sf.hold = {CHAT: 10 ** 6}
        rc, out = self.cli("run", "--stop-after", "900")
        self.assert_deferred(rc, out)
        self.assertIn("2 deferred", out)

    def test_without_stop_after_the_wait_has_an_end(self):
        self.sf.hold = {LOAD: 10 ** 6}
        self.assert_deferred(*self.cli("run"))
        self.assertLess(self.now, tf.HOLD_WAIT_S + 60)

    def test_a_place_given_away_is_not_waited_for(self):
        self.sf.refusal = (503, {"error": {"code": "preempted"}}, {})
        self.sf.hold = {CHAT: 10 ** 6}
        self.assert_deferred(*self.cli("run", "--stop-after", "900"))
        self.assertEqual(len(self.sf.sent(CHAT)), 1)
        self.assertLess(self.now, 5)

    def test_single_and_text_defer_too(self):
        self.sf.hold = {CHAT: 10 ** 6}
        rc, out = self.cli("single", self.src_abs, "--lang", "ja")
        self.assertEqual(rc, 6, out)
        self.assertEqual(self.cli("text", "Hello", "--to", "ja")[0], 6)

    def test_the_lease_is_kept_alive_while_waiting(self):
        self.sf.hold = {CHAT: 40}
        self.assertEqual(self.cli("run", "--stop-after", "1200")[0], 0)
        self.assertGreaterEqual(len(self.sf.sent("/api/leases/L1/touch")), 40)

    def test_holds_that_come_and_go_never_stretch_the_run(self):
        """One end for the whole run: not one more wait for every model call."""
        write(self.src_abs, "---\ntitle: T\n---\n" + "".join(
            f"<h2>Part {i}</h2>\n<p>" + f"word{i} " * 60 + "</p>\n" for i in range(12)))
        self.config("max_chunk_chars = 400\n")
        n = {"i": 0}

        def script(path, body):
            n["i"] += path == CHAT
            return path == CHAT and n["i"] % 3
        self.sf.script = script
        rc, out = self.cli("run", "--stop-after", "60")
        self.assert_deferred(rc, out)
        self.assertLess(self.now, 60 + 2 * tf.HOLD_GRACE_S)
        self.assertEqual(out.count("waiting:"), 1)

    def test_time_lost_to_a_held_load_is_not_called_a_slow_page(self):
        self.sf.hold = {LOAD: 16}                 # 320 s, then the budget ends
        self.assert_deferred(*self.cli("run", "--stop-after", "300"))

    def test_a_free_second_card_is_taken_at_once(self):
        self.config()
        path = os.path.join(self.root, "c.toml")
        write(path, tf.read_text(path).replace("devices = [1]", "devices = [1, 2]"))
        self.sf.script = lambda path, body: path == LEASE and body["devices"] == [1]
        rc, out = self.cli("run", "--stop-after", "900")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sf.loaded, [2])
        self.assertLess(self.now, 5)

    def test_a_held_unload_waits_too(self):
        self.sf.loaded = [3]                      # resident on another card
        self.sf.hold = {LOAD.replace("/load", "/unload"): 5}
        rc, out = self.cli("run", "--stop-after", "900")
        self.assertEqual(rc, 0, out)

    def test_catalog_texts_are_deferred_the_same_way(self):
        os.remove(self.src_abs)
        write(os.path.join(self.root, "ui.yaml"), "k:\n  title: One\n")
        self.config('catalogs = [{source = "ui.yaml", out = "ui.{lang}.yaml", '
                    'select = ["/*/title"]}]\n')
        for hold in ({CHAT: 10 ** 6}, {LOAD: 16}):      # (the load: granted after the end)
            with self.subTest(hold):
                self.sf.hold, self.sf.loaded = hold, False
                rc, out = self.cli("run", "--stop-after", "300")
                self.assertEqual(rc, 6, out)
                self.assertIn("rig leased by 'more urgent work'", out)

    def test_waits_that_overlap_count_once(self):
        rig = tf.Rig(tf.load_config()[1]["t"])
        t = 1000.0
        with mock.patch.object(tf.time, "monotonic", lambda: t), \
                contextlib.redirect_stderr(io.StringIO()):
            def nap(s):
                nonlocal t
                t += s
            with mock.patch.object(tf.time, "sleep", nap):
                rig.wait_out_hold("priority_hold", 20, t)
                t -= 20                          # a second thread, the same 20 s
                rig.wait_out_hold("priority_hold", 20, t)
        self.assertEqual(rig.held_s, 20)

    def test_the_cloud_fallback_is_not_started_with_no_time_left(self):
        self.config('[sites.t.away]\nenabled = true\nendpoint = "http://127.0.0.1:9"\n'
                    'model = "c"\napi_key_env = "K"\nafter_hours = 0\n')
        self.sf.hold = {LOAD: 10 ** 6}
        rc, out = self.cli("run", "--stop-after", "300")
        self.assert_deferred(rc, out)
        self.assertNotIn("AWAY", out)

    def test_a_server_that_is_really_down_still_exits_4(self):
        self.sf.refusal = (503, {}, {})
        self.sf.hold = {CHAT: 10 ** 6}
        self.assertEqual(self.cli("run", "--stop-after", "900")[0], 4)


if __name__ == "__main__":
    import unittest
    unittest.main()
