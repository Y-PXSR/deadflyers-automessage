import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import tempfile
import unittest

from deadflyers_v2 import bot, delivery, run_workflow

UTC = timezone.utc
START = datetime(2026, 12, 26, 7, 30, tzinfo=UTC)
LATE = datetime(2026, 12, 26, 15, 12, tzinfo=UTC)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "photos").mkdir()
        (self.root / "photos" / "a.jpg").write_bytes(b"a")
        (self.root / "photos" / "b.jpg").write_bytes(b"b")
        (self.root / "posts.json").write_text(json.dumps(["one", "two", "three"]), encoding="utf-8")
        bot.write_json(self.root / "deadflyers_v2" / "schedule_start.json",
                       {"start_at": START.isoformat()})
        self.sent = []

    def claim(self, now=LATE, run="1", event="schedule", cron="30 7 * * *", kind="text"):
        return delivery.claim(self.root, event, cron, kind, run, now, chooser=lambda items: items[0])

    def send(self, kind, value, token):
        self.sent.append((kind, value))
        return len(self.sent)

    def finish(self, slot, now=LATE, run="1"):
        delivery.arm(self.root, slot, run, now)
        return delivery.deliver(self.root, slot, run, "dummy", clock=lambda: now, sender=self.send)

    def test_tehran_slots_and_midnight_rollover(self):
        bot.write_json(self.root / "deadflyers_v2" / "schedule_start.json",
                       {"start_at": "2026-12-25T20:30:00+00:00"})
        end = datetime(2026, 12, 26, 23, 59, tzinfo=UTC)
        slots = delivery.due_slots(self.root, end)
        self.assertEqual([(t.astimezone(delivery.TEHRAN).strftime("%Y-%m-%d %H:%M"), k)
                          for t, k in slots],
                         [("2026-12-26 00:00", "photo"), ("2026-12-26 03:00", "text"),
                          ("2026-12-26 11:00", "text"), ("2026-12-26 18:00", "text"),
                          ("2026-12-26 23:00", "text"), ("2026-12-27 00:00", "photo"),
                          ("2026-12-27 03:00", "text")])
        self.assertEqual(slots[0][0], datetime(2026, 12, 25, 20, 30, tzinfo=UTC))
        with self.assertRaises(ValueError):
            delivery.due_slots(self.root, end.replace(tzinfo=None))

    def test_late_run_recovers_oldest_then_paces_backlog(self):
        slot = self.claim()
        self.assertEqual(slot, delivery.slot_id(START))
        self.assertEqual(self.finish(slot), "sent")
        self.assertIsNone(self.claim(now=LATE + timedelta(minutes=14), run="2"))
        later = LATE + timedelta(minutes=15)
        second = self.claim(now=later, run="2", cron=delivery.RECOVERY)
        self.assertEqual(second, delivery.slot_id(datetime(2026, 12, 26, 14, 30, tzinfo=UTC)))
        self.assertEqual(self.finish(second, later, "2"), "sent")
        self.assertEqual([x[1] for x in self.sent], ["one", "two"])

    def test_duplicate_run_and_ready_adoption(self):
        slot = self.claim()
        self.assertEqual(self.claim(run="2"), slot)
        with self.assertRaises(ValueError):
            delivery.arm(self.root, slot, "1", LATE)
        self.finish(slot, run="2")
        next_slot = self.claim(now=LATE + timedelta(minutes=15), run="3")
        self.assertNotEqual(next_slot, slot)
        self.assertEqual(len(self.sent), 1)

    def test_uncertain_send_blocks_retries_and_history_is_preserved(self):
        bot.write_json(bot.data_dir(self.root) / "history.json",
                       [{"published_at": "2026-12-25T10:00:00+00:00", "legacy": True}])
        slot = self.claim()
        delivery.arm(self.root, slot, "1", LATE)
        def fail(*args):
            raise OSError("unknown result")
        with self.assertRaises(OSError):
            delivery.deliver(self.root, slot, "1", "dummy", sender=fail)
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            self.claim(run="2")
        self.assertTrue(delivery.history(self.root)[0]["legacy"])

    def test_unarmed_manual_is_not_sent_by_recovery(self):
        manual = self.claim(event="workflow_dispatch", kind="photo", run="10")
        scheduled = self.claim(run="11")
        self.assertNotEqual(manual, scheduled)
        ledger = bot.read_list(delivery.ledger_path(self.root))
        self.assertEqual(ledger[0]["status"], "abandoned")
        with self.assertRaises(ValueError):
            delivery.arm(self.root, manual, "10", LATE)

    def test_manual_send_and_preview_do_not_consume_scheduled_slot(self):
        manual = self.claim(event="workflow_dispatch", kind="photo", run="10")
        self.finish(manual, run="10")
        self.assertIsNone(self.claim(now=LATE + timedelta(minutes=1), run="11"))
        slot = self.claim(now=LATE + timedelta(minutes=15), run="12")
        self.assertEqual(slot, delivery.slot_id(START))
        self.assertEqual(delivery.history(self.root)[0]["source"], "workflow_dispatch")

    def test_history_slot_prevents_duplicate_without_ledger(self):
        bot.write_json(bot.data_dir(self.root) / "history.json",
                       [{"slot": delivery.slot_id(START), "published_at": START.isoformat()}])
        slot = self.claim()
        self.assertNotEqual(slot, delivery.slot_id(START))

    def test_prior_days_are_recovered_in_order(self):
        late = LATE + timedelta(days=1)
        slot = self.claim(now=late)
        self.assertEqual(slot, delivery.slot_id(START))
        self.finish(slot, now=late)
        next_slot = self.claim(now=late + timedelta(minutes=15), run="2")
        self.assertEqual(next_slot, delivery.slot_id(datetime(2026, 12, 26, 14, 30, tzinfo=UTC)))

    def test_claim_cannot_send_without_durable_arm(self):
        slot = self.claim()
        with self.assertRaises(ValueError):
            delivery.deliver(self.root, slot, "1", "dummy", sender=self.send)
        self.assertFalse(self.sent)

    def test_concurrent_git_claims_cannot_both_push(self):
        def git(*args, check=True):
            result = subprocess.run(["git", *map(str, args)], capture_output=True, text=True)
            if check and result.returncode:
                self.fail(result.stderr)
            return result
        bare = self.root / "remote.git"
        git("init", "--bare", bare)
        git("-C", self.root, "init", "-b", "main")
        git("-C", self.root, "add", "posts.json", "photos", "deadflyers_v2")
        ident = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        git("-C", self.root, *ident, "commit", "-m", "baseline")
        git("-C", self.root, "remote", "add", "origin", bare)
        git("-C", self.root, "push", "origin", "main")
        git("--git-dir", bare, "symbolic-ref", "HEAD", "refs/heads/main")
        a, b = self.root / "a", self.root / "b"
        git("clone", bare, a)
        git("clone", bare, b)
        for root, run in ((a, "1"), (b, "2")):
            delivery.claim(root, "schedule", "30 7 * * *", None, run, LATE, chooser=lambda x: x[0])
            git("-C", root, "add", "deadflyers_v2/data/deliveries.json")
            git("-C", root, *ident, "commit", "-m", "claim")
        git("-C", a, "push", "origin", "main")
        rejected = git("-C", b, "push", "origin", "main", check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(git("--git-dir", bare, "rev-list", "--count", "main").stdout.strip(), "2")


if __name__ == "__main__":
    unittest.main()
