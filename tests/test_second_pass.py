"""Second review pass on "English leads".

The owner's test: after an English page is edited, do all the language copies
end up correct (same numbers, links, commands, structure) and current, with no
manual step, re-translating only what changed -- and does a person hear about
it when that fails?

What the first pass left in the way, each pinned here:

  * text kept from a sibling went through the link-target repair meant for
    model output: two links a translator had put in another order got each
    other's URL;
  * a hand-corrected block whose English had NOT changed was still
    re-translated when its markup differed from the English;
  * a sibling saved by a person while a run was translating it was
    overwritten, and two runs at once saved over each other's manifest;
  * `baseline` took a file date as proof that a hand-made sibling follows the
    current English (a wrong record makes a stale page read as current for
    good);
  * the hand text of a locked catalog string was dropped at the second
    English change, and a string that failed under `follow` was re-sent every
    night;
  * a lost number was retried once and then only warned about; scores such as
    5.9 were not compared at all; "93/93" -> "all 93" and 128k -> 12万8千 read
    as losses.
"""
import os
import unittest

from test_english_leads import FILLER, FakeRig, _Site, fake_ja, page, tf, write


def two_block_page(a, b, c, title="Title"):
    """One <h2> section with three paragraphs (blocks) after an intro."""
    return (f"---\ntitle: \"{title}\"\ndate: 2026-11-01\n---\n\n"
            f"<p>{FILLER}</p>\n\n<h2>Alpha</h2>\n\n<p>{a}</p>\n\n<p>{b}</p>\n\n<p>{c}</p>\n")


class _Run(_Site):
    def manifest(self):
        return tf.Manifest("t")

    def state(self, lang="ja"):
        return tf.classify(self.site, self.manifest(), self.rel, lang)[0]

    def rig_class(self, cls):
        tf.Rig = lambda s: self.rigs.append(cls(s)) or self.rigs[-1]

    def backups(self):
        out = []
        for dp, _dn, fns in os.walk(os.path.join(tf.STATE_DIR, "backups")):
            out += [tf.read_text(os.path.join(dp, fn)) for fn in fns]
        return out


# ------------------------------------------------------------ kept hand text
class TestKeptHandTextIsLeftAlone(_Run):
    def setUp(self):
        super().setUp()
        self.v1 = page("intro 1", 'see <a href="/a/">A</a> and <a href="/b/">B</a>',
                       "beta text")
        write(self.src_abs, self.v1)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)

    def hand_edit(self, old, new):
        sib = tf.read_text(self.sib_abs)
        self.assertIn(old, sib)
        write(self.sib_abs, sib.replace(old, new))

    def test_links_a_translator_reordered_keep_their_own_targets(self):
        hand = '<p>HAND <a href="/b/">B</a> then <a href="/a/">A</a></p>'
        self.hand_edit('<p>訳:see <a href="/a/">訳:A</a>訳: and <a href="/b/">訳:B</a></p>', hand)
        write(self.src_abs, self.v1.replace("beta text", "beta v2"))
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        text = tf.read_text(self.sib_abs)
        self.assertIn(hand, text)                 # byte for byte, URLs not swapped
        self.assertIn("訳:beta v2", text)

    def test_hand_block_with_other_markup_survives_when_its_english_did_not_change(self):
        hand = "<p>HAND alpha with <em>emphasis</em> and no links</p>"
        self.hand_edit('<p>訳:see <a href="/a/">訳:A</a>訳: and <a href="/b/">訳:B</a></p>', hand)
        write(self.src_abs, self.v1.replace("beta text", "beta v2"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent()[n0:], ["<h2>Beta</h2>\n<p>beta v2</p>"])
        self.assertIn(hand, tf.read_text(self.sib_abs))
        self.assertEqual(self.state(), "CURRENT")

    def test_hand_block_whose_english_changed_is_retranslated_and_backed_up(self):
        self.hand_edit("訳:beta text", "HAND beta")
        write(self.src_abs, self.v1.replace("beta text", "beta v2"))
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        text = tf.read_text(self.sib_abs)
        self.assertIn("訳:beta v2", text)
        self.assertNotIn("HAND beta", text)       # English leads
        self.assertTrue(any("HAND beta" in b for b in self.backups()))

    def test_a_hand_link_to_an_address_the_english_lacks_fails_the_page(self):
        # (changed after the first live run: a copy may not carry an address
        # its English does not have, whoever wrote it -- see
        # test_golive_leftovers.TestForeignAddresses)
        hand = ('<p>HAND see <a href="https://ja.example.org/a">A</a> and '
                '<a href="/b/">B</a></p>')
        self.hand_edit('<p>訳:see <a href="/a/">訳:A</a>訳: and <a href="/b/">訳:B</a></p>', hand)
        before = tf.read_text(self.sib_abs)
        write(self.src_abs, self.v1.replace("beta text", "beta v2"))
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 1, out)
        self.assertIn("address not in the English page: https://ja.example.org/a", out)
        self.assertEqual(tf.read_text(self.sib_abs), before)


class TestEnglishMovesBlocksAround(_Run):
    def setUp(self):
        super().setUp()
        write(self.src_abs, two_block_page("one", "two", "three"))
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("訳:two", "HAND two"))

    def follow(self, english):
        write(self.src_abs, english)
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        return self.sent()[n0:], tf.read_text(self.sib_abs)

    def test_reordered_blocks_need_no_model_call(self):
        sent, text = self.follow(two_block_page("three", "one", "two"))
        self.assertEqual(sent, [])
        self.assertLess(text.index("訳:three"), text.index("HAND two"))

    def test_inserted_block_is_the_only_one_sent(self):
        page_ = two_block_page("one", "two", "three").replace(
            "<p>two</p>", "<p>two</p>\n\n<p>brand new</p>")
        sent, text = self.follow(page_)
        self.assertEqual(sent, ["<p>brand new</p>"])
        self.assertIn("HAND two", text)
        self.assertIn("訳:brand new", text)

    def test_deleted_block_leaves_the_page_without_a_model_call(self):
        page_ = two_block_page("one", "two", "three").replace("<p>three</p>\n", "")
        sent, text = self.follow(page_)
        self.assertEqual(sent, [])
        self.assertNotIn("three", text)
        self.assertIn("HAND two", text)


# ------------------------------------------------- nobody's work overwritten
class TestSiblingSavedDuringTheRun(_Run):
    def test_a_sibling_that_changed_while_translating_is_not_overwritten(self):
        write(self.src_abs, page("intro 1", "alpha", "beta"))
        self.cmd(tf.cmd_run)
        write(self.src_abs, page("intro 1", "alpha", "beta v2"))
        sib_abs = self.sib_abs

        class SavingHuman(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                write(sib_abs, "a person saved this while the run was working\n")
                return super().chat(messages, max_tokens, temperature)
        self.rig_class(SavingHuman)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(tf.read_text(sib_abs),
                         "a person saved this while the run was working\n")
        self.assertEqual(rc, 6, out)
        self.assertIn("changed while this run was working", out)

    def test_dry_run_leaves_the_manifest_file_alone(self):
        write(self.src_abs, page("intro 1", "alpha", "beta"))
        self.cmd(tf.cmd_run)
        path = self.manifest().path
        before = tf.read_text(path)
        write(self.src_abs, page("intro 1", "alpha", "beta v2"))
        self.cmd(tf.cmd_run, dry_run=True)
        self.cmd(tf.cmd_run, dry_run=True, repair=True)
        self.assertEqual(tf.read_text(path), before)


class TestTimeBudget(_Run):
    def test_no_new_page_starts_after_the_budget_and_the_run_reads_as_deferred(self):
        rel2 = "content/projects/bar.md"
        write(self.src_abs, page("intro", "alpha", "beta"))
        write(os.path.join(self.root, rel2), page("bar intro", "bar alpha", "bar beta"))
        clock = {"t": 1000.0}

        class SlowRig(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                clock["t"] += 40.0                 # every model call "takes" 40 s
                return super().chat(messages, max_tokens, temperature)
        self.rig_class(SlowRig)
        real = tf.time.monotonic
        tf.time.monotonic = lambda: clock["t"]
        self.addCleanup(lambda: setattr(tf.time, "monotonic", real))
        rc, out = self.cmd(tf.cmd_run, stop_after=60)
        self.assertEqual(rc, 6, out)
        self.assertIn("time budget reached", out)
        self.assertIn("1 ok", out)
        done = [os.path.isfile(os.path.join(self.root, tf.sibling_path(r, "ja")))
                for r in (self.rel, rel2)]
        self.assertEqual(sorted(done), [False, True])
        clock["t"] += 5000
        rc, out = self.cmd(tf.cmd_run, stop_after=600)   # the next slot finishes it
        self.assertEqual(rc, 0, out)


class TestOneWriterPerSite(_Run):
    @unittest.skipIf(os.name == "nt", "native Windows has no fcntl: the site lock "
                     "does not exist there (README, 'one writer per site')")
    def test_second_holder_stands_down_with_the_deferred_code(self):
        with tf.site_lock("t"):
            with self.assertRaises(SystemExit) as cm:
                import contextlib
                import io
                with contextlib.redirect_stderr(io.StringIO()):
                    tf.site_lock("t").__enter__()
            self.assertEqual(cm.exception.code, 6)
        with tf.site_lock("t"):                   # released: free again
            pass

    def test_without_fcntl_the_command_warns_once_and_carries_on(self):
        import contextlib
        import io
        import sys
        from unittest import mock
        err = io.StringIO()
        with mock.patch.dict(sys.modules, {"fcntl": None}), \
                mock.patch.object(tf.site_lock, "_warned", False), \
                contextlib.redirect_stderr(err):
            with tf.site_lock("t"):
                with tf.site_lock("t"):           # no lock: a second one enters too
                    pass
        self.assertEqual(err.getvalue().count("no site lock on this platform"), 1)


# ------------------------------------------------------------------ baseline
class TestBaselineNeedsMoreThanAFileDate(_Run):
    def setUp(self):
        super().setUp()
        self.rel2 = "content/projects/bar.md"
        self.src2 = os.path.join(self.root, self.rel2)
        self.sib2 = os.path.join(self.root, tf.sibling_path(self.rel2, "ja"))

    def baseline(self, **kw):
        base = dict(from_dirs=None, untracked_from=self.root, dry_run=False)
        base.update(kw)
        return self.cmd(tf.cmd_baseline, **base)

    def test_touched_sibling_of_an_older_english_is_not_recorded_as_current(self):
        old = page("bar intro", "bar alpha", "bar beta")
        write(self.sib2, fake_ja(old).replace("訳:", "HAND:"))
        # the English gained a link afterwards; then a site-wide script touched
        # every sibling, so the file dates say "sibling is newer"
        write(self.src2, page("bar intro", 'bar alpha <a href="/new/">new</a>', "bar beta"))
        os.utime(self.src2, (1000, 1000))
        os.utime(self.sib2, (2000, 2000))
        rc, out = self.baseline()
        self.assertEqual(rc, 0, out)
        self.assertIsNone(self.manifest().get(self.rel2, "ja"))
        self.assertIn("does not look like a translation of that English", out)
        self.assertEqual(tf.classify(self.site, self.manifest(), self.rel2, "ja")[0],
                         "UNTRACKED")

    def test_matching_sibling_is_recorded_and_its_missing_numbers_are_listed(self):
        en = page("bar intro", "bar scored 21.7 in 51 runs", "bar beta")
        write(self.src2, en)
        write(self.sib2, fake_ja(en).replace("訳:", "HAND:").replace("51", "many"))
        os.utime(self.src2, (1000, 1000))
        os.utime(self.sib2, (2000, 2000))
        rc, out = self.baseline()
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.manifest().get(self.rel2, "ja")["hand"])
        self.assertIn("check   ja content/projects/bar.md", out)
        self.assertIn("51", out)
        self.assertIn("rest on file dates", out)


class TestAdoptHandUpdatedPairs(_Run):
    """A person brought a sibling up to date by hand after the English
    changed. Without --adopt-updated the pair is EDITED+STALE and following
    the English would re-translate the block the person just wrote."""

    def setUp(self):
        super().setUp()
        write(self.src_abs, page("intro", "scored 21.7", "beta"))
        self.cmd(tf.cmd_run)
        write(self.src_abs, page("intro", "scored 22.4", "beta"))
        os.utime(self.src_abs, (1000, 1000))

    def baseline(self, **kw):
        base = dict(from_dirs=None, untracked_from=None, dry_run=False, adopt_updated=True)
        base.update(kw)
        return self.cmd(tf.cmd_baseline, **base)

    def test_updated_sibling_is_adopted_and_not_retranslated(self):
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("訳:scored 21.7",
                                                               "HAND scored 22.4"))
        os.utime(self.sib_abs, (2000, 2000))
        self.assertEqual(self.state(), "EDITED+STALE")
        rc, out = self.baseline()
        self.assertIn("1 hand-updated pair(s) adopted", out)
        self.assertEqual(self.state(), "EDITED")
        n0 = len(self.sent())
        self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(self.sent()[n0:], [])
        self.assertIn("HAND scored 22.4", tf.read_text(self.sib_abs))

    def test_not_adopted_without_the_switch_or_without_the_new_number(self):
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("訳:scored 21.7",
                                                               "HAND scored 21.7"))
        os.utime(self.sib_abs, (2000, 2000))
        rc, out = self.baseline()                 # still says 21.7: not up to date
        self.assertNotIn("adopted", out)
        self.assertEqual(self.state(), "EDITED+STALE")
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("21.7", "22.4"))
        os.utime(self.sib_abs, (2000, 2000))
        rc, out = self.baseline(adopt_updated=False)
        self.assertEqual(self.state(), "EDITED+STALE")

    def test_a_sibling_older_than_the_english_edit_is_not_adopted(self):
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("訳:scored 21.7",
                                                               "HAND scored 22.4"))
        os.utime(self.sib_abs, (500, 500))
        self.baseline()
        self.assertEqual(self.state(), "EDITED+STALE")


# ------------------------------------------------------------------ catalogs
class TestLockedStringsKeepTheHandText(_Run):
    def setUp(self):
        super().setUp()
        self.en = os.path.join(self.root, "c/ui.en.yaml")
        write(self.en, "a:\n  text: Hello world friend\n")
        self.site = self.make_site(catalogs=[{"source": "c/ui.en.yaml",
                                              "out": "c/ui.{lang}.yaml",
                                              "select": ["/*/text"]}])
        self.cmd(tf.cmd_run)
        doc = tf._load_data(os.path.join(self.root, "c/ui.ja.yaml"))
        doc["strings"]["/a/text"].update(text="手で直した", lock=True)
        tf.write_catalog_out(self.site, tf.catalog_specs(self.site)[0], "ja",
                             ["/a/text"], doc["strings"])

    def entry(self):
        return tf._load_data(os.path.join(self.root, "c/ui.ja.yaml"))["strings"]["/a/text"]

    def test_hand_text_survives_a_second_english_change(self):
        write(self.en, "a:\n  text: Hello new world\n")
        self.cmd(tf.cmd_run, follow_english=True)
        write(self.en, "a:\n  text: Hello newest world\n")
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.entry()["text"], "訳:Hello newest world")
        self.assertEqual(self.entry()["hand_prev"]["text"], "手で直した")

    def test_a_follow_that_fails_verification_is_not_resent_every_run(self):
        write(self.en, "a:\n  text: Top 25 of 51 hello world\n")

        class DropsNumbers(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                self.sent.append(messages[-1]["content"])
                return {"choices": [{"message": {"content": "訳:こんにちは"},
                                     "finish_reason": "stop"}]}
        self.rig_class(DropsNumbers)
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.entry()["text"], "手で直した")     # hand text stays
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(self.sent()[n0:], [])
        self.assertEqual(rc, 0, out)
        st = tf.catalog_state(self.site, tf.catalog_specs(self.site)[0], "ja", follow=True)
        self.assertEqual(st["locked_stale"], ["/a/text"])     # still reported


# ------------------------------------------------------------------- numbers
class TestNumberValues(unittest.TestCase):
    def lost(self, src, out, lang):
        return tf.number_deltas(f"<p>{src}</p>", f"<p>{out}</p>", lang)

    def test_local_ways_of_writing_a_number_are_not_losses(self):
        cases = [
            ("1,915 tests, 159.2 s, 93%", "1.915 Tests, 159,2 s, 93 %", "de"),
            ("1,915 tests, 159.2 s, 93%", "1\u202f915 tests, 159,2 s, 93\u00a0%", "fr"),
            ("1,915 tests, 159.2 s, 93%", "1.915 pruebas, 159,2 s, 93 %", "es"),
            ("1,915 tests, 159.2 s, 93%", "1.915 testes, 159,2 s, 93%", "pt"),
            ("1,915 tests, 159.2 s, 93%", "1 915 тестов, 159,2 с, 93 %", "ru"),
            ("1,915 tests, 159.2 s, 93%", "1.915 test, 159,2 sn, %93", "tr"),
            ("1,915 tests, 159.2 s, 93%", "1.915 tes, 159,2 dtk, 93%", "id"),
            ("1,915 tests, 159.2 s, 93%", "1.915 bài kiểm tra, 159,2 giây, 93%", "vi"),
            ("1,915 tests, 159.2 s, 93%", "١٬٩١٥ اختبارًا، ١٥٩٫٢ ث، ٩٣٪", "ar"),
            ("1,915 tests, 159.2 s, 93%", "１９１５件、159.2秒、９３％", "ja"),
            ("on 2026-11-26", "le 26 novembre 2026", "fr"),
            ("on Nov 26, 2026", "2026年11月26日", "zh"),
            ("$0.60 in, $2.40 out", "入力$0.6、出力$2.4", "ja"),
            ("a 1M-token window against 128k", "100万トークン、こちらは12万8千", "ja"),
            ("49.8M tokens, 16.3M cached", "49,8 Mio. Token, 16,3 Millionen im Cache", "de"),
            ("49.8M tokens", "4980万个令牌", "zh"),
            ("a 500,000-token window", "50만 토큰", "ko"),
            ("about 5.8k requests", "yaklaşık 5,8 bin istek", "tr"),
            ("172k output tokens", "172 тыс. токенов", "ru"),
            ("a 120B model", "ein 120-Milliarden-Parameter-Modell", "de"),
            ("1,543M cached", "1,543 Milliarden im Cache", "de"),
            ("93/93 checks pass", "alle 93 Prüfungen bestanden", "de"),
            ("at 11pm", "um 23 Uhr", "de"),
            ("at 11 p.m. sharp", "à 23 h pile", "fr"),
            ("running 24/7", "im Dauerbetrieb", "de"),
            ("the 200th time", "zum x-ten Mal", "de"),
            ("i18n, K3, v0.1.0 and sha256", "Mehrsprachigkeit, K3", "de"),
        ]
        for src, out, lang in cases:
            self.assertEqual(self.lost(src, out, lang), [], (src, out, lang))

    def test_real_losses_are_named_as_the_english_wrote_them(self):
        cases = [
            ("93 of 100, 51 requests", "%93 doğruluk", "tr", ["100", "51"]),
            ("down from July's 49.8M", "im Vergleich zum Juli gesunken", "de", ["49.8M"]),
            ("4,181 lines", "4.188 Zeilen", "de", ["4,181"]),
            ("Astra 5.9, Sol 5.7", "Astra 5,9, Sol 5,1", "de", ["5.7"]),
            ("21.7 at $0.32", "27,1 für 0,32 $", "de", ["21.7"]),
            ("as of 2026-11-26", "на 25 ноября 2026 года", "ru", ["26"]),
            ("128k tokens", "128 Token", "de", ["128k"]),
            ("wrong at 11pm.", "falsch um Mitternacht.", "de", ["11pm"]),
        ]
        for src, out, lang, want in cases:
            self.assertEqual(self.lost(src, out, lang), want, (src, out, lang))

    def test_a_converted_unit_is_a_loss(self):
        self.assertEqual(self.lost("settled around 96 °F", "bei etwa 35,6 °C", "de"),
                         ["96", "°F"])
        self.assertEqual(self.lost("settled around 96 °F", "bei etwa 96 °C", "de"), ["°F"])
        self.assertEqual(self.lost("settled around 96 °F", "약 96°F에서", "ko"), [])
        self.assertEqual(self.lost("idle at 40 °C", "空闲时 40℃", "zh"), [])
        self.assertEqual(self.lost("12 inches wide", "30 cm breit", "de"), ["12"])

    def test_code_urls_and_attributes_are_not_prose(self):
        src = ('<p>See <a href="/p/v2-2026/">it</a>, <code>port 8188</code>, `x 4242`, '
               'https://x.example/123456 <img src="a-640.png" width="640"></p>'
               '\n\n<pre>data-size="320"</pre>')
        self.assertEqual(tf.number_deltas(src, "<p>見て</p>", "ja"), [])


class _Scripted:
    """A rig that answers from a script and records every request."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def chat(self, messages, max_tokens, temperature):
        self.requests.append(messages)
        return {"choices": [{"message": {"content": self.replies.pop(0)},
                             "finish_reason": "stop"}]}


class TestChunkNumberRepair(unittest.TestCase):
    def site(self, **kw):
        base = {"temperature": 0.7, "prompt_template": "hunyuan-mt"}
        base.update(kw)
        return tf.SiteConfig("t", {}, base)

    def test_second_request_is_fresh_and_names_the_exact_numbers(self):
        rig = _Scripted(["<p>%93 doğruluk</p>", "<p>100 üzerinden 93, 51 istek</p>"])
        tr = tf.Translator(self.site(), rig)
        out = tr.translate_chunk("<p>93 of 100 across 51 requests</p>", "tr")
        self.assertEqual(out, "<p>100 üzerinden 93, 51 istek</p>")
        self.assertEqual(tr.number_losses, [])
        second = rig.requests[1]
        self.assertEqual(len(second), 2)                    # not a conversation
        self.assertIn("93, 100, 51", second[0]["content"])
        self.assertIn("no unit may be converted", second[0]["content"])
        self.assertNotIn("93, 100, 51", rig.requests[0][0]["content"])

    def test_instruct_template_names_the_numbers_too(self):
        rig = _Scripted(["<p>hoch</p>", "<p>21,7</p>"])
        tr = tf.Translator(self.site(prompt_template="instruct"), rig)
        self.assertEqual(tr.translate_chunk("<p>Score 21.7</p>", "de"), "<p>21,7</p>")
        self.assertIn("21.7", rig.requests[1][0]["content"])

    def test_still_lost_then_the_block_is_translated_by_its_parts(self):
        chunk = "<p>First 93 of 100.</p><p>Then 51 requests.</p>"
        rig = _Scripted(["<p>İlk.</p><p>Sonra.</p>",          # loses all
                         "<p>İlk 93.</p><p>Sonra.</p>",        # named: still loses
                         "<p>İlk: 100 üzerinden 93.</p>",      # part 1
                         "<p>Sonra 51 istek.</p>"])            # part 2
        tr = tf.Translator(self.site(), rig)
        out = tr.translate_chunk(chunk, "tr")
        self.assertEqual(out, "<p>İlk: 100 üzerinden 93.</p>\n<p>Sonra 51 istek.</p>")
        self.assertEqual(tr.number_losses, [])
        self.assertIn("93, 100", rig.requests[2][0]["content"])
        self.assertIn("51", rig.requests[3][0]["content"])

    def test_a_loss_that_survives_is_recorded_not_raised(self):
        rig = _Scripted(["<p>yüksek</p>", "<p>çok yüksek</p>"])
        tr = tf.Translator(self.site(), rig)
        self.assertEqual(tr.translate_chunk("<p>Score 21.7</p>", "tr"), "<p>yüksek</p>")
        self.assertEqual(tr.number_losses,
                         [{"src": "<p>Score 21.7</p>", "lost": ["21.7"],
                           "kept_previous": False}])


class NumberEater(FakeRig):
    """Translates, but always drops the number 51 (every attempt)."""

    def chat(self, messages, max_tokens, temperature):
        r = super().chat(messages, max_tokens, temperature)
        m = r["choices"][0]["message"]
        m["content"] = m["content"].replace("51", "many")
        return r


class EatsOnce(FakeRig):
    """Drops 51 unless the request names the numbers."""

    def chat(self, messages, max_tokens, temperature):
        r = super().chat(messages, max_tokens, temperature)
        if "The numbers are:" not in messages[0]["content"]:
            m = r["choices"][0]["message"]
            m["content"] = m["content"].replace("51", "many")
        return r


class TestRunRepairsNumbers(_Run):
    def test_the_run_repairs_a_lost_number_by_itself(self):
        write(self.src_abs, page("intro", "refused 51 requests", "beta"))
        self.rig_class(EatsOnce)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertIn("訳:refused 51 requests", tf.read_text(self.sib_abs))
        self.assertEqual(self.state(), "CURRENT")
        self.assertNotIn("attention", self.manifest().get(self.rel, "ja"))

    def test_changed_block_that_cannot_be_repaired_keeps_its_previous_text(self):
        write(self.src_abs, two_block_page("one", "refused 50 requests", "three"))
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        write(self.src_abs, two_block_page("one", "refused 51 requests", "three v2"))
        self.rig_class(NumberEater)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)                           # a scheduler sees it
        text = tf.read_text(self.sib_abs)
        self.assertIn("訳:refused 50 requests", text)           # previous good block
        self.assertIn("訳:three v2", text)                      # the rest moved on
        self.assertNotIn("many", text)
        self.assertIn("ATTN", out)
        self.assertIn("NOT marked current", out)
        e = self.manifest().get(self.rel, "ja")
        self.assertEqual(e["attention"]["numbers"], ["51"])
        self.assertEqual(e["attention"]["kept_previous"], 1)
        self.assertEqual(self.state(), "STALE")                 # never current
        rc, rep = self.cmd(tf.cmd_report, append=None)
        self.assertIn("NEED ATTENTION", rep)
        self.assertNotIn("All translations current", rep)
        rc, st = self.cmd(tf.cmd_status)
        self.assertEqual(rc, 1, st)
        self.assertIn("number of the English still missing", st)

    def test_only_the_flagged_block_is_tried_again_then_it_is_held_for_a_person(self):
        write(self.src_abs, two_block_page("one", "refused 50 requests", "three"))
        self.cmd(tf.cmd_run)
        write(self.src_abs, two_block_page("one", "refused 51 requests", "three"))
        self.rig_class(NumberEater)
        for attempt in range(tf.ATTENTION_MAX_TRIES):
            n0 = len(self.sent())
            rc, out = self.cmd(tf.cmd_run)
            self.assertEqual(rc, 1, out)
            self.assertEqual(set(self.sent()[n0:]), {"<p>refused 51 requests</p>"})
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(self.sent()[n0:], [])
        self.assertIn("HELD", out)
        self.assertIn("needs a person", out)
        self.assertEqual(self.state(), "STALE")
        rc, rep = self.cmd(tf.cmd_report, append=None)
        self.assertIn("HELD after 3 tries", rep)

    def test_a_later_run_that_gets_the_number_clears_the_flag(self):
        write(self.src_abs, two_block_page("one", "refused 50 requests", "three"))
        self.cmd(tf.cmd_run)
        write(self.src_abs, two_block_page("one", "refused 51 requests", "three"))
        self.rig_class(NumberEater)
        self.cmd(tf.cmd_run)
        self.rig_class(FakeRig)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        self.assertIn("訳:refused 51 requests", tf.read_text(self.sib_abs))
        self.assertEqual(self.state(), "CURRENT")

    def test_a_hand_fix_clears_the_flag_without_a_model_call(self):
        write(self.src_abs, two_block_page("one", "refused 50 requests", "three"))
        self.cmd(tf.cmd_run)
        write(self.src_abs, two_block_page("one", "refused 51 requests", "three"))
        self.rig_class(NumberEater)
        self.cmd(tf.cmd_run)
        write(self.sib_abs, tf.read_text(self.sib_abs).replace(
            "訳:refused 50 requests", "HAND refused 51 requests"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent()[n0:], [])
        self.assertIn("HAND refused 51 requests", tf.read_text(self.sib_abs))
        self.assertEqual(self.state(), "EDITED")

    def test_new_page_with_a_number_nobody_can_get_across_is_written_but_flagged(self):
        write(self.src_abs, page("intro", "refused 51 requests", "beta"))
        self.rig_class(NumberEater)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertTrue(os.path.isfile(self.sib_abs))
        self.assertEqual(self.state(), "STALE")
        self.assertEqual(self.manifest().get(self.rel, "ja")["attention"]["kept_previous"], 0)

    def test_a_title_that_lost_its_number_is_redone_and_flagged_if_it_stays_lost(self):
        write(self.src_abs, page("intro", "alpha", "beta", title="Scores 15.3 of 20"))

        class TitleEater(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                r = super().chat(messages, max_tokens, temperature)
                m = r["choices"][0]["message"]
                if "<" not in m["content"]:
                    m["content"] = "訳:Scores"
                return r
        self.rig_class(TitleEater)
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.manifest().get(self.rel, "ja")["attention"]["numbers"],
                         ["15.3", "20"])


class TestRepairCommand(_Run):
    def setUp(self):
        super().setUp()
        self.en = two_block_page("one", "refused 51 requests of 93", "three",
                                 title="Scores 15.3")
        write(self.src_abs, self.en)
        self.rig_class(NumberEater)
        # an older translation, made before numbers were checked: recorded as
        # current although block two and nothing else lost "51"
        write(self.sib_abs, fake_ja(self.en).replace("51", "many")
              .replace('title: "Scores 15.3"', 'title: "訳:Scores 15.3"'))
        rc, out = self.cmd(tf.cmd_accept, files=[self.rel], release=True)
        self.assertEqual(self.state(), "CURRENT")

    def repair(self, **kw):
        return self.cmd(tf.cmd_repair, hand=False, **kw)

    def test_dry_run_lists_the_pair_and_writes_nothing(self):
        before = tf.read_text(self.sib_abs)
        rc, out = self.repair(dry_run=True)
        self.assertEqual(rc, 0, out)
        self.assertIn("would repair [REPAIR] content/projects/foo.md", out)
        self.assertIn("1 part(s) to re-translate for the numbers 51", out)
        self.assertEqual(tf.read_text(self.sib_abs), before)
        self.assertEqual(self.sent(), [])

    def test_only_the_affected_block_is_sent_and_replaced(self):
        self.rig_class(FakeRig)
        rc, out = self.repair()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent(), ["<p>refused 51 requests of 93</p>"])
        text = tf.read_text(self.sib_abs)
        self.assertIn("訳:refused 51 requests of 93", text)
        self.assertIn("訳:three", text)
        self.assertEqual(self.state(), "CURRENT")
        self.assertTrue(any("many" in b for b in self.backups()))
        rc, out = self.repair()
        self.assertIn("nothing to repair", out)

    def test_the_first_repair_request_already_names_the_numbers(self):
        seen = []

        class Peek(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                seen.append(messages[0]["content"])
                return super().chat(messages, max_tokens, temperature)
        self.rig_class(Peek)
        self.repair()
        self.assertIn("The numbers are: 51, 93.", seen[0])

    def test_a_repair_that_fails_keeps_the_text_and_flags_the_pair(self):
        before = tf.read_text(self.sib_abs)
        rc, out = self.repair()
        self.assertEqual(rc, 1, out)
        self.assertEqual(tf.read_text(self.sib_abs), before)     # nothing got worse
        self.assertEqual(self.state(), "STALE")                  # and it is not current
        self.assertEqual(self.manifest().get(self.rel, "ja")["attention"]["numbers"], ["51"])

    def test_hand_edited_pages_only_with_the_flag(self):
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("訳:three", "HAND three"))
        self.assertEqual(self.state(), "EDITED")
        self.rig_class(FakeRig)
        rc, out = self.repair()
        self.assertIn("hand-edited (51); --hand includes it", out)
        self.assertEqual(self.sent(), [])
        rc, out = self.cmd(tf.cmd_repair, hand=True)
        self.assertEqual(rc, 0, out)
        text = tf.read_text(self.sib_abs)
        self.assertIn("HAND three", text)                        # untouched block
        self.assertIn("訳:refused 51 requests of 93", text)

    def test_a_failed_repair_of_a_hand_page_leaves_it_protected(self):
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("訳:three", "HAND three"))
        rc, out = self.cmd(tf.cmd_repair, hand=True)
        self.assertEqual(rc, 1, out)
        self.assertIn("HAND three", tf.read_text(self.sib_abs))
        self.assertEqual(self.state(), "EDITED+STALE")
        n0 = len(self.sent())
        self.cmd(tf.cmd_run)                                      # a plain run: hands off
        self.assertEqual(self.sent()[n0:], [])

    def test_a_number_that_moved_to_the_next_paragraph_is_not_a_loss(self):
        sib = tf.read_text(self.sib_abs).replace("訳:refused many requests of 93",
                                                 "訳:refused requests of 93")
        write(self.sib_abs, sib.replace("訳:three", "訳:three (51)"))
        self.cmd(tf.cmd_accept, files=[self.rel], release=True)
        rc, out = self.repair(dry_run=True)
        self.assertIn("nothing to repair", out)

    def test_a_number_elsewhere_on_a_page_without_headings_does_not_hide_the_loss(self):
        en = ("---\ntitle: T\n---\n\n" + f"<p>{FILLER}</p>\n\n<p>refused 51 requests</p>\n\n"
              "<p>one</p>\n\n<p>two</p>\n\n<p>later, 51 again</p>\n")
        write(self.src_abs, en)
        write(self.sib_abs, fake_ja(en).replace("訳:refused 51 requests", "訳:refused requests"))
        self.cmd(tf.cmd_accept, files=[self.rel], release=True)
        rc, out = self.repair(dry_run=True)
        self.assertIn("1 part(s) to re-translate for the numbers 51", out)

    def test_report_counts_pairs_that_need_a_repair(self):
        rc, rep = self.cmd(tf.cmd_report, append=None)
        self.assertIn("1 translated pair(s) follow the current English but miss a number",
                      rep)

    def test_a_frontmatter_field_is_repaired_too(self):
        write(self.sib_abs, fake_ja(self.en).replace('title: "Scores 15.3"',
                                                     'title: "訳:Scores"'))
        self.cmd(tf.cmd_accept, files=[self.rel], release=True)
        self.rig_class(FakeRig)
        rc, out = self.repair()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent(), ["Scores 15.3"])
        self.assertIn("訳:Scores 15.3", tf.read_text(self.sib_abs))


class TestRelinkHandMadePages(_Run):
    """A hand-made sibling links to the English articles: a visitor reading
    Japanese is sent to English by every internal link."""

    def setUp(self):
        super().setUp()
        self.site = self.make_site(link_dirs=["projects"])
        en = page("intro", 'see <a href="/projects/bar/">bar</a> and '
                           '<a href="/projects/nope/">nope</a>', "beta")
        write(self.src_abs, en)
        write(os.path.join(self.root, "content/projects/bar.md"), page("b", "b", "b"))
        write(os.path.join(self.root, "content/projects/bar.ja.md"), fake_ja(page("b", "b", "b")))
        self.hand = fake_ja(en).replace("訳:", "HAND:")
        write(self.sib_abs, self.hand)
        self.cmd(tf.cmd_baseline, from_dirs=None, untracked_from=self.root, dry_run=False,
                 adopt_updated=False)

    def test_links_point_to_the_language_page_where_it_exists_and_nothing_else_moves(self):
        rc, out = self.cmd(tf.cmd_repair, links=True, hand=False, dry_run=True)
        self.assertIn("would relink ja content/projects/foo.md: 0 -> 1", out)
        self.assertEqual(tf.read_text(self.sib_abs), self.hand)
        rc, out = self.cmd(tf.cmd_repair, links=True, hand=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(tf.read_text(self.sib_abs),
                         self.hand.replace('href="/projects/bar/"', 'href="/ja/projects/bar/"'))
        self.assertEqual(self.sent(), [])                       # no model call
        self.assertEqual(self.state(), "EDITED")                # still a person's page
        self.assertTrue(any(b == self.hand for b in self.backups()))
        rc, out = self.cmd(tf.cmd_repair, links=True, hand=False)
        self.assertIn("relink: 0 file(s)", out)


# ------------------------------------------------ structure, links, commands
class TestWhatATranslatedBlockMustKeep(unittest.TestCase):
    def site(self):
        return tf.SiteConfig("t", {}, {"temperature": 0.3, "prompt_template": "hunyuan-mt"})

    def fails(self, chunk, reply, lang="de"):
        """True when a model that keeps answering `reply` cannot get the chunk
        accepted."""
        rig = _Scripted([reply] * 12)
        try:
            tf.Translator(self.site(), rig).translate_chunk(chunk, lang)
        except RuntimeError as e:
            return str(e)
        return ""

    def test_every_tag_stripped_is_not_faithful(self):
        chunk = "<p>First point.</p>\n<ul>\n<li>one item</li>\n<li>two items</li>\n</ul>"
        self.assertTrue(tf.structure_deltas(chunk, "Erster Punkt. ein Element, zwei Elemente"))
        self.assertIn("<p> tags 1->0", self.fails(chunk, "Erster Punkt. ein Element"))

    def test_dropped_emphasis_alone_is_tolerated(self):
        self.assertEqual(tf.structure_deltas("<p>A <strong>bold</strong> claim.</p>",
                                             "<p>Eine kühne Behauptung.</p>"), [])

    def test_a_dropped_link_fails(self):
        chunk = '<p>Read <a href="https://example.org/a">the guide</a> first.</p>'
        self.assertIn("links 1->0", self.fails(chunk, "<p>Lesen Sie zuerst die Anleitung.</p>"))

    def test_a_changed_url_is_put_back_from_the_english(self):
        chunk = '<p>Read <a href="https://example.org/guide">the guide</a> first.</p>'
        rig = _Scripted(['<p>Lesen Sie <a href="https://example.org/guise">die Anleitung</a>.</p>'])
        out = tf.Translator(self.site(), rig).translate_chunk(chunk, "de")
        self.assertIn('href="https://example.org/guide"', out)

    def test_a_changed_url_in_a_whole_page_fails_verification(self):
        src = '<p>Read <a href="https://example.org/guide">the guide</a> first.</p>\n' * 4
        out = src.replace("guide\"", "guise\"").replace("Read", "Lesen Sie").replace(
            "the guide", "die Anleitung und").replace("first", "zuerst")
        problems = tf.verify_structure(src, out, "de", self.site())
        self.assertTrue(any("link target changed" in p for p in problems), problems)

    def test_two_links_in_another_order_are_not_a_changed_target(self):
        src = ('<p>Read <a href="/a/">A</a> and <a href="/b/">B</a> before you start '
               'the long and careful work.</p>\n') * 3
        out = ('<p>Lesen Sie <a href="/b/">B</a> und <a href="/a/">A</a>, bevor Sie mit '
               'der langen Arbeit beginnen.</p>\n') * 3
        self.assertEqual([p for p in tf.verify_structure(src, out, "de", self.site())
                          if "link" in p], [])

    def test_a_dropped_inline_code_span_fails(self):
        chunk = "<p>Run <code>llctl build</code> and then check.</p>"
        self.assertIn("inline code 1->0", self.fails(chunk, "<p>Bauen und prüfen.</p>"))

    def test_a_dropped_backtick_span_fails(self):
        chunk = "Run `llctl build` and then check the result."
        self.assertIn("markdown inline code", self.fails(chunk, "Bauen und prüfen."))

    def test_a_command_the_model_rewrote_comes_back_exactly(self):
        chunk = ("<p>Then run it:</p>\n<pre><code>transforge run --site demo\n"
                 "git push origin dev</code></pre>\n<p>and <code>ls -la</code>, `uv sync`.</p>")
        masked, spans = tf.mask_code_spans(chunk)
        self.assertNotIn("git push", masked.replace(spans[0], ""))   # the listing is hidden
        reply = (masked.replace("Then run it:", "Dann ausführen:").replace(" and ", " und ")
                 .replace("i1:ls -la", "i1:ls -alle").replace("i2:uv sync", "i2:uv synchron"))
        rig = _Scripted([reply])
        out = tf.Translator(self.site(), rig).translate_chunk(chunk, "de")
        self.assertIn("<pre><code>transforge run --site demo\ngit push origin dev</code></pre>",
                      out)
        self.assertIn("<code>ls -la</code>", out)
        self.assertIn("`uv sync`", out)

    def test_a_changed_markdown_fence_count_fails_the_page(self):
        src = "Intro text here.\n\n```sh\nllctl build\n```\n\nMore prose after it.\n" * 3
        out = "Einleitung hier.\n\nllctl build\n\nMehr Text danach und noch mehr.\n" * 3
        self.assertTrue(any("markdown fences" in p
                            for p in tf.verify_structure(src, out, "de", self.site())))


class TestTheWordNsfw(unittest.TestCase):
    def site(self):
        return tf.SiteConfig("t", {}, {"temperature": 0.3})

    def test_a_translation_may_not_introduce_it(self):
        src = "<p>The adult test has 51 questions that many models refuse.</p>"
        rig = _Scripted(["<p>成人向けテスト（NSFW）には51問あります。</p>",
                         "<p>成人向けテストには51問あります。</p>"])
        out = tf.Translator(self.site(), rig).translate_chunk(src, "ja")
        self.assertNotIn("NSFW", out)
        self.assertEqual(len(rig.requests), 2)

    def test_a_page_that_says_it_where_the_english_does_not_fails(self):
        src = ("---\ntitle: The adult test\n---\n\n"
               + "<p>The adult test has 51 questions that many models refuse.</p>\n" * 4)
        ok = src.replace("The adult test has 51 questions that many models refuse.",
                         "成人向けテストには、多くのモデルが拒否する51問があります。")
        self.assertEqual([p for p in tf.verify_structure(src, ok, "ja", self.site())
                          if "NSFW" in p], [])
        for bad in (ok.replace("成人向けテストには", "nsfwテストには", 1),
                    ok.replace("title: The adult test", "title: NSFW テスト")):
            self.assertTrue(any("NSFW" in p for p in
                                tf.verify_structure(src, bad, "ja", self.site())), bad[:60])

    def test_english_that_says_it_allows_it(self):
        src = "<p>The NSFW+ tab lists the adult scores of every model.</p>" * 3
        out = "<p>NSFW+ タブには各モデルの成人向けスコアが並びます。</p>" * 3
        self.assertEqual([p for p in tf.verify_structure(src, out, "ja", self.site())
                          if "NSFW" in p], [])

    def test_catalog_strings_too(self):
        self.assertTrue(any("NSFW" in p for p in tf.string_problems(
            "Adult scores", "NSFWスコア", "ja")))


class TestEnglishLeftUntranslated(unittest.TestCase):
    EN = ("<p>This is the part of the page that explains what the tool does and "
          "why it is there, with the details that you would expect from it.</p>")

    def site(self):
        return tf.SiteConfig("t", {}, {"temperature": 0.3})

    def test_an_echoed_chunk_is_retried_for_latin_script_languages(self):
        for lang, good in (("es", "<p>Esta es la parte que explica la herramienta.</p>"),
                           ("pt", "<p>Esta é a parte que explica a ferramenta.</p>"),
                           ("fr", "<p>Voici la partie qui explique l'outil.</p>"),
                           ("de", "<p>Dies ist der Teil, der das Werkzeug erklärt.</p>")):
            rig = _Scripted([self.EN, good])
            out = tf.Translator(self.site(), rig).translate_chunk(self.EN, lang)
            self.assertEqual(out, good, lang)

    def test_a_block_that_stays_english_is_accepted_after_one_more_try(self):
        # a prompt the reader is meant to copy: the page must not fail for it
        rig = _Scripted([self.EN, self.EN])
        out = tf.Translator(self.site(), rig).translate_chunk(self.EN, "fr")
        self.assertEqual(out, self.EN)
        self.assertEqual(len(rig.requests), 2)

    def test_a_page_still_in_english_fails_verification(self):
        src = self.EN * 4
        self.assertTrue(any("mostly English" in p
                            for p in tf.verify_structure(src, src, "de", self.site())))

    def test_a_quoted_english_sentence_is_fine(self):
        src = self.EN * 4
        out = ("<p>Dies ist der Teil, der erklärt, was das Werkzeug tut: "
               "„the tool does what it is there for“.</p>") * 4
        self.assertEqual([p for p in tf.verify_structure(src, out, "de", self.site())
                          if "English" in p], [])


if __name__ == "__main__":
    unittest.main()
