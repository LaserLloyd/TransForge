"""Keys: a person can see which credential is missing or refused, by name, and
where to set it; a value is never printed; a refused key stops the run."""
import json
import os
import unittest
from unittest import mock

import test_english_leads as el
from _fakesf import FakeStudioForge
from test_english_leads import page, tf, write

SECRET = "sk-test-value-never-printed"
NAMES = ("TRANSFORGE_LLM_API_KEY", "STUDIOFORGE_API_KEY", "TF_TEST_KEY")


class _Keys(el._Site):
    def setUp(self):
        super().setUp()
        tf.Rig = self._rig
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for n in NAMES:
            os.environ.pop(n, None)
        self.sf = FakeStudioForge().__enter__()
        self.addCleanup(lambda: self.sf.__exit__(None, None, None))
        self.site = self.make_site(endpoint=self.sf.url)
        cfg = mock.patch.object(tf, "CONFIG_PATH", os.path.join(self.root, "config.toml"))
        cfg.start()
        self.addCleanup(cfg.stop)

    def keys(self, test=False, as_json=False):
        rc, out = self.cmd(tf.cmd_keys, test=test, json=as_json)
        self.assertNotIn(SECRET, out)
        return rc, out


class TestKeys(_Keys):
    def test_missing_names_the_variable_and_where(self):
        rc, out = self.keys()
        self.assertEqual(rc, 1)
        self.assertIn("TRANSFORGE_LLM_API_KEY: MISSING", out)
        self.assertIn("also accepted: STUDIOFORGE_API_KEY", out)
        self.assertIn("env_files", out)

    def test_present_from_the_environment(self):
        os.environ["STUDIOFORGE_API_KEY"] = SECRET
        rc, out = self.keys()
        self.assertEqual(rc, 0, out)
        self.assertIn("STUDIOFORGE_API_KEY: PRESENT", out)
        self.assertIn("read from: env STUDIOFORGE_API_KEY", out)
        self.assertEqual(self.sf.requests, [], "no --test, no request")

    def test_present_from_an_env_file(self):
        path = os.path.join(self.root, "k.env")
        write(path, f"# comment\nexport STUDIOFORGE_API_KEY='{SECRET}'\n")
        self.site = self.make_site(endpoint=self.sf.url, env_files=[path])
        rc, out = self.keys()
        self.assertEqual(rc, 0, out)
        self.assertIn(f"read from: STUDIOFORGE_API_KEY in {path}", out)
        self.assertEqual(tf.Rig(self.site).api_key(), SECRET)

    def test_the_test_flag_tells_accepted_from_refused(self):
        os.environ["STUDIOFORGE_API_KEY"] = SECRET
        self.sf.route("GET", "/api/leases", 200, {"leases": []}, auth=f"Bearer {SECRET}")
        rc, out = self.keys(test=True, as_json=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out)["keys"][0]["status"], "accepted")
        self.assertIsNotNone(json.loads(out)["keys"][0]["last_worked"])
        self.sf.route("GET", "/api/leases", 401, {"error": {"message": SECRET}})
        self.sf._srv.auth.clear()
        rc, out = self.keys(test=True)
        self.assertEqual(rc, 1)
        self.assertIn("STUDIOFORGE_API_KEY: REFUSED (HTTP 401)", out)


class TestRefusedDuringARun(_Keys):
    def test_it_stops_names_the_key_and_blames_no_page(self):
        os.environ["TF_TEST_KEY"] = SECRET
        self.site = self.make_site(endpoint="http://cloud.invalid", backend="openai",
                                   api_key_env="TF_TEST_KEY", concurrency=1)
        self.site.endpoint = self.sf.url
        self.sf.route("GET", "/v1/models", 200, {"data": [{"id": self.site.model}]})
        self.sf.route("POST", "/v1/chat/completions", 401, {"error": {"message": SECRET}})
        write(self.src_abs, page("intro", "alpha", "beta"))
        write(os.path.join(self.root, "content/projects/two.md"), page("i", "a", "b"))
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 2, out)
        self.assertNotIn(SECRET, out)
        self.assertIn("the key from env TF_TEST_KEY was refused: set TF_TEST_KEY", out)
        self.assertEqual(out.count("STOP ["), 1, out)
        self.assertNotIn("FAIL", out)
        self.assertEqual(tf.load_failures(self.site), {})


if __name__ == "__main__":
    unittest.main()
