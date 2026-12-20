"""The site glossary, and HTML comments.

Contract pinned here:
  * a glossary file (TOML, `glossary = "..."` in the site config, path relative to
    the site root) lists `keep` terms (never translated) and `[translate."term"]`
    tables (one fixed form per language);
  * every occurrence in prose is masked before the model sees the text and put
    back after (body, frontmatter fields, catalog strings); a model that rewrites
    or drops one cannot change what ships;
  * a term the output lost fails verification for that string (the English is
    kept, as with every other failed verification);
  * a glossary change re-translates only what contains the term: pages (the
    section / field), catalog strings;
  * an HTML comment is never sent to the model and comes back byte-identical.
"""
import argparse
import contextlib
import importlib.util
import io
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
    "transforge_gl", os.path.join(REPO, "transforge.py"))
tf = importlib.util.module_from_spec(_spec)
sys.modules["transforge_gl"] = tf
_spec.loader.exec_module(tf)

GLOSSARY = """\
keep = ["AcmeBench", "Acme+", "VRAM", "Q8_0", "llama.cpp"]

[translate."cut-off answer"]
de = "abgebrochene Antwort"
ja = "途中で切れた回答"
"""

FILL = "<p>" + "これは長さを満たすための段落です。" * 12 + "</p>"
COMMENT = "<!-- editor note: AcmeBench cut-off answer\n\n<h2>not a heading</h2>\nVRAM -->"


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def fake_ja(text):
    """A deterministic 'translation': tag the prose, keep the markup."""
    return re.sub(r">([^<>]+)<", lambda m: ">" + ("訳:" + m.group(1)
                  if m.group(1).strip() else m.group(1)) + "<", text)


class FakeRig:
    """Stands in for Rig. `mangle`: what the 'model' does to the glossary words it
    sees (renames them, whatever the placeholder around them says)."""

    def __init__(self, site, mangle=None, drop=()):
        self.site = site
        self.sent = []
        self.mangle = mangle or {}
        self.drop = drop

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
            src = messages[1]["content"]
        else:
            src = user.split("\n\n", 1)[1] if "\n\n" in user else user
        self.sent.append(src)
        out = fake_ja(src) if "<" in src else "訳:" + src
        for a, b in self.mangle.items():
            out = out.replace(a, b)
        for d in self.drop:
            out = re.sub(d, "", out)
        return {"choices": [{"message": {"content": out}, "finish_reason": "stop"}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/var/tmp" if os.path.isdir("/var/tmp") else None)
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self._state = tf.STATE_DIR
        tf.STATE_DIR = os.path.join(self.root, "_state")
        self.addCleanup(lambda: setattr(tf, "STATE_DIR", self._state))
        write(os.path.join(self.root, "glossary.toml"), GLOSSARY)

    def site(self, **kw):
        base = dict(root=self.root, content_dirs=["content/projects"], languages=["ja"],
                    translate_fields=["title"], prompt_template="hunyuan-mt",
                    temperature=0.3, retry_on_verify_fail=0, glossary="glossary.toml")
        base.update(kw)
        return tf.SiteConfig("t", {}, base)


class TestGlossaryFile(Base):
    def test_loads_keep_and_fixed_forms_per_language(self):
        g = self.site().glossary
        self.assertEqual(g.terms("de")["cut-off answer"], "abgebrochene Antwort")
        self.assertEqual(g.terms("de")["AcmeBench"], "AcmeBench")
        self.assertNotIn("cut-off answer", g.terms("fr"))     # no fixed form for fr

    def test_no_glossary_key_means_no_glossary(self):
        self.assertIsNone(self.site(glossary="").glossary)

    def test_bad_files_leave_the_site_without_a_glossary(self):
        for text in ('keep = "x"', 'keep = []\n[translate."a"]\nde = 3',
                     'keep = ["a"]\n[translate."a"]\nde = "b"', "keep = ["):
            write(os.path.join(self.root, "glossary.toml"), text)
            self.assertIsNone(self.site().glossary, text)

    def test_whole_words_only_and_not_in_code_tags_or_addresses(self):
        g = self.site().glossary
        text = ('<p>AcmeBench, the AcmeBenchmark, <code>VRAM</code> and VRAM; '
                'Acme+ rows. <a href="/AcmeBench/" title="VRAM">Q8_0</a> '
                'https://x.example/llama.cpp</p>')
        self.assertEqual(g.count(text, "ja"),
                         {"AcmeBench": 1, "VRAM": 1, "Acme+": 1, "Q8_0": 1})


class TestComments(unittest.TestCase):
    def test_comment_is_masked_and_restored_byte_for_byte(self):
        text = f"<p>Hello</p>\n{COMMENT}\n<p>Bye</p>"
        masked, spans = tf.mask_code_spans(text)
        self.assertNotIn("editor note", masked)
        self.assertNotIn("<!--", masked)
        self.assertEqual(tf.restore_code_spans(masked, tf.final_spans(spans)), text)

    def test_code_in_a_comment_is_not_masked_twice(self):
        text = "<!-- <code>x</code> `y` --><p>a <code>z</code></p>"
        masked, spans = tf.mask_code_spans(text)
        self.assertEqual(len(spans), 2)
        self.assertEqual(tf.restore_code_spans(masked, spans), text)

    def test_a_heading_or_blank_line_inside_a_comment_is_no_cut(self):
        body = f"<p>intro</p>\n\n{COMMENT}\n\n<h2>A</h2>\n<p>a</p>"
        secs = tf.h2_sections(body)
        self.assertEqual(len(secs), 2)
        self.assertIn(COMMENT, secs[0])
        self.assertEqual(len(tf.text_blocks(f"<p>x</p>\n\n{COMMENT}\n\n<p>y</p>")), 3)

    def test_the_model_never_sees_a_comment_and_the_page_keeps_it(self):
        site = tf.SiteConfig("t", {}, {"prompt_template": "hunyuan-mt",
                                       "temperature": 0.3, "retry_on_verify_fail": 0})
        rig = FakeRig(site)
        src = f"---\ntitle: \"T\"\n---\n\n<p>Hello there world</p>\n{COMMENT}\n<p>Bye now</p>\n{FILL}\n"
        out = tf.Translator(site, rig).translate_document(src, "ja")
        self.assertIn(COMMENT, out)
        self.assertFalse([s for s in rig.sent if "editor note" in s or "<!--" in s], rig.sent)
        self.assertIn("訳:Hello there world", out)

    def test_a_comment_in_a_catalog_string_is_not_sent(self):
        site = tf.SiteConfig("t", {}, {"prompt_template": "hunyuan-mt"})
        rig = FakeRig(site)
        text = "Total score <!-- internal: keep short --> of the model"
        out = tf.translate_string(site, rig, text, "ja")
        self.assertIn("<!-- internal: keep short -->", out)
        self.assertFalse([s for s in rig.sent if "internal" in s], rig.sent)


class TestProtect(Base):
    def translate(self, src, mangle=None, drop=(), lang="ja", **kw):
        site = self.site(**kw)
        rig = FakeRig(site, mangle, drop)
        return tf.Translator(site, rig).translate_document(src, lang), rig

    def page(self, body, title='"A title"'):
        return f"---\ntitle: {title}\n---\n\n{body}\n{FILL}\n"

    def test_a_term_the_model_renames_is_put_back(self):
        src = self.page("<p>AcmeBench shows VRAM and Q8_0 rows.</p>")
        out, rig = self.translate(src, mangle={"AcmeBench": "マコ", "VRAM": "ビデオ"})
        self.assertIn("AcmeBench", out)
        self.assertIn("VRAM", out)
        self.assertNotIn("マコ", out)
        # the same model WITHOUT a glossary does rename it
        out2, _ = self.translate(src, mangle={"AcmeBench": "マコ"}, glossary="")
        self.assertIn("マコ", out2)

    def test_a_fixed_translation_is_pasted_in(self):
        src = self.page("<p>Each cut-off answer is counted.</p>")
        out, _ = self.translate(src, mangle={"cut-off answer": "切れた"})
        self.assertIn("途中で切れた回答", out)
        self.assertNotIn("cut-off answer", out)

    def test_a_term_without_a_form_for_the_language_is_left_to_the_model(self):
        src = self.page("<p>Each cut-off answer is counted and a long enough text.</p>")
        out, rig = self.translate(src, lang="fr", languages=["fr"],
                                  lang_names={"fr": "French"})
        self.assertNotIn("abgebrochene", out)

    def test_a_dropped_term_fails_verification(self):
        src = self.page("<p>AcmeBench shows a result that is long enough here.</p>")
        with self.assertRaises(RuntimeError) as cm:
            self.translate(src, drop=(r"<tfspan[^>]*>.*?</tfspan>",))
        self.assertIn("glossary term AcmeBench", str(cm.exception))

    def test_frontmatter_terms_are_protected_field_by_field(self):
        src = self.page("<p>Body text of the page.</p>", title='"AcmeBench and cut-off answer"')
        out, rig = self.translate(src, mangle={"AcmeBench": "マコ", "cut-off answer": "x"})
        self.assertIn("AcmeBench and 途中で切れた回答", out.replace("訳:", ""))
        self.assertNotIn("マコ", out)

    def test_frontmatter_terms_are_protected_on_the_json_path(self):
        class JsonRig(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                if messages[0]["role"] == "system" and "frontmatter" in messages[0]["content"]:
                    self.sent.append(messages[1]["content"])
                    body = messages[1]["content"].split(":", 1)[1].strip().strip('"')
                    import json as _j
                    out = _j.dumps({"title": "訳:" + body.replace("AcmeBench", "マコ")},
                                   ensure_ascii=False)
                    return {"choices": [{"message": {"content": out},
                                         "finish_reason": "stop"}]}
                return super().chat(messages, max_tokens, temperature)

        site = self.site(prompt_template="instruct")
        rig = JsonRig(site)
        src = self.page("<p>Body text of the page.</p>", title='"AcmeBench rocks"')
        out = tf.Translator(site, rig).translate_document(src, "ja")
        self.assertIn("AcmeBench rocks", out)
        self.assertNotIn("マコ", out)

    def test_a_string_keeps_its_terms_and_a_lost_one_keeps_the_english(self):
        site = self.site()
        text = "AcmeBench scores on VRAM"
        out = tf.translate_string(site, FakeRig(site, {"AcmeBench": "マコ"}), text, "ja")
        self.assertIn("AcmeBench", out)
        self.assertNotIn("マコ", out)
        with self.assertRaises(tf.StringVerifyFailed) as cm:
            tf.translate_string(site, FakeRig(site, drop=(r"\{G\d+:[^}]*\}",)), text, "ja")
        self.assertIn("glossary term lost", str(cm.exception))


class TestChange(Base):
    """A glossary change re-translates only what contains the term."""

    def run_cmd(self, site, rigs, **kw):
        tf.Rig = lambda s: rigs.append(FakeRig(s)) or rigs[-1]
        base = dict(site="t", langs=["ja"], files=None, force=False, dry_run=False,
                    workers=1, no_warmup=True, limit=None, verbose=False, all=False,
                    follow_english=False)
        base.update(kw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = tf.cmd_run(argparse.Namespace(**base), {"t": site})
        return rc, buf.getvalue()

    def setUp(self):
        super().setUp()
        self._rig = tf.Rig
        self.addCleanup(lambda: setattr(tf, "Rig", self._rig))
        write(os.path.join(self.root, "glossary.toml"), 'keep = ["AcmeBench"]\n')
        self.a = "content/projects/a.md"
        self.b = "content/projects/b.md"
        filler = FILL
        self.page_a = (f"---\ntitle: \"A\"\n---\n\n{filler}\n\n<h2>One</h2>\n<p>Plain words.</p>\n\n"
                       "<h2>Two</h2>\n<p>The cut-off answer rule.</p>\n")
        self.page_b = f"---\ntitle: \"B\"\n---\n\n{filler}\n\n<h2>One</h2>\n<p>Nothing here.</p>\n"
        write(os.path.join(self.root, self.a), self.page_a)
        write(os.path.join(self.root, self.b), self.page_b)
        self.rigs = []
        rc, out = self.run_cmd(self.site(), self.rigs)
        self.assertEqual(rc, 0, out)

    def sent(self):
        return [s for r in self.rigs for s in r.sent]

    def test_a_new_term_re_translates_the_section_that_has_it_and_nothing_else(self):
        write(os.path.join(self.root, "glossary.toml"), GLOSSARY)
        site = self.site()
        n0 = len(self.sent())
        rc, out = self.run_cmd(site, self.rigs, dry_run=True)
        self.assertIn("a.md", out)
        self.assertNotIn("b.md", out)
        rc, out = self.run_cmd(site, self.rigs)
        self.assertEqual(rc, 0, out)
        new = self.sent()[n0:]
        self.assertEqual(len(new), 1, new)
        self.assertIn("cut-off answer", new[0])
        text = tf.read_text(os.path.join(self.root, tf.sibling_path(self.a, "ja")))
        self.assertIn("途中で切れた回答", text)
        self.assertIn("訳:Plain words.", text)
        # settled: nothing left to do
        n1 = len(self.sent())
        rc, out = self.run_cmd(site, self.rigs)
        self.assertEqual(self.sent()[n1:], [])
        self.assertIn("nothing to do", out)

    def test_a_changed_form_and_a_removed_term_are_found_again(self):
        write(os.path.join(self.root, "glossary.toml"), GLOSSARY)
        self.run_cmd(self.site(), self.rigs)
        write(os.path.join(self.root, "glossary.toml"),
              GLOSSARY.replace("途中で切れた回答", "打ち切られた回答"))
        n0 = len(self.sent())
        self.run_cmd(self.site(), self.rigs)
        self.assertEqual(len(self.sent()[n0:]), 1)
        text = tf.read_text(os.path.join(self.root, tf.sibling_path(self.a, "ja")))
        self.assertIn("打ち切られた回答", text)

    def test_the_glossary_is_not_part_of_the_config_hash(self):
        h = self.site().cfg_hash()
        write(os.path.join(self.root, "glossary.toml"), GLOSSARY)
        self.assertEqual(self.site().cfg_hash(), h)


class TestCatalogChange(Base):
    def test_only_strings_with_the_term_are_sent_again(self):
        write(os.path.join(self.root, "glossary.toml"), 'keep = []\n')
        write(os.path.join(self.root, "c/s.yaml"),
              yaml.safe_dump({"a": {"t": "Plain words here"},
                              "b": {"t": "The cut-off answer count"}}))
        site = self.site(catalogs=[{"source": "c/s.yaml", "out": "c/s.{lang}.yaml",
                                    "select": ["/*/t"]}], content_dirs=[])
        rig = FakeRig(site)
        res = tf.run_catalogs(site, rig, ["ja"])
        self.assertEqual(res["ok"], 2, res)
        write(os.path.join(self.root, "glossary.toml"), GLOSSARY)
        site = self.site(catalogs=[{"source": "c/s.yaml", "out": "c/s.{lang}.yaml",
                                    "select": ["/*/t"]}], content_dirs=[])
        rig = FakeRig(site, {"cut-off answer": "切れた"})
        self.assertEqual(tf.catalog_pending(site, ["ja"]), 1)
        res = tf.run_catalogs(site, rig, ["ja"])
        self.assertEqual(res["ok"], 1, res)
        self.assertEqual(len(rig.sent), 1)
        with open(os.path.join(self.root, "c/s.ja.yaml"), encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        self.assertIn("途中で切れた回答", doc["strings"]["/b/t"]["text"])
        self.assertEqual(tf.catalog_pending(site, ["ja"]), 0)


class TestOnlyWhatLacksTheTerm(Base):
    """Turning a glossary on must not mark a copy that already carries the term."""

    def setUp(self):
        super().setUp()
        self._rig = tf.Rig
        self.addCleanup(lambda: setattr(tf, "Rig", self._rig))
        write(os.path.join(self.root, "glossary.toml"), "keep = []\n")
        self.rel = "content/projects/a.md"
        self.src = (f"---\ntitle: \"A\"\n---\n\n{FILL}\n\n<h2>One</h2>\n<p>AcmeBench is here.</p>\n\n"
                    "<h2>Two</h2>\n<p>AcmeBench again.</p>\n")
        write(os.path.join(self.root, self.rel), self.src)

    def run_cmd(self, site, mangle=None, **kw):
        self.rigs = getattr(self, "rigs", [])
        tf.Rig = lambda s: self.rigs.append(FakeRig(s, mangle)) or self.rigs[-1]
        base = dict(site="t", langs=["ja"], files=None, force=False, dry_run=False,
                    workers=1, no_warmup=True, limit=None, verbose=False, all=False,
                    follow_english=False)
        base.update(kw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = tf.cmd_run(argparse.Namespace(**base), {"t": site})
        return rc, buf.getvalue()

    def sent(self):
        return [s for r in self.rigs for s in r.sent]

    def test_a_copy_that_already_has_the_term_stays_current(self):
        self.run_cmd(self.site())
        write(os.path.join(self.root, "glossary.toml"), 'keep = ["AcmeBench"]\n')
        site = self.site()
        n0 = len(self.sent())
        rc, out = self.run_cmd(site)
        self.assertIn("nothing to do", out)
        self.assertEqual(self.sent()[n0:], [])
        self.assertEqual(tf.classify(site, tf.Manifest("t"), self.rel, "ja")[0], "CURRENT")

    def test_only_the_section_that_lacks_it_is_redone(self):
        self.run_cmd(self.site())
        sib = os.path.join(self.root, tf.sibling_path(self.rel, "ja"))
        write(sib, tf.read_text(sib).replace("AcmeBench is here", "ベンチ is here"))
        # (a hand edit of the copy: protected, followed under follow_english)
        write(os.path.join(self.root, "glossary.toml"), 'keep = ["AcmeBench"]\n')
        site = self.site(follow_english=True)
        n0 = len(self.sent())
        rc, out = self.run_cmd(site, follow_english=True)
        new = self.sent()[n0:]
        self.assertEqual(len(new), 1, (new, out))
        self.assertIn("is here", new[0])
        self.assertNotIn("again", new[0])
        self.assertIn("訳:AcmeBench again.", tf.read_text(sib))

    def test_a_hand_edited_copy_that_has_the_term_is_not_stale(self):
        self.run_cmd(self.site())
        sib = os.path.join(self.root, tf.sibling_path(self.rel, "ja"))
        write(sib, tf.read_text(sib).replace("訳:AcmeBench again.", "手で直した AcmeBench"))
        write(os.path.join(self.root, "glossary.toml"), 'keep = ["AcmeBench"]\n')
        self.assertEqual(tf.classify(self.site(), tf.Manifest("t"), self.rel, "ja")[0],
                         "EDITED")

    def test_a_locked_catalog_string_and_one_with_the_term_are_left_alone(self):
        write(os.path.join(self.root, "c/s.yaml"),
              yaml.safe_dump({"a": {"t": "AcmeBench rows"}, "b": {"t": "AcmeBench cols"}}))
        spec = {"catalogs": [{"source": "c/s.yaml", "out": "c/s.{lang}.yaml",
                              "select": ["/*/t"]}], "content_dirs": []}
        site = self.site(**spec)
        tf.run_catalogs(site, FakeRig(site), ["ja"])
        out = os.path.join(self.root, "c/s.ja.yaml")
        doc = yaml.safe_load(tf.read_text(out))
        doc["strings"]["/b/t"] = {"src": "old", "text": "手直し", "lock": True}
        write(out, yaml.safe_dump(doc, allow_unicode=True))
        write(os.path.join(self.root, "glossary.toml"), 'keep = ["AcmeBench"]\n')
        site = self.site(**spec)
        st = tf.catalog_state(site, site and tf.catalog_specs(site)[0], "ja")
        self.assertEqual(st["pending"], [])         # /a/t carries the term; /b/t is locked
        self.assertEqual(st["locked_stale"], ["/b/t"])


class TestCommentRangesFollowCode(unittest.TestCase):
    PAGE = ("<p>Write `<!--` to open a comment.</p>\n\n<h2>A</h2>\n<p>a</p>\n\n"
            "<h2>B</h2>\n<p>b</p>")

    def test_an_opener_in_code_is_no_comment(self):
        self.assertEqual(len(tf.h2_sections(self.PAGE)), 3)

    def test_an_opener_in_a_fence_or_pre_is_no_comment(self):
        for code in ("```\n<!--\n```", "<pre><code>&lt;!--\n<!--</code></pre>"):
            page = f"<p>x</p>\n\n{code}\n\n<h2>A</h2>\n<p>a</p>\n\n<h2>B</h2>\n<p>b</p>"
            self.assertEqual(len(tf.h2_sections(page)), 3, code)

    def test_split_chunks_cuts_there_too(self):
        site = tf.SiteConfig("t", {}, {"max_chunk_chars": 40})
        tr = tf.Translator(site, None)
        self.assertEqual(len(tr.split_chunks(self.PAGE)), 3)

    def test_a_real_comment_still_holds_its_heading(self):
        page = "<p>x</p>\n<!--\n<h2>no</h2>\n-->\n<h2>A</h2>\n<p>a</p>"
        self.assertEqual(len(tf.h2_sections(page)), 2)


class TestFailuresThatWouldRepeat(Base):
    def test_one_form_for_two_terms_is_refused(self):
        write(os.path.join(self.root, "glossary.toml"),
              'keep = ["VRAM"]\n[translate."video memory"]\nja = "VRAM"\n')
        self.assertIsNone(self.site().glossary)

    def test_a_term_in_a_field_that_is_not_translated_is_not_checked(self):
        site = self.site()
        src = ('---\ntitle: "T"\ntags: ["cut-off answer"]\n---\n\n<p>Plain text.</p>\n' + FILL)
        out = src.replace("Plain text.", "訳:Plain text.")
        self.assertEqual(tf.verify_structure(src, out, "ja", site)[:0], [])
        self.assertFalse([p for p in tf.verify_structure(src, out, "ja", site)
                          if "glossary term" in p])

    def test_an_ending_after_a_fixed_form_is_not_a_loss(self):
        site = self.site()
        self.assertEqual(tf.glossary_lost(site, "two cut-off answers", "zwei abgebrochene Antworten", "de"), [])
        self.assertEqual(tf.glossary_lost(site, "the cut-off answer", "die Antwort", "de"),
                         [("cut-off answer", 1, 0)])

    def test_a_page_that_failed_the_glossary_waits_for_a_change(self):
        rel = "content/projects/a.md"
        write(os.path.join(self.root, rel),
              f"---\ntitle: \"A\"\n---\n\n<p>AcmeBench is here.</p>\n{FILL}\n")
        rigs = []
        orig = tf.Rig
        tf.Rig = lambda s: rigs.append(FakeRig(s, drop=(r"<tfspan[^>]*>.*?</tfspan>",))) or rigs[-1]
        self.addCleanup(lambda: setattr(tf, "Rig", orig))

        def run(site, **kw):
            base = dict(site="t", langs=["ja"], files=None, force=False, dry_run=False,
                        workers=1, no_warmup=True, limit=None, verbose=False, all=False,
                        follow_english=False)
            base.update(kw)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc = tf.cmd_run(argparse.Namespace(**base), {"t": site})
            return rc, buf.getvalue()

        site = self.site()
        rc, out = run(site)
        self.assertEqual(rc, 1, out)
        n = sum(len(r.sent) for r in rigs)
        self.assertGreater(n, 0)
        rc, out = run(site)
        self.assertEqual(sum(len(r.sent) for r in rigs), n, out)    # not tried again
        self.assertIn("waits for a change", out)
        write(os.path.join(self.root, "glossary.toml"), GLOSSARY.replace('"VRAM", ', ""))
        run(self.site())
        self.assertGreater(sum(len(r.sent) for r in rigs), n)       # glossary changed: tried again


class TestBadGlossaryFileNeverStopsARun(Base):
    BAD = {"missing": None, "malformed": "keep = [", "wrong type": 'keep = "x"',
           "bad form": 'keep = []\n[translate."a"]\nde = 3',
           "duplicate form": 'keep = ["V"]\n[translate."w"]\nja = "V"',
           "unreadable": "dir"}

    def make(self, kind):
        path = os.path.join(self.root, "glossary.toml")
        if os.path.isdir(path):
            os.rmdir(path)
        elif os.path.exists(path):
            os.remove(path)
        if kind == "unreadable":
            os.mkdir(path)
        elif self.BAD[kind] is not None:
            write(path, self.BAD[kind])
        return self.site()

    def test_the_site_loads_without_a_glossary_and_says_why(self):
        for kind in self.BAD:
            site = self.make(kind)
            self.assertIsNone(site.glossary, kind)
            self.assertIn("glossary.toml", site.glossary_error, kind)

    def test_a_good_file_has_no_error(self):
        self.assertEqual(self.site().glossary_error, "")

    def test_status_and_run_report_it_and_run_goes_on(self):
        site = self.make("malformed")
        rel = "content/projects/a.md"
        write(os.path.join(self.root, rel), f"---\ntitle: \"A\"\n---\n\n<p>AcmeBench.</p>\n{FILL}\n")
        orig = tf.Rig
        tf.Rig = lambda s: FakeRig(s)
        self.addCleanup(lambda: setattr(tf, "Rig", orig))
        base = dict(site="t", langs=["ja"], files=None, force=False, dry_run=False,
                    workers=1, no_warmup=True, limit=None, verbose=False, all=False,
                    follow_english=False)
        for fn in (tf.cmd_run, tf.cmd_status):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc = fn(argparse.Namespace(**base), {"t": site})
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertEqual(buf.getvalue().count("glossary ignored"), 1, buf.getvalue())
        self.assertTrue(os.path.isfile(os.path.join(
            self.root, tf.sibling_path(rel, "ja"))))


class TestLooseProtection(Base):
    def test_a_duplicated_token_fails_the_string(self):
        site = self.site()

        class Twice(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                r = super().chat(messages, max_tokens, temperature)
                m = r["choices"][0]["message"]
                m["content"] = re.sub(r"(\{G0:[^}]*\})", r"\1 \1", m["content"])
                return r

        with self.assertRaises(tf.StringVerifyFailed) as cm:
            tf.translate_string(site, Twice(site), "AcmeBench scores", "ja")
        self.assertIn("glossary", str(cm.exception))

    def test_a_duplicated_placeholder_fails_the_body_chunk(self):
        site = self.site()

        class Twice(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                r = super().chat(messages, max_tokens, temperature)
                m = r["choices"][0]["message"]
                m["content"] = re.sub(r"(<tfspan[^>]*>.*?</tfspan>)", r"\1 \1", m["content"])
                return r

        with self.assertRaises(RuntimeError):
            tf.Translator(site, Twice(site)).translate_chunk("<p>AcmeBench scores here</p>", "ja")

    def test_a_term_glued_to_other_characters_is_not_the_term(self):
        site = self.site()
        self.assertEqual(tf.glossary_lost(site, "the Acme+ tab", "Acme+x タブ", "ja"),
                         [("Acme+", 1, 0)])
        self.assertEqual(tf.glossary_lost(site, "the Acme+ tab", "Acme+ タブ", "ja"), [])
        self.assertEqual(tf.glossary_lost(site, "the Acme+ tab", "Acme+、タブ", "ja"), [])

    def test_a_string_with_a_glued_term_keeps_the_english(self):
        site = self.site()

        class Glue(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                r = super().chat(messages, max_tokens, temperature)
                m = r["choices"][0]["message"]
                m["content"] = re.sub(r"(\{G0:[^}]*\})", r"\1x", m["content"])
                return r

        with self.assertRaises(tf.StringVerifyFailed):
            tf.translate_string(site, Glue(site), "the Acme+ tab", "ja")


if __name__ == "__main__":
    unittest.main()
