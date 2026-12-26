import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

from deadflyers_v2 import bot


class FormattingTests(unittest.TestCase):
    def test_plain_text_is_escaped_without_interpreting_markup(self):
        self.assertEqual(bot.format_text("سلام نیم‌فاصله 🩶 <b> & >"),
                         "سلام نیم‌فاصله 🩶 &lt;b&gt; &amp; &gt;")

    def test_full_and_partial_bold(self):
        self.assertEqual(bot.format_text({"html": "<b>سلام دنیا 🪽</b>"}), "<b>سلام دنیا 🪽</b>")
        self.assertEqual(bot.format_text({"html": "شب، <b>آرام & روشن</b> < فردا"}),
                         "شب، <b>آرام &amp; روشن</b> &lt; فردا")
        self.assertEqual(bot.format_text({"html": "<b>الف &amp; ب</b>"}), "<b>الف &amp; ب</b>")
        self.assertEqual(bot.format_text({"html": "<b>A &not B</b>"}), "<b>A &amp;not B</b>")

    def test_invalid_markup_fails_before_sending(self):
        for value in ({"html": "<b>unfinished"}, {"html": "</b>oops"},
                      {"html": "<b><b>x</b></b>"}, {"html": "<b></b>"}, {"html": 42}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                bot.format_text(value)

    @patch("deadflyers_v2.bot.urllib.request.urlopen")
    def test_telegram_text_uses_html_mode(self, open_url):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"ok":true,"result":{"message_id":7}}'
        open_url.return_value = response
        self.assertEqual(bot.telegram_send("text", {"html": "سلام <b>دنیا</b> & تو"}, "dummy"), 7)
        fields = parse_qs(open_url.call_args.args[0].data.decode())
        self.assertEqual(fields["parse_mode"], ["HTML"])
        self.assertEqual(fields["text"], ["سلام <b>دنیا</b> &amp; تو"])

    def test_existing_plain_hashes_and_new_formatted_posts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "posts.json").write_text(json.dumps(["سلام", {"html": "<b>دنیا</b>"}],
                                                        ensure_ascii=False), encoding="utf-8")
            bot.write_json(root / "state.json", [0])
            _, post, _, _ = bot.select(root, "text", chooser=lambda items: items[0])
            self.assertEqual(post, {"html": "<b>دنیا</b>"})
            self.assertEqual(bot.post_key("سلام"), bot.digest("سلام".encode()))
            self.assertEqual(bot.post_key("سلام"), bot.post_key({"html": "<b>سلام</b>"}))

    def test_photo_caption_unchanged(self):
        self.assertEqual(bot.CAPTION, "🪽🩶")


if __name__ == "__main__":
    unittest.main()
