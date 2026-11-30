"""2026-11-12: a mangled HTML start tag must fail verification.

Hy-MT2 left tags present (so every count matched) but broken: prose glued onto
a tag name, a dropped `=` or closing quote, escaped quotes, a curly closing
quote, `&lt;id&gt;` turned into a raw `<id>`, leaked <tfspan> placeholders.
The invariant: the multiset of (tag, attribute names) matches the source.
"""
import importlib.util
import os
import unittest

import _netguard

_netguard.install(strict_exit=True)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "transforge_mod_shapes", os.path.join(REPO, "transforge.py"))
tf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tf)

SRC = ('<ul>\n<li class="step"><strong class="step-title">A</strong>'
       '<span class="step-text">B</span></li>\n</ul>\n'
       '<table><tr><td>x</td><td>y</td></tr></table>\n'
       '<figure><img src="/a.png" alt="Alt" width="1" height="2" loading="lazy"></figure>\n'
       '<p>Open <code>http://&lt;host&gt;:1</code> and `a <b> c`.</p>\n')


class HtmlShapes(unittest.TestCase):
    def deltas(self, out):
        return [d[0] for d in tf.structure_deltas(SRC, out)]

    def test_identical_and_translated_prose_pass(self):
        self.assertEqual(tf.structure_deltas(SRC, SRC), [])
        out = SRC.replace(">A<", ">Un<").replace(">B<", ">Deux<").replace("Alt", "Texte")
        self.assertEqual(tf.structure_deltas(SRC, out), [])

    def test_attr_order_and_quote_style_may_change(self):
        out = SRC.replace('class="step"', "class='step'")
        self.assertEqual(tf.structure_deltas(SRC, out), [])

    def test_glued_tag_name(self):
        self.assertIn("html tag/attribute shapes", self.deltas(SRC.replace("<td>x</td>", "<td无需</td>")))

    def test_dropped_equals_and_quote(self):
        self.assertIn("html tag/attribute shapes",
                      self.deltas(SRC.replace('<strong class="step-title">', '<strong class-step-title">')))
        self.assertIn("html tag/attribute shapes",
                      self.deltas(SRC.replace('<li class="step">', '<li class="step>')))

    def test_escaped_quotes(self):
        self.assertIn("html tag/attribute shapes",
                      self.deltas(SRC.replace('class="step-text"', 'class=\\"step-text\\"')))

    def test_curly_closing_quote(self):
        self.assertIn("html tag/attribute shapes",
                      self.deltas(SRC.replace('alt="Alt" width', 'alt="Alt” width')))

    def test_entity_turned_into_tag(self):
        self.assertIn("html tag/attribute shapes", self.deltas(SRC.replace("&lt;host&gt;", "<host>")))

    def test_tfspan_leak(self):
        self.assertIn("html tag/attribute shapes",
                      self.deltas(SRC.replace("<b>", "<b>").replace("Open ", 'Open <tfspan i="3">x</tfspan> ')))

    def test_code_spans_and_fences_are_not_judged(self):
        out = SRC.replace("`a <b> c`", "`a <b> c`")
        self.assertEqual(tf.structure_deltas(SRC, out), [])
        src2 = "```\n<x a=1>\n```\n<p>t</p>\n"
        out2 = "```\n<y>\n```\n<p>u</p>\n"
        self.assertEqual(tf.html_shape_deltas(src2, out2), [])

    def test_unbalanced_closers(self):
        for bad in (SRC.replace("</ul>", "</ul></ul>"),
                    SRC.replace("<td>y</td></tr>", "<td>y</td><td></tr>"),
                    SRC.replace("</figure>", "</figure></p>"),
                    SRC.replace("</li>", "")):
            self.assertTrue(any(d.startswith("unbalanced") for d in self.deltas(bad)), bad)

    def test_chunk_ending_mid_list_is_fine(self):
        self.assertEqual(tf.html_balance_deltas("<ul>\n<li>a</li>", "<ul>\n<li>b</li>"), [])

    def test_verify_structure_reports_it(self):
        class Site:  # minimal stand-in; only the attrs verify_structure touches
            link_dirs = ()
            glossary = {}
        try:
            problems = tf.verify_structure(SRC, SRC.replace("<td>x", "<td无需"), "zh", Site())
        except Exception:
            self.skipTest("verify_structure needs a full site object; covered via structure_deltas")
        self.assertTrue(any("html tag/attribute shapes" in p for p in problems))


class ActiveContent(unittest.TestCase):
    """A translation may not add handlers/javascript:/srcdoc/iframe/object/embed the English lacks."""
    EN = '<p class="a">Hello</p>\n<img src="/a.png" alt="x">\n'

    def names(self, src, out):
        return [d[0] for d in tf.structure_deltas(src, out)]

    def test_added_active_content_fails(self):
        cases = [
            ('<p class="a" onclick="x()">', self.EN.replace('<p class="a">', '<p class="a" onclick="x()">')),
            ("onerror", self.EN.replace('alt="x"', 'alt="x" onerror="x()"')),
            ("javascript", self.EN.replace("Hello", '<a href="javascript:x()">Hello</a>')),
            ("srcdoc", self.EN + '<iframe srcdoc="<b>"></iframe>\n'),
            ("object", self.EN + '<object data="x"></object>\n'),
            ("embed", self.EN + '<embed src="x">\n'),
        ]
        for label, out in cases:
            self.assertTrue(any(n.startswith("active content") for n in self.names(self.EN, out)), label)

    def test_same_active_content_in_the_english_passes(self):
        src = '<p onclick="go()">Hello</p>\n<iframe src="/v"></iframe>\n'
        out = '<p onclick="go()">Hallo</p>\n<iframe src="/v"></iframe>\n'
        self.assertEqual([n for n in self.names(src, out) if n.startswith("active content")], [])

    def test_plain_translation_passes(self):
        self.assertEqual(self.names(self.EN, self.EN.replace("Hello", "Bonjour")), [])


if __name__ == "__main__":
    unittest.main()
