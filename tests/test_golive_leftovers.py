"""Leftovers of the first live run of "English leads" (2026-11-27).

What a visitor needs is unchanged: every language shows what the English page
says, in that language. What the live run showed was still in the way:

  * a copy's frontmatter was rebuilt from the English page, so text the tool
    does not translate (a page driven by its frontmatter: headline, lede, seat
    lists) went back to ENGLISH in seven languages;
  * a mangled Markdown link address reached a page: only href/src attributes
    were protected, not `[text](address)`;
  * eight pairs failed every time: a chunk cut inside <figure><pre>, fenced
    code sent to the model, an inline SVG with 41 labels sent as one piece,
    and a brand the English writes joined in lower case read as an injected
    term;
  * a list of twenty items was re-translated whole to get one number back.
"""
import os
import unittest

from test_english_leads import FILLER, FakeRig, _Site, fake_ja, tf, write


class _Run(_Site):
    def manifest(self):
        return tf.Manifest("t")

    def state(self, lang="ja"):
        return tf.classify(self.site, self.manifest(), self.rel, lang)[0]

    def rig_class(self, cls):
        tf.Rig = lambda s: self.rigs.append(cls(s)) or self.rigs[-1]

    def fm(self, path=None):
        return tf._fm_dict(tf.split_frontmatter(tf.read_text(path or self.sib_abs))[0])


def board_page(body="alpha text", headline="Who is behind it", role="Founder",
               updated="2026-11-01", extra=""):
    """A page whose template is driven by its frontmatter."""
    return ("---\ntitle: \"About\"\ntemplate: about.html\n"
            f"updated: {updated}\ncover: /img/a.png\n"
            f"headline: \"{headline}\"\n"
            "board:\n"
            f"  - name: Ann\n    role: \"{role}\"\n"
            "  - name: Bob\n    role: \"Advisor\"\n"
            f"{extra}---\n\n<p>{FILLER}</p>\n\n<p>{body}</p>\n")


HAND_FM = {"headline": "だれが作っているか", "board/0/role": "創設者", "board/1/role": "顧問"}


class TestCopyKeepsItsOwnFrontmatterText(_Run):
    def setUp(self):
        super().setUp()
        write(self.src_abs, board_page())
        rc, out = self.cmd(tf.cmd_run)
        self.assertEqual(rc, 0, out)
        # a person translates the frontmatter text the tool does not translate
        sib = tf.read_text(self.sib_abs)
        for en, ja in (("Who is behind it", "だれが作っているか"), ("Founder", "創設者"),
                       ("Advisor", "顧問")):
            self.assertIn(en, sib)
            sib = sib.replace(en, ja)
        write(self.sib_abs, sib.replace("---\n\n", "layout_translated: true\n---\n\n", 1))
        self.assertEqual(self.state(), "EDITED")

    def hand(self):
        fm = self.fm()
        return {"headline": fm["headline"], "board/0/role": fm["board"][0]["role"],
                "board/1/role": fm["board"][1]["role"]}

    def test_english_body_edit_leaves_the_translated_frontmatter_alone(self):
        write(self.src_abs, board_page(body="alpha v2", updated="2026-11-27"))
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.hand(), HAND_FM)                 # not English again
        fm = self.fm()
        self.assertIs(fm.get("layout_translated"), True)       # a key only the copy has
        self.assertEqual(str(fm["updated"]), "2026-11-27")     # a date follows the English
        self.assertIn("訳:alpha v2", tf.read_text(self.sib_abs))
        self.assertEqual(self.state(), "CURRENT")

    def test_force_keeps_it_too(self):
        rc, out = self.cmd(tf.cmd_run, force=True, files=[self.rel])
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.hand(), HAND_FM)

    def test_repair_keeps_it_too(self):
        write(self.src_abs, board_page(body="refused 51 requests"))
        self.cmd(tf.cmd_run, follow_english=True)
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("51", "many"))
        self.cmd(tf.cmd_repair, hand=True)
        self.assertEqual(self.hand(), HAND_FM)
        self.assertIn("51", tf.read_text(self.sib_abs))

    def test_english_change_to_such_text_is_flagged_not_overwritten(self):
        write(self.src_abs, board_page(headline="Who runs it", role="Founder and editor"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.hand(), HAND_FM)                 # still the person's text
        self.assertIn("frontmatter text this tool does not translate", out)
        self.assertIn("/headline", out)
        self.assertIn("/board/0/role", out)
        self.assertNotIn("/board/1/role", out)
        self.assertEqual(self.sent()[n0:], [])
        self.assertNotIn(self.state(), ("CURRENT", "EDITED"))  # never current
        rc, rep = self.cmd(tf.cmd_report, append=None)
        self.assertIn("NEED ATTENTION", rep)

    def test_the_flag_clears_when_a_person_updates_that_text(self):
        write(self.src_abs, board_page(headline="Who runs it"))
        self.cmd(tf.cmd_run, follow_english=True)
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("だれが作っているか",
                                                               "だれが運営しているか"))
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.fm()["headline"], "だれが運営しているか")
        self.assertEqual(self.state(), "EDITED")
        # and the next English change to it is flagged again
        write(self.src_abs, board_page(headline="Who runs it now"))
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 1, out)
        self.assertIn("/headline", out)

    def test_text_that_was_only_a_copy_of_the_english_follows_the_english(self):
        # nobody translated Bob's role back to English by hand: restore it
        write(self.sib_abs, tf.read_text(self.sib_abs).replace("顧問", "Advisor"))
        self.cmd(tf.cmd_run, follow_english=True)             # records the English leaves
        write(self.src_abs, board_page(role="Founder", body="alpha v2").replace(
            '"Advisor"', '"Senior advisor"').replace("/img/a.png", "/img/b.png"))
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        fm = self.fm()
        self.assertEqual(fm["board"][1]["role"], "Senior advisor")
        self.assertEqual(fm["cover"], "/img/b.png")
        self.assertEqual(fm["board"][0]["role"], "創設者")

    def test_a_field_added_to_translate_fields_later_keeps_the_hand_text(self):
        self.cmd(tf.cmd_run, follow_english=True)             # src_fm recorded
        self.site = self.make_site(translate_fields=["title", "headline"])
        write(self.src_abs, board_page(body="alpha v2"))
        n0 = len(self.sent())
        rc, out = self.cmd(tf.cmd_run, follow_english=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.fm()["headline"], "だれが作っているか")
        self.assertNotIn("Who is behind it", self.sent()[n0:])


class _Scripted:
    """A rig that answers from a script (or a function) and records requests."""

    def __init__(self, replies):
        self.replies = replies
        self.requests = []

    def chat(self, messages, max_tokens, temperature):
        self.requests.append(messages)
        user = messages[-1]["content"]
        reply = self.replies(user) if callable(self.replies) else self.replies.pop(0)
        return {"choices": [{"message": {"content": reply}, "finish_reason": "stop"}]}

    def sent(self):
        return "\n".join(m["content"] for r in self.requests for m in r)


def plain_site(**kw):
    base = {"temperature": 0.3, "prompt_template": "hunyuan-mt"}
    base.update(kw)
    return tf.SiteConfig("t", {}, base)


# ------------------------------------------------------------ link addresses
class TestMarkdownLinkAddresses(unittest.TestCase):
    EN = "Read [the guide](/projects/managing-my-websites/) and [the kit](https://example.org/kit) first."

    def test_a_mangled_markdown_address_is_put_back_from_the_english(self):
        rig = _Scripted(["Leia [o guia](/projects/managing-my-wewebsites/) e "
                         "[o kit](https://example.org/kit) primeiro."])
        out = tf.Translator(plain_site(), rig).translate_chunk(self.EN, "pt")
        self.assertIn("](/projects/managing-my-websites/)", out)
        self.assertNotIn("wewebsites", out)

    def test_a_dropped_markdown_link_is_not_faithful(self):
        rig = _Scripted(["Leia o guia e [o kit](https://example.org/kit) primeiro."] * 12)
        with self.assertRaises(RuntimeError) as cm:
            tf.Translator(plain_site(), rig).translate_chunk(self.EN, "pt")
        self.assertIn("markdown links 2->1", str(cm.exception))

    def test_a_translated_frontmatter_field_keeps_its_addresses(self):
        site = plain_site(translate_fields=["intro"])
        rig = _Scripted(["Fazemos o [MakoBench](/makobemch/) e guias."])
        fm = tf.Translator(site, rig).translate_frontmatter(
            'intro: "We make [MakoBench](/makobench/) and guides."', "pt")
        self.assertIn("[MakoBench](/makobench/)", fm)


class TestForeignAddresses(unittest.TestCase):
    """After a run, and in `verify`: no copy carries a link or image address
    its English does not have."""
    EN = ("---\ntitle: About\nrepo: https://github.com/example/tool\n---\n\n"
          + "We wrote [a long article](/projects/managing-my-websites/) about how the "
            "whole thing is run, with every detail that you would want from it.\n\n"
          + '<p>And <a href="/projects/other/">another one</a> with <img src="/img/a.png"> in it.</p>\n')

    def site(self, **kw):
        return plain_site(link_dirs=["projects"], **kw)

    def problems(self, out, lang="pt"):
        return [p for p in tf.verify_structure(self.EN, out, lang, self.site())
                if p.startswith("address not in the English page")]

    def pt(self):
        return (self.EN.replace("We wrote", "Escrevemos").replace("a long article", "um artigo longo")
                .replace("about how the whole thing is run, with every detail that you would "
                         "want from it", "sobre como tudo funciona, com cada detalhe")
                .replace("And", "E").replace("another one", "outro").replace("with", "com")
                .replace(" in it", ""))

    def test_a_faithful_copy_has_none(self):
        self.assertEqual(self.problems(self.pt()), [])

    def test_a_mangled_markdown_address_is_named(self):
        bad = self.pt().replace("managing-my-websites", "managing-my-wewebsites")
        self.assertEqual(self.problems(bad), [
            "address not in the English page: /projects/managing-my-wewebsites/"])

    def test_a_placeholder_nobody_filled_in_is_named(self):
        bad = self.pt().replace("](/projects/managing-my-websites/)", "](@ARTICLE@)")
        self.assertEqual(self.problems(bad), ["address not in the English page: @ARTICLE@"])

    def test_html_and_image_addresses_and_urls_in_frontmatter_count_too(self):
        for old, new in (('href="/projects/other/"', 'href="/projects/otter/"'),
                         ('src="/img/a.png"', 'src="/img/b.png"'),
                         ("https://github.com/example/tool", "https://github.com/exemplo/tool")):
            self.assertEqual(len(self.problems(self.pt().replace(old, new))), 1, new)

    def test_a_scheme_in_a_sentence_is_not_an_address(self):
        ok = self.pt() + "\nDie http://-Adressen und http://&lt;host&gt;:8765 bleiben.\n"
        self.assertEqual(self.problems(ok), [])

    def test_a_language_prefix_is_fine(self):
        ok = self.pt().replace("](/projects/managing-my-websites/)",
                               "](/pt/projects/managing-my-websites/)")
        self.assertEqual(self.problems(ok), [])
        self.assertEqual(len(self.problems(ok.replace("/pt/projects/managing", "/pt/projects/menaging"))), 1)


class TestVerifyCommandNamesForeignAddresses(_Run):
    def test_verify_flags_the_copy(self):
        en = ("---\ntitle: \"T\"\n---\n\n" + f"<p>{FILLER}</p>\n\n"
              "See [the article](/projects/real/) for more.\n")
        write(self.src_abs, en)
        write(self.sib_abs, fake_ja(en).replace("See [the article](/projects/real/) for more.",
                                                "[記事](@ARTICLE_URL@) を見てください。"))
        rc, out = self.cmd(tf.cmd_verify)
        self.assertEqual(rc, 1, out)
        self.assertIn("address not in the English page: @ARTICLE_URL@", out)


class TestMarkdownInternalLinks(_Run):
    """The About pages link to the articles with Markdown links; in every
    language they went to the English article."""

    def setUp(self):
        super().setUp()
        self.site = self.make_site(link_dirs=["projects"])
        self.en = ("---\ntitle: \"T\"\nintro: \"We make [bar](/projects/bar/) and [nope](/projects/nope/).\"\n"
                   "---\n\n" + f"<p>{FILLER}</p>\n\nSee [bar](/projects/bar/) and [nope](/projects/nope/).\n")
        write(self.src_abs, self.en)
        write(os.path.join(self.root, "content/projects/bar.md"), "---\ntitle: b\n---\n\n<p>b</p>\n")
        write(os.path.join(self.root, "content/projects/bar.ja.md"), "---\ntitle: b\n---\n\n<p>b</p>\n")

    def test_a_translated_page_links_to_the_language_page_where_it_exists(self):
        rc, out = self.cmd(tf.cmd_run, files=[self.rel])
        self.assertEqual(rc, 0, out)
        text = tf.read_text(self.sib_abs)
        self.assertIn("](/ja/projects/bar/)", text)
        self.assertIn("](/projects/nope/)", text)
        self.assertNotIn("](/projects/bar/)", text)

    def test_repair_links_reaches_markdown_links_in_body_and_frontmatter(self):
        hand = fake_ja(self.en).replace("訳:", "HAND:")
        write(self.sib_abs, hand)
        rc, out = self.cmd(tf.cmd_repair, links=True, hand=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(tf.read_text(self.sib_abs),
                         hand.replace("](/projects/bar/)", "](/ja/projects/bar/)"))
        self.assertEqual(tf.read_text(self.sib_abs).count("](/ja/projects/bar/)"), 2)
        self.assertEqual([p for p in tf.verify_structure(self.en, tf.read_text(self.sib_abs),
                                                         "ja", self.site) if "prefixed" in p], [])


# ------------------------------------------------- what never goes to the model
class TestCodeStyleAndScriptAreNeverSent(unittest.TestCase):
    STYLE = "<style>\n.cost-chart { margin:1.5rem 0 2rem; }\n\nfigcaption { font-size:.9em; }\n</style>"
    FENCE = "```bash\n# start the stack\ndocker compose up -d\n\ndocker compose logs -f\n```"

    def translate(self, chunk, reply_for):
        rig = _Scripted(reply_for)
        out = tf.Translator(plain_site(), rig).translate_chunk(chunk, "de")
        return out, rig

    def test_a_style_block_comes_back_exactly_and_is_not_shown(self):
        chunk = self.STYLE + "\n<p>The chart shows 1.5 million tokens.</p>"
        out, rig = self.translate(chunk, lambda u: u.replace(
            "The chart shows 1.5 million tokens.", "Das Diagramm zeigt 1,5 Millionen Token."))
        self.assertIn(self.STYLE, out)
        self.assertNotIn("rem", rig.sent())
        self.assertIn("1,5 Millionen", out)

    def test_a_script_block_too(self):
        script = '<script>\nconst n = 1.5;\n\nrender(n);\n</script>'
        out, rig = self.translate(script + "\n<p>Hello there.</p>",
                                  lambda u: u.replace("Hello there.", "Hallo."))
        self.assertIn(script, out)
        self.assertNotIn("render", rig.sent())

    def test_fenced_code_comes_back_exactly_and_is_not_shown(self):
        chunk = "Run this:\n\n" + self.FENCE + "\n\nThen wait."
        out, rig = self.translate(chunk, lambda u: u.replace("Run this:", "Ausführen:")
                                  .replace("Then wait.", "Dann warten."))
        self.assertIn(self.FENCE, out)
        self.assertNotIn("docker compose", rig.sent())

    def test_a_fence_the_model_drops_is_not_faithful(self):
        chunk = "Run this:\n\n" + self.FENCE + "\n\nThen wait."
        rig = _Scripted(lambda u: "Ausführen:\n\nDann warten.")
        with self.assertRaises(RuntimeError) as cm:
            tf.Translator(plain_site(), rig).translate_chunk(chunk, "de")
        self.assertIn("markdown fences 2->0", str(cm.exception))

    def test_a_copy_whose_style_block_differs_fails_verification(self):
        src = self.STYLE + "\n" + "<p>The chart shows how the cost of the tokens moved over the months.</p>\n" * 3
        good = src.replace("The chart shows how the cost of the tokens moved over the months.",
                           "Das Diagramm zeigt die Kosten im Lauf der Monate.")
        site = plain_site()
        self.assertEqual([p for p in tf.verify_structure(src, good, "de", site) if "style" in p], [])
        respaced = good.replace("margin:1.5rem 0 2rem;", "margin:1.5rem  0 2rem;")
        self.assertEqual([p for p in tf.verify_structure(src, respaced, "de", site) if "style" in p], [])
        bad = good.replace("1.5rem", "1,5rem").replace(".9em", "0,9em")
        self.assertTrue(any("style/script blocks that differ" in p
                            for p in tf.verify_structure(src, bad, "de", site)))

    def test_blocks_never_cut_a_style_block(self):
        self.assertEqual(len(tf.text_blocks(self.STYLE + "\n\n<p>x</p>")), 2)


class TestNumberRepairLeavesStyleAlone(_Run):
    def test_repairing_a_block_with_a_style_element_never_sends_the_css(self):
        style = "<style>\n.c { margin:1.5rem 0 2rem; }\n</style>"
        en = ("---\ntitle: \"T\"\n---\n\n" + f"<p>{FILLER}</p>\n\n"
              f"<figure>\n{style}\n<p>refused 51 requests</p>\n</figure>\n")
        write(self.src_abs, en)
        write(self.sib_abs, fake_ja(en).replace("51", "many"))
        self.cmd(tf.cmd_accept, files=[self.rel])
        rc, out = self.cmd(tf.cmd_repair, hand=False)
        self.assertEqual(rc, 0, out)
        text = tf.read_text(self.sib_abs)
        self.assertIn(style, text)
        self.assertIn("訳:refused 51 requests", text)
        self.assertFalse(any("rem" in s for s in self.sent()))


class TestChunksNeverCutAnOpenBlock(unittest.TestCase):
    def test_an_oversized_section_is_packed_by_whole_blocks(self):
        brief = "\n\n".join(f"## Part {i}\n- a line of the brief that is long enough to matter {i}"
                            for i in range(12))
        body = ("<p>" + "intro " * 60 + "</p>\n\n<figure>\n<pre>\n" + brief
                + "\n</pre>\n<figcaption>The brief</figcaption>\n</figure>\n\n<p>" + "after " * 60 + "</p>")
        tr = tf.Translator(plain_site(max_chunk_chars=500), None)
        chunks = tr.split_chunks(body)
        self.assertGreater(len(chunks), 1)
        for c in chunks:
            self.assertEqual(tf.html_balance_deltas("", c), [], c[:60])
        self.assertEqual("\n\n".join(chunks), body)


class TestInlineSvgLabels(unittest.TestCase):
    SVG = ('<svg viewBox="0 0 100 40" role="img">\n<rect x="1" y="1" width="98" height="38"/>\n'
           '<text x="10" y="12" class="t">Your models</text>\n'
           '<text x="10" y="24"><tspan>The judge</tspan> <tspan>scores 21.7</tspan></text>\n'
           '<text x="10" y="36">4.5</text>\n</svg>')

    def reply(self, user):
        seg = user.split("\n\n", 1)[1] if "\n\n" in user and "<" not in user else user
        labels = {"Your models": "Ihre Modelle", "The judge": "Das Bewertungsmodell",
                  "scores 21.7": "vergibt viele Punkte"}
        if seg in labels:
            return labels[seg]
        return user.replace("The five blocks.", "Die fünf Blöcke.")

    def test_labels_are_translated_one_by_one_and_the_drawing_is_untouched(self):
        chunk = '<figure class="diagram">\n' + self.SVG + "\n</figure>\n<p>The five blocks.</p>"
        rig = _Scripted(self.reply)
        out = tf.Translator(plain_site(), rig).translate_chunk(chunk, "de")
        self.assertIn(">Ihre Modelle</text>", out)
        self.assertIn("<tspan>Das Bewertungsmodell</tspan>", out)
        self.assertIn("<tspan>scores 21.7</tspan>", out)        # lost its number: stays English
        self.assertIn('<text x="10" y="36">4.5</text>', out)    # nothing to translate
        self.assertEqual(tf.count(out, r"<text[\s>]"), 3)
        self.assertEqual(tf.re.sub(r">[^<>]+<", "><", out.split("<p>")[0]),
                         tf.re.sub(r">[^<>]+<", "><", chunk.split("<p>")[0]))
        whole = [r for r in rig.requests if "<svg" in r[-1]["content"]]
        self.assertEqual(whole, [])                              # never sent as one piece
        self.assertIn("Die fünf Blöcke.", out)


class TestNameInAnotherSpellingIsNotAnInjection(unittest.TestCase):
    def site(self):
        return plain_site(no_translate=["Acme Tools", "OpenClaw"])

    def test_keyword_spelling_counts_as_the_name(self):
        src = "keywords:\n- widget acmetools\n\n<p>See example.org/AcmeTools/Widget.</p>"
        out = "keywords:\n- Widget Acme Tools\n\n<p>见 example.org/AcmeTools/Widget。</p>"
        self.assertEqual(tf.glossary_deltas(src, out, self.site())[0], [])

    def test_a_name_the_page_never_mentions_is_still_an_injection(self):
        src = "<p>The gateway restarts by itself.</p>"
        out = "<p>OpenClaw 会自行重启。</p>"
        self.assertEqual(tf.glossary_deltas(src, out, self.site())[0], ["OpenClaw (0 -> 1)"])


# -------------------------------------------------------------------- numbers
class TestNumbersAreCountedPerBlock(unittest.TestCase):
    ROWS = ("<table>\n<tr><td>Writing new programs</td><td>Sol 3.9 of 4 for $5.06 against Astra at $15.62</td></tr>\n"
            "<tr><td>Fixing bugs</td><td>Astra 4 of 4 at $15.62</td></tr>\n</table>")

    def test_a_value_dropped_from_one_row_is_not_saved_by_the_next_row(self):
        out = self.ROWS.replace("against Astra at $15.62", "against Astra")
        self.assertEqual(tf.number_deltas(self.ROWS, out, "zh"), ["15.62"])
        self.assertEqual(tf.number_deltas(self.ROWS, self.ROWS, "zh"), [])

    def test_folding_small_numbers_years_and_n_of_n_is_still_fine(self):
        for src, out in (("93/93 checks pass", "alle 93 Prüfungen bestanden"),
                         ("on 1 November 2026, after 31 October 2026", "am 1. November 2026, nach dem 31. Oktober"),
                         ("12 calls against 14; the 12 were enough", "12 Aufrufe gegen 14; sie reichten")):
            self.assertEqual(tf.number_deltas(f"<p>{src}</p>", f"<p>{out}</p>", "de"), [], src)

    def test_a_decimal_or_a_large_number_must_be_there_as_often_as_in_english(self):
        self.assertEqual(tf.number_deltas("<p>21.7 here and 21.7 there</p>",
                                          "<p>21,7 hier und dort</p>", "de"), ["21.7"])
        self.assertEqual(tf.number_deltas("<p>3,180 tests, then 3,180 more</p>",
                                          "<p>3.180 Tests, dann noch mehr</p>", "de"), ["3,180"])


class TestRepairWorksBelowTheBlock(_Run):
    def setUp(self):
        super().setUp()
        self.en = ("---\ntitle: \"T\"\n---\n\n" + f"<p>{FILLER}</p>\n\n<ul>\n"
                   "<li>first item with 750 g of flour</li>\n"
                   "<li>buy the full 1.25 kg of it</li>\n"
                   "<li>third item scored 67 of 100</li>\n</ul>\n")
        write(self.src_abs, self.en)
        write(self.sib_abs, fake_ja(self.en).replace("訳:", "HAND:").replace(" 1.25 kg", ""))
        self.cmd(tf.cmd_baseline, from_dirs=None, untracked_from=self.root, dry_run=False,
                 adopt_updated=False)

    def test_only_the_item_that_lost_the_number_is_sent(self):
        rc, out = self.cmd(tf.cmd_repair, hand=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sent(), ["<li>buy the full 1.25 kg of it</li>"])
        text = tf.read_text(self.sib_abs)
        self.assertIn("<li>HAND:first item with 750 g of flour</li>", text)     # untouched
        self.assertIn("<li>HAND:third item scored 67 of 100</li>", text)
        self.assertIn("<li>訳:buy the full 1.25 kg of it</li>", text)

    def test_a_dropped_table_value_is_found_and_only_its_row_redone(self):
        rows = TestNumbersAreCountedPerBlock.ROWS
        en = "---\ntitle: \"T\"\n---\n\n" + f"<p>{FILLER}</p>\n\n" + rows + "\n"
        write(self.src_abs, en)
        write(self.sib_abs, fake_ja(en).replace("against Astra at $15.62", "against Astra"))
        self.cmd(tf.cmd_accept, files=[self.rel])
        self.rigs.clear()
        rc, out = self.cmd(tf.cmd_repair, hand=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("Writing new programs", self.sent()[0])
        self.assertEqual(tf.read_text(self.sib_abs).count("15.62"), 2)


class TestAttentionLineAfterTheLastTry(_Run):
    def test_no_try_4_of_3(self):
        en = "---\ntitle: \"T\"\n---\n\n" + f"<p>{FILLER}</p>\n\n<p>refused 51 requests</p>\n"
        write(self.src_abs, en)
        write(self.sib_abs, fake_ja(en).replace("51", "many"))
        self.cmd(tf.cmd_accept, files=[self.rel])

        class Eater(FakeRig):
            def chat(self, messages, max_tokens, temperature):
                r = super().chat(messages, max_tokens, temperature)
                m = r["choices"][0]["message"]
                m["content"] = m["content"].replace("51", "many")
                return r
        self.rig_class(Eater)
        outs = [self.cmd(tf.cmd_repair, hand=False)[1] for _ in range(4)]
        self.assertIn("(try 1 of 3)", outs[0])
        self.assertIn("held for a person from now on", outs[3])
        self.assertNotIn("of 3)", outs[3])


class TestConfigShowsDevicesAsWritten(_Run):
    def test_one_card_prints_as_in_the_config_file(self):
        tf.Rig = self._rig                    # `config` asks the real class where the key is from
        for devices, shown in (([2], "devices = [2]"), ([2, 3], "devices = [2, 3]"),
                               ([[0, 1], 2], "devices = [[0, 1], 2]")):
            site = self.make_site(devices=devices)
            rc, out = self.cmd(tf.cmd_config, site=site)
            self.assertIn(shown, out)


# ------------------------------------------- a prefix only where the site builds
def fm_end(text):
    """Offset where the body of a page text starts."""
    return text.index("\n---\n", 3) + 5


class TestFrontmatterLinkPrefixNeedsABuiltAddress(_Run):
    """The copy of an article existed in Korean, but the site builds that
    article under its section (/ko/<section>/docs/<slug>/), not at
    /ko/projects/<slug>/. In a BODY the site generator re-points such a link;
    a link inside frontmatter text reaches the template as written.
    `repair --links` prefixed the frontmatter links of five About pages and
    the site's link check found five dead links."""

    INTRO = "[the engine](/projects/bar/)"

    def setUp(self):
        super().setUp()
        self.site = self.make_site(link_dirs=["projects"])
        self.en = ("---\ntitle: \"T\"\nintro: \"Run " + self.INTRO + " yourself.\"\n---\n\n"
                   + f"<p>{FILLER}</p>\n\n" + 'See [bar](/projects/bar/) and <a href="/projects/bar/">bar</a>.\n')
        write(self.src_abs, self.en)
        self.bar_copy = os.path.join(self.root, "content/projects/bar.ja.md")
        write(os.path.join(self.root, "content/projects/bar.md"), "---\ntitle: b\n---\n\n<p>b</p>\n")
        write(self.bar_copy, "---\ntitle: b\n---\n\n<p>b</p>\n")
        os.utime(self.bar_copy, (1000, 1000))
        # the built tree: the English address is built (after the copy was
        # written); the Japanese page is built somewhere else
        self.en_built = os.path.join(self.root, "projects/bar/index.html")
        write(self.en_built, "<html>redirect</html>")
        write(os.path.join(self.root, "ja/section/docs/bar/index.html"), "<html>bar</html>")
        os.utime(self.en_built, (2000, 2000))
        self.hand = fake_ja(self.en).replace("訳:", "HAND:")
        body = self.hand[fm_end(self.hand):]
        # what a correct copy looks like: body links follow the copy, the
        # frontmatter link stays at the address the site builds
        self.right = (self.hand[:fm_end(self.hand)]
                      + body.replace("/projects/bar/", "/ja/projects/bar/"))

    def prefixed_problems(self, text):
        return [p for p in tf.verify_structure(self.en, text, "ja", self.site) if "prefixed" in p]

    def relink(self, **kw):
        return self.cmd(tf.cmd_repair, links=True, hand=False, **kw)

    def test_a_run_leaves_the_frontmatter_link_at_the_address_that_exists(self):
        rc, out = self.cmd(tf.cmd_run, files=[self.rel])
        self.assertEqual(rc, 0, out)
        text = tf.read_text(self.sib_abs)
        self.assertIn(self.INTRO, text[:fm_end(text)])
        self.assertEqual(text[fm_end(text):].count("/ja/projects/bar/"), 2)

    def test_repair_links_proposes_nothing_for_it_and_verify_expects_nothing(self):
        write(self.sib_abs, self.right)
        rc, out = self.relink(dry_run=True)
        self.assertIn("relink: 0 file(s)", out)
        self.assertEqual(self.prefixed_problems(self.right), [])

    def test_a_prefix_already_written_there_is_named_and_taken_back(self):
        wrong = self.hand.replace("/projects/bar/", "/ja/projects/bar/")
        write(self.sib_abs, wrong)
        problems = self.prefixed_problems(wrong)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("the site builds no page at that address", problems[0])
        self.relink()
        self.assertEqual(tf.read_text(self.sib_abs), self.right)

    def test_a_redirect_the_site_builds_at_the_old_address_counts(self):
        write(self.sib_abs, self.hand)
        self.relink()
        self.assertEqual(tf.read_text(self.sib_abs), self.right)      # nothing built there
        write(os.path.join(self.root, "ja/projects/bar/index.html"), "<html>redirect</html>")
        self.relink()
        self.assertEqual(tf.read_text(self.sib_abs).count("/ja/projects/bar/"), 3)

    def test_a_copy_newer_than_the_last_build_is_taken_at_its_word(self):
        write(self.sib_abs, self.hand)
        self.relink()
        self.assertEqual(tf.read_text(self.sib_abs), self.right)      # built since, not there
        os.utime(self.bar_copy, (3000, 3000))          # translated after the last build
        self.relink()
        self.assertEqual(tf.read_text(self.sib_abs).count("/ja/projects/bar/"), 3)

    def test_built_root_can_be_another_folder(self):
        out_dir = os.path.join(self.root, "_public")
        write(os.path.join(out_dir, "projects/bar/index.html"), "<html>redirect</html>")
        os.utime(os.path.join(out_dir, "projects/bar/index.html"), (2000, 2000))
        write(os.path.join(self.root, "ja/projects/bar/index.html"), "<html>stale</html>")
        self.site = self.make_site(link_dirs=["projects"], built_root=out_dir)
        write(self.sib_abs, self.hand)
        self.relink()
        self.assertEqual(tf.read_text(self.sib_abs), self.right)      # not in THAT tree
        write(os.path.join(out_dir, "ja/projects/bar/index.html"), "<html>bar</html>")
        self.relink()
        self.assertEqual(tf.read_text(self.sib_abs).count("/ja/projects/bar/"), 3)


if __name__ == "__main__":
    unittest.main()
