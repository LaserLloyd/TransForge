"""Language table, name resolution and per-language echo/script guards.

Run from the repo root:  python3 -m unittest discover -s tests
"""
import importlib.util
import os
import sys
import unittest

import _netguard

_netguard.install(strict_exit=True)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "transforge_langs_mod", os.path.join(REPO, "transforge.py"))
tf = importlib.util.module_from_spec(_spec)
sys.modules["transforge_langs_mod"] = tf
_spec.loader.exec_module(tf)

ALL = ["ja", "zh", "es", "pt", "ar", "fr", "de", "ko", "ru", "id", "vi", "tr"]

EN = ("The board lists every model that was tested and the score it earned. "
      "Open the settings page to change the suite and read the notes below.")
EN_SHORT = "Open the board"

# (lang, a real translation of EN, a short real translation of EN_SHORT)
GOOD = {
    "ja": ("ボードには、テストされた各モデルと獲得したスコアが並んでいます。下の設定ページを開いてください。", "ボードを開く"),
    "zh": ("榜单列出了每个被测试的模型及其得分。请打开设置页面并阅读下面的说明。", "打开榜单"),
    "ar": ("تعرض اللوحة كل نموذج تم اختباره والنتيجة التي حصل عليها. افتح صفحة الإعدادات لقراءة الملاحظات.", "افتح اللوحة"),
    "ko": ("순위표에는 테스트한 모든 모델과 점수가 나와 있습니다. 설정 페이지를 열어 아래 메모를 읽어 보세요.", "순위표 열기"),
    "ru": ("В таблице перечислены все проверенные модели и их баллы. Откройте страницу настроек и прочитайте заметки ниже.", "Открыть таблицу"),
    "vi": ("Bảng liệt kê mọi mô hình đã được kiểm tra và điểm số của chúng. Hãy mở trang cài đặt để đọc ghi chú bên dưới.", "Mở bảng"),
    "id": ("Papan ini mencantumkan setiap model yang diuji dan skor yang diperoleh. Buka halaman pengaturan untuk membaca catatan di bawah.", "Buka papan"),
    "tr": ("Tabloda test edilen her model ve aldığı puan listelenir. Aşağıdaki notları okumak için ayarlar sayfasını açın.", "Tabloyu aç"),
}
NEEDS_GUARD = ["ja", "zh", "ar", "ko", "ru", "vi", "id", "tr"]
LATIN_GUARDED = ["vi", "id", "tr"]


def make_site(**kw):
    return tf.SiteConfig("t", {}, kw)


class LanguageTable(unittest.TestCase):
    def test_every_language_has_a_name_without_config(self):
        site = make_site(languages=ALL)
        for lang in ALL:
            with self.subTest(lang=lang):
                self.assertNotEqual(site.lang_name(lang), lang)

    def test_new_language_names(self):
        site = make_site(languages=ALL)
        self.assertEqual(
            [site.lang_name(x) for x in ("ko", "ru", "id", "vi", "tr")],
            ["Korean", "Russian", "Indonesian", "Vietnamese", "Turkish"])

    def test_config_name_overrides_table(self):
        site = make_site(languages=["zh"], lang_names={"zh": "Traditional Chinese"})
        self.assertEqual(site.lang_name("zh"), "Traditional Chinese")

    def test_listed_language_without_a_name_is_a_config_error(self):
        with self.assertRaises(SystemExit):
            make_site(languages=["ja", "xx"])

    def test_config_can_name_a_language_the_table_lacks(self):
        site = make_site(languages=["xx"], lang_names={"xx": "Xish"})
        self.assertEqual(site.lang_name("xx"), "Xish")

    def test_existing_seven_names_unchanged(self):
        site = make_site(languages=ALL[:7])
        self.assertEqual(
            [site.lang_name(x) for x in ALL[:7]],
            ["Japanese", "Simplified Chinese", "Spanish", "Portuguese",
             "Arabic", "French", "German"])


class ScriptGuards(unittest.TestCase):
    def test_real_translation_passes_string_check(self):
        for lang in NEEDS_GUARD:
            with self.subTest(lang=lang):
                self.assertEqual(tf.string_problems(EN, GOOD[lang][0], lang), [])

    def test_short_real_translation_passes_string_check(self):
        for lang in NEEDS_GUARD:
            with self.subTest(lang=lang):
                self.assertEqual(tf.string_problems(EN_SHORT, GOOD[lang][1], lang), [])

    def test_english_echo_fails_string_check(self):
        for lang in NEEDS_GUARD:
            with self.subTest(lang=lang):
                probs = tf.string_problems(EN, EN, lang)
                self.assertTrue(any("echoed" in p for p in probs), probs)

    def test_latin_guards_skip_short_strings(self):
        # a short string may translate to a cognate with no stop word
        for lang in ("id", "tr"):
            with self.subTest(lang=lang):
                self.assertEqual(tf.string_problems("Total", "Total", lang), [])

    def test_existing_seven_still_guarded_and_es_fr_de_pt_untouched(self):
        for lang in ("es", "fr", "de", "pt"):
            with self.subTest(lang=lang):
                self.assertEqual(tf.string_problems(EN, EN, lang), [])
        self.assertTrue(tf.string_problems(EN, EN, "ja"))

    def test_guard_table_covers_new_languages(self):
        self.assertIn("ru", tf.SCRIPT_CHECKS)
        self.assertIn("ko", tf.SCRIPT_CHECKS)
        for lang in LATIN_GUARDED:
            self.assertIn(lang, tf.ECHO_GUARDS)


class PageGuard(unittest.TestCase):
    SRC = "---\ntitle: Hello\n---\n\n" + (EN + "\n\n") * 4
    SITE = make_site(languages=ALL, link_dirs=[])

    def _page(self, text):
        return "---\ntitle: X\n---\n\n" + (text + "\n\n") * 4

    def test_page_echo_flagged_for_each_guarded_language(self):
        for lang in NEEDS_GUARD:
            with self.subTest(lang=lang):
                probs = tf.verify_structure(self.SRC, self._page(EN), lang, self.SITE)
                self.assertTrue(any("echoed" in p for p in probs), probs)

    def test_page_translation_not_flagged(self):
        for lang in NEEDS_GUARD:
            with self.subTest(lang=lang):
                probs = tf.verify_structure(self.SRC, self._page(GOOD[lang][0]), lang, self.SITE)
                self.assertFalse(any("echoed" in p for p in probs), probs)


if __name__ == "__main__":
    unittest.main()
