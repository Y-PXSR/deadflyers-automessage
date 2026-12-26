import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deadflyers_v2 import bot, delivery, run_workflow

UTC = timezone.utc
CRON = "30 23 * * *"
TARGET = datetime(2026, 12, 26, 23, 30, tzinfo=UTC)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "photos").mkdir()
        (self.root / "photos" / "a.jpg").write_bytes(b"a")
        (self.root / "photos" / "b.jpg").write_bytes(b"b")
        (self.root / "posts.json").write_text(json.dumps(["one", "two"]), encoding="utf-8")
        self.sent = []

    def send(self, kind, value, token):
        self.sent.append((kind, value))
        return len(self.sent)

    def claim(self, event="schedule", cron=CRON, kind="text", run="1", now=TARGET):
        return delivery.claim(self.root, event, cron, kind, run, now, chooser=lambda x: x[0])

    def deliver(self, slot, run="1", now=TARGET):
        return delivery.deliver(self.root, slot, run, "dummy", clock=lambda: now, sender=self.send)

    def test_all_five_slots_route_and_convert(self):
        tehran = timezone(timedelta(hours=3, minutes=30))
        expected = {"30 23 * * *": ("03:00", "text"), "30 7 * * *": ("11:00", "text"),
                    "30 14 * * *": ("18:00", "text"), "30 19 * * *": ("23:00", "text"),
                    "30 20 * * *": ("00:00", "photo")}
        for cron, (local, kind) in expected.items():
            minute, hour, *_ = cron.split()
            target = TARGET.replace(hour=int(hour), minute=int(minute))
            self.assertEqual(target.astimezone(tehran).strftime("%H:%M"), local)
            self.assertEqual(run_workflow.route("schedule", cron, "", ""), (kind, False))
            self.assertEqual(delivery.target_in_window(cron, target), target)

    def test_early_wait_and_late_skip(self):
        times = iter([TARGET - timedelta(seconds=64), TARGET - timedelta(seconds=64), TARGET])
        sleeps = []
        self.assertEqual(delivery.wait_for_slot(CRON, lambda: next(times), sleeps.append), TARGET)
        self.assertEqual(sleeps, [64])
        self.assertIsNone(delivery.wait_for_slot(CRON, lambda: TARGET + timedelta(seconds=121)))
        self.assertIsNone(self.claim(now=TARGET + timedelta(hours=4)))
        self.assertIsNone(self.claim(now=TARGET - timedelta(seconds=1)))
        self.assertFalse(delivery.ledger_path(self.root).exists())

    def test_observed_delayed_runs_are_skipped(self):
        # Publication timestamps from the three historical scheduled runs.
        cases = [
            ("30 19 * * *", "2026-12-25T23:29:20+00:00"),
            ("30 20 * * *", "2026-12-26T00:25:38+00:00"),
            ("30 23 * * *", "2026-12-26T03:13:05+00:00"),
        ]
        for cron, timestamp in cases:
            with self.subTest(cron=cron):
                now = datetime.fromisoformat(timestamp)
                self.assertIsNone(delivery.target_in_window(cron, now))
                self.assertIsNone(self.claim(cron=cron, now=now))
        self.assertFalse(delivery.ledger_path(self.root).exists())

    def test_tehran_date_rollover_matches_utc_slot(self):
        tehran = timezone(timedelta(hours=3, minutes=30))
        midnight = datetime(2026, 12, 26, 0, 0, tzinfo=tehran)
        expected = datetime(2026, 12, 25, 20, 30, tzinfo=UTC)
        self.assertEqual(delivery.target_in_window("30 20 * * *", midnight), expected)
        self.assertEqual(delivery.target_in_window("31 20 * * *", midnight), expected)
        self.assertIsNone(delivery.target_in_window("30 20 * * *", midnight.replace(tzinfo=None)))

    def test_duplicate_slot_and_rerun_never_claim_again(self):
        slot = self.claim()
        self.assertIsNone(self.claim(run="2"))
        self.assertEqual(self.deliver(slot), "sent")
        self.assertIsNone(self.claim(run="1"))
        self.assertIsNone(self.claim(run="3"))
        with self.assertRaises(ValueError):
            self.deliver(slot)
        self.assertEqual(len(self.sent), 1)

    def test_fallback_shares_primary_slot(self):
        primary = self.claim()
        self.assertIsNone(self.claim(cron="31 23 * * *", run="2", now=TARGET + timedelta(seconds=60)))
        self.assertEqual(self.deliver(primary), "sent")
        self.assertIsNone(self.claim(cron="31 23 * * *", run="3", now=TARGET + timedelta(seconds=60)))
        next_day = TARGET + timedelta(days=1, seconds=60)
        fallback = self.claim(cron="31 23 * * *", run="4", now=next_day)
        self.assertIsNotNone(fallback)
        self.assertEqual(self.deliver(fallback, run="4", now=next_day), "sent")
        self.assertEqual(len(self.sent), 2)

    def test_manual_preview_does_not_claim(self):
        output = self.root / "output"
        env = {"EVENT_NAME": "workflow_dispatch", "INPUT_KIND": "photo",
               "DRY_RUN": "true", "GITHUB_RUN_ID": "10", "GITHUB_OUTPUT": str(output)}
        with patch.dict(os.environ, env, clear=True), patch.object(run_workflow, "ROOT", self.root), \
                patch("sys.argv", ["run_workflow", "claim"]):
            run_workflow.main()
        self.assertIn("claimed=false", output.read_text(encoding="utf-8"))
        self.assertFalse(delivery.ledger_path(self.root).exists())
        self.assertFalse((bot.data_dir(self.root) / "history.json").exists())

    def test_expired_after_reservation_never_sends(self):
        slot = self.claim()
        self.assertEqual(self.deliver(slot, now=TARGET + timedelta(seconds=121)), "expired")
        self.assertFalse(self.sent)
        self.assertIsNone(self.claim(run="2"))

    def test_uncertain_send_keeps_reservation_and_blocks_content(self):
        slot = self.claim()
        def fail(*args):
            raise OSError("unknown result")
        with self.assertRaises(OSError):
            delivery.deliver(self.root, slot, "1", "dummy", clock=lambda: TARGET, sender=fail)
        self.assertIsNone(self.claim(run="2"))
        next_day = TARGET + timedelta(days=1)
        other = self.claim(run="3", now=next_day)
        self.assertEqual(self.deliver(other, run="3", now=next_day), "sent")
        self.assertEqual(self.sent[0][1], "two")

    def test_manual_is_separate_and_rerun_is_deduplicated(self):
        manual = self.claim(event="workflow_dispatch", cron="", kind="photo", run="10")
        self.assertEqual(manual, "manual:10")
        self.assertEqual(self.deliver(manual, run="10"), "sent")
        self.assertIsNone(self.claim(event="workflow_dispatch", cron="", kind="photo", run="10"))
        auto = self.claim(run="11")
        self.assertEqual(self.deliver(auto, run="11"), "sent")
        history = bot.read_list(bot.data_dir(self.root) / "history.json")
        self.assertEqual([r["source"] for r in history], ["workflow_dispatch", "schedule"])

    def test_unrelated_schedule_cannot_send_wrong_kind(self):
        slot = self.claim(cron="30 20 * * *", kind="text", now=TARGET.replace(hour=20))
        self.assertEqual(self.deliver(slot, now=TARGET.replace(hour=20)), "sent")
        self.assertEqual(self.sent[0][0], "photo")

    def test_cycle_and_existing_history_are_preserved(self):
        data = bot.data_dir(self.root)
        bot.write_json(data / "history.json", [{"legacy": True}])
        bot.write_json(data / "state.json", [])
        for i in range(3):
            now = TARGET + timedelta(days=i)
            slot = self.claim(run=str(i + 1), now=now)
            self.deliver(slot, run=str(i + 1), now=now)
        self.assertEqual([x[1] for x in self.sent], ["one", "two", "one"])
        self.assertEqual(bot.read_list(data / "history.json")[0], {"legacy": True})


if __name__ == "__main__":
    unittest.main()
