import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock
import urllib.parse

from deadflyers_v2 import bot, run_workflow


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = bot.data_dir(self.root)
        (self.root / "photos").mkdir()
        (self.root / "posts.json").write_text(json.dumps(["one", "two", "one"]), encoding="utf-8")
        (self.root / "photos" / "a.jpg").write_bytes(b"photo a")
        (self.root / "photos" / "b.png").write_bytes(b"photo b")
        (self.root / "photos" / ".gitkeep").touch()

    def send(self, kind, value, token):
        return 42

    def publish(self, kind, **kwargs):
        return bot.publish(self.root, kind, sender=self.send, chooser=lambda x: x[0], **kwargs)

    def test_text_cycle_and_history(self):
        records = [self.publish("text") for _ in range(3)]
        self.assertEqual([r["text"] for r in records], ["one", "two", "one"])
        self.assertEqual(len(bot.read_list(self.data / "history.json")), 3)
        self.assertEqual(len(bot.read_list(self.data / "state.json")), 1)
        self.assertEqual(records[0]["message_id"], 42)

    def test_photo_cycle_independent(self):
        self.publish("text")
        records = [self.publish("photo") for _ in range(3)]
        self.assertEqual([r["filename"] for r in records], ["a.jpg", "b.png", "a.jpg"])
        self.assertEqual(len(bot.read_list(self.data / "state.json")), 1)
        self.assertEqual(len(bot.read_list(self.data / "history.json")), 4)

    def test_legacy_state(self):
        bot.write_json(self.root / "state.json", [0])
        bot.write_json(self.root / "photo_state.json", ["a.jpg"])
        self.assertEqual(self.publish("text")["text"], "two")
        self.assertEqual(self.publish("photo")["filename"], "b.png")

    def test_dry_run_and_failure_do_not_change_state(self):
        result = self.publish("text", dry_run=True)
        self.assertTrue(result["dry_run"])
        def fail(*args):
            raise RuntimeError("failed")
        with self.assertRaises(RuntimeError):
            bot.publish(self.root, "photo", sender=fail)
        self.assertFalse((self.data / "history.json").exists())
        self.assertFalse((self.data / "photo_state.json").exists())
        self.assertFalse((self.data / "state.json").exists())

    def test_reordering_and_new_content(self):
        self.publish("text")
        (self.root / "posts.json").write_text(json.dumps(["two", "one", "three"]), encoding="utf-8")
        self.assertEqual(self.publish("text")["text"], "two")
        self.assertEqual(self.publish("text")["text"], "three")

    def test_empty_and_invalid_sources(self):
        (self.root / "posts.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.publish("text")
        (self.root / "posts.json").write_text('["", 4]', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.publish("text")

    @patch("deadflyers_v2.bot.urllib.request.urlopen")
    def test_text_request(self, open_url):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"ok":true,"result":{"message_id":7}}'
        open_url.return_value = response
        self.assertEqual(bot.telegram_send("text", "hello", "dummy"), 7)
        request = open_url.call_args.args[0]
        self.assertEqual(urllib.parse.parse_qs(request.data.decode())["chat_id"], ["@deadflyers"])
        self.assertTrue(request.full_url.endswith("/sendMessage"))

    @patch("deadflyers_v2.bot.urllib.request.urlopen")
    def test_photo_request(self, open_url):
        from email import policy
        from email.parser import BytesParser

        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"ok":true,"result":{"message_id":8}}'
        open_url.return_value = response
        self.assertEqual(bot.telegram_send("photo", self.root / "photos" / "a.jpg", "dummy"), 8)
        request = open_url.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/sendPhoto"))
        header = f"Content-Type: {request.get_header('Content-type')}\r\n\r\n".encode()
        message = BytesParser(policy=policy.default).parsebytes(header + request.data)
        fields = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                  for part in message.iter_parts()}
        self.assertEqual(set(fields), {"chat_id", "caption", "show_caption_above_media", "photo"})
        self.assertEqual(fields["caption"].decode("utf-8"), "🪽🩶")
        self.assertEqual(fields["show_caption_above_media"], b"true")
        self.assertEqual(fields["photo"], b"photo a")

    @patch("deadflyers_v2.bot.urllib.request.urlopen", side_effect=OSError("dummy"))
    def test_request_failure_does_not_expose_token(self, _):
        with self.assertRaises(RuntimeError) as error:
            bot.telegram_send("text", "hello", "dummy")
        self.assertNotIn("dummy", str(error.exception))

    def test_existing_files_are_preserved(self):
        bot.write_json(self.root / "state.json", [0])
        bot.write_json(self.root / "photo_state.json", ["a.jpg"])
        bot.write_json(self.root / "history.json", [{"legacy": True}])
        originals = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.publish("text")
        self.publish("photo")
        self.assertTrue(all(path.read_bytes() == data for path, data in originals.items()))
        self.assertEqual(bot.read_list(self.data / "history.json")[0], {"legacy": True})

    def test_duplicate_photo_legacy_name(self):
        (self.root / "photos" / "z.jpg").write_bytes(b"photo a")
        bot.write_json(self.root / "photo_state.json", ["z.jpg"])
        self.assertEqual(self.publish("photo")["filename"], "b.png")

    def test_workflow_schedule(self):
        workflow = (bot.ROOT / ".github" / "workflows" / "deadflyers-v2.yml").read_text(encoding="utf-8")
        import re
        crons = re.findall(r'cron: "([^"]+)"', workflow)
        self.assertCountEqual(crons, [f"30 {hour} * * *" for hour in (23, 7, 14, 19, 20)]
                              + [run_workflow.delivery.RECOVERY])
        self.assertCountEqual([c for c in crons if c != run_workflow.delivery.RECOVERY],
                              run_workflow.SCHEDULES)
        self.assertEqual(run_workflow.route("schedule", "30 20 * * *", "", ""), ("photo", False))
        for cron in run_workflow.SCHEDULES:
            kind = "photo" if cron.split()[1] == "20" else "text"
            self.assertEqual(run_workflow.route("schedule", cron, "", ""), (kind, False))
        self.assertEqual(run_workflow.route("schedule", run_workflow.delivery.RECOVERY, "", ""),
                         (None, False))

    def test_manual_routing(self):
        self.assertEqual(run_workflow.route("workflow_dispatch", "", "photo", "true"), ("photo", True))
        self.assertEqual(run_workflow.route("workflow_dispatch", "", "text", "false"), ("text", False))
        with self.assertRaises(ValueError):
            run_workflow.route("schedule", "unknown", "", "")
        with self.assertRaises(ValueError):
            run_workflow.route("push", "", "text", "false")


if __name__ == "__main__":
    unittest.main()
