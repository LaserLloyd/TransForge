"""`devices = [N]`: pin every model load to named GPU cards.

* the load request is bounded to those cards (`allowed_devices`, min_slots 1);
* a lease on OTHER cards never defers the run, one on a pinned card does (6);
* the run's own lease is taken under a non-benchmark holder and always released;
* with `devices` unset nothing changes (any benchmark lease defers).

Run from the repo root:  python -m unittest discover -s tests
"""
import contextlib
import io
import os
import unittest
from unittest import mock

import test_run_lease_gate as g           # shares its transforge module and _RunCase
from _fakesf import FakeStudioForge

tf = g.tf

BENCH_5090 = {"holder": "crucibleforge", "kind": "benchmark", "devices": [0, 1]}
LANE2_3090 = {"holder": "bench-lane-2", "kind": "benchmark", "devices": [2]}
SPEECH = {"holder": "speechforge", "kind": "other", "devices": [3]}
READY = {"model_id": "vendor/m", "state": "ready",
         "plan": {"parallel": 2, "ctx_per_slot": 16384, "devices": [2]}}


def make_site(**kw):
    cfg = {"model": "vendor/m", "concurrency": "auto", "ctx_per_slot": 16384}
    cfg.update(kw)
    return tf.SiteConfig("t", {}, cfg)


def paths(sf, method=None):
    return [(r["method"], r["path"]) for r in sf.requests
            if method is None or r["method"] == method]


def bodies(sf, method, path):
    return [r["body"] for r in sf.requests if r["method"] == method and r["path"] == path]


def _no_process_hooks(case):
    """Keep atexit/SIGTERM registrations out of the test process."""
    for target, name in ((tf.atexit, "register"), (tf, "_install_sigterm_exit")):
        p = mock.patch.object(target, name, lambda *a, **k: None)
        p.start()
        case.addCleanup(p.stop)


class _Case(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if k not in g.KEY_ENVS}
        env["TRANSFORGE_LLM_API_KEY"] = "test-key"
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        _no_process_hooks(self)

    def rig_server(self, sf, leases, load=(200, {})):
        sf.route("GET", "/api/leases", 200, {"leases": leases})
        sf.route("GET", "/v1/models", 200, {"data": [{"id": "vendor/m"}]})
        sf.route("GET", "/api/status", 200, {"loaded": []})
        sf.route("POST", "/api/leases", 200, {"lease_id": "L1", "devices": [2]})
        sf.route("POST", "/api/leases/L1/touch", 200, {})
        sf.route("DELETE", "/api/leases/L1", 200, {})
        sf.route("POST", "/api/models/", load[0], load[1], exact=False)

    def warm(self, site, ready_after_load=True):
        """warmup() with the model absent until the load, ready (on GPU 2) after."""
        rig = tf.Rig(site)
        state = {"loaded": False}
        orig_req = rig._req

        def req(method, path, *a, **kw):
            if path.endswith("/load"):
                state["loaded"] = True
            return orig_req(method, path, *a, **kw)

        rows = lambda mid: dict(READY) if state["loaded"] else None
        out = io.StringIO()
        with mock.patch.object(rig, "_req", req), \
                mock.patch.object(rig, "loaded_row", rows), \
                mock.patch.object(rig, "wait_ready", lambda *a, **k: dict(READY)), \
                contextlib.redirect_stdout(out):
            n = tf.warmup(site, rig)
        return rig, n, out.getvalue()


class TestPinnedLoad(_Case):
    def test_load_request_is_bounded_to_the_pinned_cards(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [])
            rig, n, out = self.warm(make_site(endpoint=sf.url, devices=[2]))
            load = bodies(sf, "POST", "/api/models/vendor%2Fm/load")
            lease = bodies(sf, "POST", "/api/leases")
            other = bodies(sf, "POST", "/api/models/vendor%2Fm/load-recommended")
        self.assertEqual(len(load), 1)
        self.assertEqual(other, [])                      # the planner route is not used
        self.assertEqual(load[0]["devices"], [2])        # exactly the pinned card
        self.assertNotIn("allowed_devices", load[0])
        self.assertEqual(load[0]["ctx_size"], 16384)
        self.assertEqual(load[0]["parallel"], tf.PINNED_AUTO_MAX_SLOTS)   # "auto"
        self.assertEqual(lease[0]["devices"], [2])
        self.assertFalse(lease[0]["force"])
        self.assertNotIn(tf._holder_family(lease[0]["holder"]), tf.BENCH_LEASE_HOLDERS)
        self.assertNotEqual(lease[0]["holder"].lower().split("-")[0], "benchmark")
        self.assertEqual(n, 2)
        self.assertIn("pinned to GPU [2]: 2 slot(s)", out)

    def test_integer_concurrency_caps_the_slots_requested(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [])
            self.warm(make_site(endpoint=sf.url, devices=[2], concurrency=1))
            load = bodies(sf, "POST", "/api/models/vendor%2Fm/load")
        self.assertEqual(load[0]["parallel"], 1)

    def test_unset_devices_keeps_the_old_request(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [])
            rig = tf.Rig(make_site(endpoint=sf.url))
            with mock.patch.object(rig, "loaded_row", return_value=None), \
                    mock.patch.object(rig, "wait_ready", lambda *a, **k: None), \
                    contextlib.redirect_stdout(io.StringIO()):
                tf.warmup(rig.site, rig)
            load = bodies(sf, "POST", "/api/models/vendor%2Fm/load-recommended")
            self.assertEqual(load, [{"ctx_size": 16384, "priority": 3}])
            self.assertNotIn(("POST", "/api/leases"), paths(sf))

    def test_resident_outside_the_pinned_card_is_replanned_onto_it(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [])
            site = make_site(endpoint=sf.url, devices=[2])
            rig = tf.Rig(site)
            wrong = {"model_id": "vendor/m", "state": "ready",
                     "plan": {"parallel": 4, "ctx_per_slot": 16384, "devices": [0, 1]}}
            seq = iter([wrong, READY, READY, READY])
            with mock.patch.object(rig, "loaded_row", lambda mid: next(seq)), \
                    mock.patch.object(rig, "wait_ready", lambda *a, **k: READY), \
                    contextlib.redirect_stdout(io.StringIO()):
                tf.warmup(site, rig)
            seen = paths(sf, "POST")
        self.assertIn(("POST", "/api/models/vendor%2Fm/unload"), seen)
        self.assertIn(("POST", "/api/models/vendor%2Fm/load"), seen)

    def test_resident_on_the_pinned_card_is_kept(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [])
            site = make_site(endpoint=sf.url, devices=[2])
            rig = tf.Rig(site)
            with mock.patch.object(rig, "loaded_row", lambda mid: READY), \
                    mock.patch.object(rig, "wait_ready", lambda *a, **k: READY), \
                    contextlib.redirect_stdout(io.StringIO()):
                tf.warmup(site, rig)
            seen = paths(sf, "POST")
        self.assertNotIn(("POST", "/api/models/vendor%2Fm/unload"), seen)
        self.assertNotIn(("POST", "/api/models/vendor%2Fm/load"), seen)

    def test_fewer_slots_when_the_card_is_small(self):
        rig = tf.Rig(make_site(devices=[2]))
        asked = []

        def req(method, path, body=None, **kw):
            asked.append(body["parallel"])
            if body["parallel"] > 2:
                raise tf.urllib.error.HTTPError(
                    "http://sf.invalid", 507, "no", {},
                    io.BytesIO(b'{"error": {"code": "insufficient_vram"}}'))
            return {}

        with mock.patch.object(rig, "_req", req):
            got = rig.load_on_devices("vendor/m", 16384, 3, [2], 8)
        self.assertEqual(got, 2)
        self.assertEqual(asked, [8, 7, 6, 5, 4, 3, 2])

    def test_nothing_fits_raises_and_never_widens(self):
        rig = tf.Rig(make_site(devices=[2]))
        seen = []

        def req(method, path, body=None, **kw):
            seen.append(body)
            raise tf.urllib.error.HTTPError("http://sf.invalid", 507, "no", {},
                                            io.BytesIO(b"{}"))

        with mock.patch.object(rig, "_req", req):
            with self.assertRaises(tf.urllib.error.HTTPError):
                rig.load_on_devices("vendor/m", 16384, 3, [2], 3)
        self.assertEqual([b["parallel"] for b in seen], [3, 2, 1])
        self.assertTrue(all(b["devices"] == [2] for b in seen))

    def test_serving_outside_the_pinned_card_after_load_is_refused(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [])
            site = make_site(endpoint=sf.url, devices=[2])
            rig = tf.Rig(site)
            wrong = {"model_id": "vendor/m", "state": "ready",
                     "plan": {"parallel": 2, "devices": [0, 1]}}
            seq = iter([None, wrong, wrong])
            with mock.patch.object(rig, "loaded_row", lambda mid: next(seq)), \
                    mock.patch.object(rig, "wait_ready", lambda *a, **k: wrong), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(RuntimeError):
                    tf.warmup(site, rig)


class TestLeaseGate(_Case):
    def test_benchmark_lease_on_other_cards_does_not_defer(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [BENCH_5090, SPEECH])
            rig, n, _ = self.warm(make_site(endpoint=sf.url, devices=[2]))
        self.assertEqual(n, 2)

    def test_same_lease_still_defers_an_unpinned_run(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [BENCH_5090])
            rig = tf.Rig(make_site(endpoint=sf.url))
            with self.assertRaises(SystemExit) as cm, \
                    contextlib.redirect_stderr(io.StringIO()):
                tf.warmup(rig.site, rig)
        self.assertEqual(cm.exception.code, 6)

    def test_lease_on_a_pinned_card_defers_with_exit_6_and_names_the_holder(self):
        for lease in (LANE2_3090, {"holder": "other", "kind": "other", "devices": [2, 3]}):
            with self.subTest(holder=lease["holder"]), FakeStudioForge() as sf:
                self.rig_server(sf, [BENCH_5090, lease])
                rig = tf.Rig(make_site(endpoint=sf.url, devices=[2]))
                err = io.StringIO()
                with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(err):
                    tf.warmup(rig.site, rig)
                seen = paths(sf, "POST")
            self.assertEqual(cm.exception.code, 6)
            self.assertIn(f"rig leased by '{lease['holder']}'", err.getvalue())
            self.assertEqual(seen, [])         # no lease taken, nothing loaded or unloaded

    def test_lease_without_a_device_list_defers_a_pinned_run(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [{"holder": "crucibleforge", "kind": "benchmark"}])
            rig = tf.Rig(make_site(endpoint=sf.url, devices=[2]))
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                tf.warmup(rig.site, rig)

    def test_own_lease_is_not_a_blocker(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [{"holder": tf.TF_LEASE_HOLDER, "lease_id": "L1",
                                  "devices": [2]}])
            rig = tf.Rig(make_site(endpoint=sf.url, devices=[2]))
            rig._lease_id = "L1"
            self.assertIsNone(rig.blocking_lease())
            rig._lease_id = None
            self.assertEqual(rig.blocking_lease()["holder"], tf.TF_LEASE_HOLDER)

    def test_lease_conflict_on_take_defers_with_exit_6(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [])
            sf.route("POST", "/api/leases", 409,
                     {"error": {"code": "lease_conflict",
                                "studioforge": {"lease": {"holder": "bench-lane-2"}}}})
            rig = tf.Rig(make_site(endpoint=sf.url, devices=[2]))
            err = io.StringIO()
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(err):
                tf.warmup(rig.site, rig)
        self.assertEqual(cm.exception.code, 6)
        self.assertIn("bench-lane-2", err.getvalue())

    def test_key_without_lease_rights_runs_pinned_without_a_lease(self):
        with FakeStudioForge() as sf:
            self.rig_server(sf, [])
            sf.route("POST", "/api/leases", 403, {"error": {"code": "forbidden"}})
            with contextlib.redirect_stderr(io.StringIO()) as err:
                rig, n, _ = self.warm(make_site(endpoint=sf.url, devices=[2]))
            load = bodies(sf, "POST", "/api/models/vendor%2Fm/load")
        self.assertEqual(load[0]["devices"], [2])
        self.assertIn("without one", err.getvalue())


class TestRunReleasesTheLease(g._RunCase):
    def setUp(self):
        super().setUp()
        os.environ["TRANSFORGE_LLM_API_KEY"] = "test-key"
        _no_process_hooks(self)

    def test_lease_is_released_after_a_failed_load(self):
        with FakeStudioForge() as sf:
            sf.route("GET", "/api/leases", 200, {"leases": []})
            sf.route("GET", "/v1/models", 200, {"data": [{"id": "vendor/m"}]})
            sf.route("GET", "/api/status", 200, {"loaded": []})
            sf.route("POST", "/api/leases", 200, {"lease_id": "L1", "devices": [2]})
            sf.route("DELETE", "/api/leases/L1", 200, {})
            sf.route("POST", "/api/models/", 507,
                     {"error": {"code": "insufficient_vram", "message": "no"}}, exact=False)
            rc, err = self.run_cmd(self.site(endpoint=sf.url, devices=[2]))
            seen = paths(sf)
        self.assertEqual(rc, 1)
        self.assertIn(("POST", "/api/leases"), seen)
        self.assertIn(("DELETE", "/api/leases/L1"), seen)
        self.assertEqual(self.translated, [])

    def test_lease_is_released_after_a_normal_run(self):
        with FakeStudioForge() as sf:
            sf.route("GET", "/api/leases", 200, {"leases": [BENCH_5090]})
            sf.route("GET", "/v1/models", 200, {"data": [{"id": "vendor/m"}]})
            sf.route("GET", "/api/status", 200, {"loaded": [READY]})
            sf.route("POST", "/api/leases", 200, {"lease_id": "L1", "devices": [2]})
            sf.route("DELETE", "/api/leases/L1", 200, {})
            rc, err = self.run_cmd(self.site(endpoint=sf.url, devices=[2]))
            seen = paths(sf)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.translated, ["ja", "ja"])
        self.assertEqual(seen.count(("DELETE", "/api/leases/L1")), 1)


class TestPlacementOptions(_Case):
    """`devices = [2, 3]`: GPU 2, or GPU 3 when 2 is taken or too small. The
    card the nightly was pinned to is shared with a benchmark lane that holds
    it for hours; with one option every such night was a lost night."""

    def warm(self, site, leases=(), lease_refused=(), no_fit=()):
        """warmup() against a scripted rig. `lease_refused` / `no_fit`: the
        options whose lease request is refused / that cannot hold the model.
        -> (rig, workers or the SystemExit code, calls, stderr)."""
        import json as _json
        import urllib.error

        def refusal(code, payload):
            return urllib.error.HTTPError("http://rig.invalid", code, "refused", {},
                                          io.BytesIO(_json.dumps(payload).encode()))

        rig = tf.Rig(site)
        calls, state = [], {"on": None, "n": 0}

        def req(method, path, body=None, **kw):
            calls.append((method, path, body))
            if (method, path) == ("GET", "/api/leases"):
                return {"leases": list(leases)}
            if (method, path) == ("GET", "/v1/models"):
                return {"data": [{"id": "vendor/m"}]}
            if (method, path) == ("POST", "/api/leases"):
                if body["devices"] in list(lease_refused):
                    raise refusal(409, {"error": {"code": "lease_conflict", "studioforge": {
                        "lease": {"holder": "bench-lane-2", "devices": body["devices"]}}}})
                state["n"] += 1
                return {"lease_id": "L%d" % state["n"]}
            if method == "POST" and path.endswith("/load"):
                if body["devices"] in list(no_fit):
                    raise refusal(507, {"error": {"code": "insufficient_vram"}})
                state["on"] = body["devices"]
            return {}

        def row(mid):
            if not state["on"]:
                return None
            return {"model_id": "vendor/m", "state": "ready",
                    "plan": {"parallel": 2, "ctx_per_slot": 16384, "devices": state["on"]}}

        err = io.StringIO()
        with mock.patch.object(rig, "_req", req), \
                mock.patch.object(rig, "loaded_row", row), \
                mock.patch.object(rig, "wait_ready", lambda *a, **k: row("vendor/m")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                n = tf.warmup(site, rig)
            except SystemExit as e:
                n = e.code
            except RuntimeError as e:
                n = "error: " + str(e)
        return rig, n, calls, err.getvalue()

    def posted(self, calls, path_end):
        return [b["devices"] for m, p, b in calls if m == "POST" and p.endswith(path_end)]

    def test_first_option_is_used_when_it_is_free(self):
        rig, n, calls, _ = self.warm(make_site(devices=[2, 3]), leases=[BENCH_5090])
        self.assertEqual(n, 2)
        self.assertEqual(self.posted(calls, "/api/leases"), [[2]])
        self.assertEqual(self.posted(calls, "/load"), [[2]])
        self.assertEqual(rig.pinned, [2])

    def test_second_option_when_the_first_card_is_leased(self):
        rig, n, calls, _ = self.warm(make_site(devices=[2, 3]),
                                     leases=[BENCH_5090, LANE2_3090], lease_refused=[[2]])
        self.assertEqual(n, 2)
        self.assertEqual(self.posted(calls, "/load"), [[3]])       # never GPU 2
        self.assertEqual(rig.pinned, [3])

    def test_every_option_leased_defers_and_forces_nothing(self):
        rig, n, calls, err = self.warm(make_site(devices=[2, 3]),
                                       leases=[LANE2_3090, SPEECH])
        self.assertEqual(n, 6)
        self.assertIn("bench-lane-2", err)
        self.assertEqual(self.posted(calls, "/api/leases"), [])
        self.assertEqual(self.posted(calls, "/load"), [])

    def test_lease_refusals_on_every_option_defer(self):
        rig, n, calls, err = self.warm(make_site(devices=[2, 3]),
                                       lease_refused=[[2], [3]])
        self.assertEqual(n, 6)
        self.assertEqual(self.posted(calls, "/load"), [])
        self.assertTrue(all(b.get("force") is False for m, p, b in calls
                            if (m, p) == ("POST", "/api/leases")))

    def test_an_option_that_cannot_hold_the_model_is_passed_over(self):
        rig, n, calls, err = self.warm(make_site(devices=[2, 3], concurrency=2),
                                       no_fit=[[2]])
        self.assertEqual(n, 2)
        self.assertEqual(self.posted(calls, "/load"), [[2], [2], [3]])   # 2 slots, 1 slot, next card
        self.assertEqual(rig.pinned, [3])
        self.assertIn("does not fit on GPU [2]", err)
        released = [p for m, p, b in calls if m == "DELETE"]
        self.assertEqual(released, ["/api/leases/L1"])              # GPU 2 handed back

    def test_nothing_fits_anywhere_is_an_error_not_a_wider_placement(self):
        rig, n, calls, _ = self.warm(make_site(devices=[2, 3], concurrency=1),
                                     no_fit=[[2], [3]])
        self.assertTrue(str(n).startswith("error: load failed"), n)
        self.assertEqual(self.posted(calls, "/load"), [[2], [3]])

    def test_cards_listed_together_are_one_option(self):
        rig, n, calls, _ = self.warm(make_site(devices=[[3, 2]]))
        self.assertEqual(self.posted(calls, "/api/leases"), [[2, 3]])
        self.assertEqual(self.posted(calls, "/load"), [[2, 3]])

    def test_once_settled_only_the_chosen_card_matters(self):
        rig = tf.Rig(make_site(devices=[2, 3]))
        rig._active, rig._lease_id = [3], "L1"
        mine = {"lease_id": "L1", "holder": "transforge-run", "devices": [3]}
        with mock.patch.object(rig, "touch_lease", lambda: None):
            with mock.patch.object(rig, "leases", lambda: [mine, LANE2_3090]):
                self.assertIsNone(rig.blocking_lease())
            with mock.patch.object(rig, "leases", lambda: [mine, SPEECH]):
                self.assertEqual(rig.blocking_lease()["holder"], "speechforge")

    def test_config_values(self):
        site = tf.SiteConfig("t", {"devices": [3, 2, 2]}, {"model": "m"})
        self.assertEqual(site.device_options, [[3], [2]])            # order kept
        self.assertEqual(make_site(devices=[[0, 1], 2]).device_options, [[0, 1], [2]])
        self.assertEqual(make_site(devices=[2]).device_options, [[2]])
        for bad in ([[]], [[2, "3"]], [2, [True]], [[2], -1]):
            with self.subTest(bad=bad), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                make_site(devices=bad)


class TestConfig(unittest.TestCase):
    def test_default_is_unset(self):
        self.assertIsNone(make_site().devices)

    def test_site_value_overrides_defaults_and_empty_list_unsets(self):
        self.assertEqual(tf.SiteConfig("t", {"devices": [3, 2, 2]}, {"model": "m"}).devices, [2, 3])
        self.assertIsNone(tf.SiteConfig("t", {"devices": [2]}, {"devices": []}).devices)

    def test_bad_values_are_refused(self):
        for bad in ("2", [True], [-1], ["2"], 2):
            with self.subTest(bad=bad), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                make_site(devices=bad)

    def test_not_allowed_with_the_openai_backend(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            make_site(backend="openai", devices=[2])


if __name__ == "__main__":
    unittest.main()
