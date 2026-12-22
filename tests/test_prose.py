"""What a reader meets between the tags: English left behind, a paragraph cut
off or emptied, a model in a loop, the model talking about its work."""
import unittest

from test_english_leads import tf

EN = ("<p>This is the first paragraph about the machine and what it does when you run "
      "the whole test for a night with all of the cards that are in it.</p>\n"
      "<p>The second paragraph is here to say that there are limits which you should "
      "know about before you trust the numbers that it gives you.</p>\n"
      "<ul>\n<li>It is fast when the context is small and the batch is large enough "
      "for the card that you have.</li>\n</ul>\n"
      "<p><strong>Prompt:</strong><br><em>A stylized logo featuring a bear, designed "
      "in the geometric style that you know from the posters.</em></p>\n")

GOOD = {
    "de": ["Dies ist der erste Absatz über die Maschine und was sie tut, wenn man den ganzen Test eine Nacht lang mit allen Karten laufen lässt.",
           "Der zweite Absatz sagt, dass es Grenzen gibt, die man kennen sollte, bevor man den Zahlen traut, die er liefert.",
           "Es ist schnell, wenn der Kontext klein und der Stapel groß genug für die Karte ist."],
    "ja": ["これは最初の段落です。すべてのカードを使って一晩テストを実行すると、マシンが何をするかを説明します。",
           "二番目の段落は、数値を信じる前に知っておくべき制限があることを伝えるためのものです。",
           "コンテキストが小さく、カードに対してバッチが十分に大きい場合は高速です。"],
    "ar": ["هذه هي الفقرة الأولى عن الجهاز وما يفعله عندما تشغل الاختبار كله طوال الليل بكل البطاقات.",
           "تقول الفقرة الثانية إن هناك حدودا ينبغي أن تعرفها قبل أن تثق بالأرقام التي يعطيها.",
           "إنه سريع عندما يكون السياق صغيرا والدفعة كبيرة بما يكفي للبطاقة."],
}


def copy_of(t):
    return (f"<p>{t[0]}</p>\n<p>{t[1]}</p>\n<ul>\n<li>{t[2]}</li>\n</ul>\n"
            "<p><strong>Prompt:</strong><br><em>A stylized logo featuring a bear, designed "
            "in the geometric style that you know from the posters.</em></p>\n")


class TestProse(unittest.TestCase):
    def check(self, mutate, words):
        for lang, t in GOOD.items():
            with self.subTest(lang):
                out = mutate(copy_of(t), t)
                self.assertIn(words, "; ".join(tf.prose_problems(EN, out)), out)

    def test_a_faithful_copy_with_an_english_prompt_is_clean(self):
        for lang, t in GOOD.items():
            self.assertEqual(tf.prose_problems(EN, copy_of(t)), [], lang)

    def test_a_paragraph_left_in_english(self):
        self.check(lambda o, t: o.replace(t[1], "The second paragraph is here to say that "
                   "there are limits which you should know about before you trust the "
                   "numbers that it gives you."), "left in English")

    def test_a_cut_off_paragraph(self):
        self.check(lambda o, t: o.replace(t[1], t[1][:8]), "cut off")

    def test_an_emptied_paragraph(self):
        self.check(lambda o, t: o.replace(t[0], ""), "came back empty")

    def test_a_loop(self):
        self.check(lambda o, t: o.replace(t[1], " ".join([t[1]] * 6)), "repeated itself")
        self.check(lambda o, t: o.replace(t[1], t[1] + (" " + t[1][:14]) * 30), "repeated itself")

    def test_commentary_about_the_translation(self):
        self.check(lambda o, t: "Here is the translation:\n\n" + o, "commentary")
        self.check(lambda o, t: o.replace(t[0], "Here is the translation: " + t[0]), "commentary")
        self.check(lambda o, t: o + "\nNote: I have kept the HTML tags.\n", "commentary")

    def test_table_rules_and_number_rows_are_not_loops(self):
        table = "| model | score |\n|---|---|\n" + "| 10 | 10 |\n" * 8 + "=" * 80
        self.assertEqual(tf.prose_problems(table, table), [])

    def test_the_page_gate_and_the_string_gate_use_them(self):
        site = tf.SiteConfig("t", {}, {})
        out = copy_of(GOOD["de"]).replace(GOOD["de"][0], "")
        self.assertIn("came back empty", "; ".join(tf.verify_structure(EN, out, "de", site)))
        self.assertIn("came back empty", "; ".join(
            tf.verify_new_parts([(EN, out)], [], EN, "de", site)))
        self.assertIn("commentary", "; ".join(
            tf.string_problems("Score table", "Here is the translation: Tabelle", "de")))


if __name__ == "__main__":
    unittest.main()
