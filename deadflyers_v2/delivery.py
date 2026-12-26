"""A durable, ordered Tehran-slot queue for GitHub Actions."""
from datetime import datetime, time, timedelta, timezone
import json
import time as time_module
from zoneinfo import ZoneInfo

from . import bot

UTC = timezone.utc
TEHRAN = ZoneInfo("Asia/Tehran")
SCHEDULES = {
    "30 23 * * *": "text",
    "30 7 * * *": "text",
    "30 14 * * *": "text",
    "30 19 * * *": "text",
    "30 20 * * *": "photo",
}
RECOVERY = "7,37 * * * *"
LOCAL_SLOTS = ((0, 0, "photo"), (3, 0, "text"), (11, 0, "text"),
               (18, 0, "text"), (23, 0, "text"))
MIN_GAP = timedelta(minutes=15)
EARLY_WAIT = timedelta(minutes=10)


def utc_now():
    return datetime.now(UTC)


def aware(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    return value.astimezone(UTC)


def ledger_path(root):
    return bot.data_dir(root) / "deliveries.json"


def history(root):
    path = bot.data_dir(root) / "history.json"
    return bot.read_list(path if path.exists() else root / "history.json")


def slot_id(target):
    return "schedule:" + aware(target).isoformat()


def due_slots(root, now):
    """Enumerate all due local dates, including dates missed by Actions."""
    now = aware(now)
    config = root / "deadflyers_v2" / "schedule_start.json"
    start = aware(datetime.fromisoformat(json.loads(config.read_text(encoding="utf-8"))["start_at"]))
    day, last = start.astimezone(TEHRAN).date(), now.astimezone(TEHRAN).date()
    result = []
    while day <= last:
        for hour, minute, kind in LOCAL_SLOTS:
            target = datetime.combine(day, time(hour, minute), TEHRAN).astimezone(UTC)
            if start <= target <= now:
                result.append((target, kind))
        day += timedelta(days=1)
    return result


def wait_for_primary(schedule, clock=utc_now, sleep=time_module.sleep):
    """Wait only for a slightly early primary trigger; never invent future slots."""
    if schedule not in SCHEDULES:
        return
    minute, hour, *_ = schedule.split()
    now = aware(clock())
    target = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    remaining = target - now
    if timedelta(0) < remaining <= EARLY_WAIT:
        sleep(remaining.total_seconds())


def pacing_allowed(records, now):
    if not records:
        return True
    latest = max(aware(datetime.fromisoformat(r["published_at"])) for r in records)
    return aware(now) - latest >= MIN_GAP


def claim(root, event, schedule, kind, run_id, now, chooser=None):
    """Claim the oldest due slot. Push this state before arming or sending."""
    now = aware(now)
    if not run_id:
        raise ValueError("A workflow run ID is required")
    if event == "schedule" and schedule not in {*SCHEDULES, RECOVERY}:
        raise ValueError("Unknown schedule")
    if event != "schedule" and not (event == "workflow_dispatch" and kind in ("text", "photo")):
        raise ValueError("Unsupported publication event")
    ledger = bot.read_list(ledger_path(root))
    if any(e["status"] in ("sending", "reserved") for e in ledger):
        raise ValueError("Unresolved delivery: reconcile with Telegram before continuing")
    ready = [e for e in ledger if e["status"] == "ready"]
    if len(ready) > 1:
        raise ValueError("Multiple ready reservations")
    records = history(root)
    if event == "schedule" and not pacing_allowed(records, now):
        return None
    if ready:
        entry = ready[0]
        if entry["target"] and event == "schedule":
            entry["run_id"] = str(run_id)
        elif not entry["target"] and entry["run_id"] == str(run_id) and event == "workflow_dispatch":
            pass
        elif not entry["target"] and event == "schedule":
            entry["status"] = "abandoned"  # Never armed, so no send was attempted.
            entry = None
        else:
            raise ValueError("Another publication is waiting in the queue")
        if entry:
            bot.write_json(ledger_path(root), ledger)
            return entry["slot"]

    if event == "schedule":
        finished = {e["slot"] for e in ledger if e["status"] == "sent"}
        finished.update(r["slot"] for r in records if r.get("slot"))
        target, kind = next(((t, k) for t, k in due_slots(root, now)
                             if slot_id(t) not in finished), (None, None))
        if target is None:
            return None
        slot = slot_id(target)
    else:
        target = None
        slot = "manual:" + str(run_id)
        if any(e["slot"] == slot for e in ledger) or any(r.get("slot") == slot for r in records):
            return None
    kwargs = {"chooser": chooser} if chooser is not None else {}
    key, _, used, _ = bot.select(root, kind, **kwargs)
    entry = {
        "slot": slot, "run_id": str(run_id), "kind": kind, "key": key,
        "target": target.isoformat() if target else None, "status": "ready",
        "state_keys": sorted(used | {key}), "reserved_at": now.isoformat(),
    }
    previous = [e for e in ledger if e["slot"] == slot]
    if previous:
        if len(previous) != 1 or previous[0]["status"] not in ("expired", "abandoned"):
            raise ValueError("Conflicting publication reservation")
        previous[0].update(entry)
    else:
        ledger.append(entry)
    bot.write_json(ledger_path(root), ledger)
    return slot


def find_entry(ledger, slot, run_id, status):
    matches = [e for e in ledger if e["slot"] == slot]
    if len(matches) != 1 or matches[0]["run_id"] != str(run_id) or matches[0]["status"] != status:
        raise ValueError("Publication reservation is not available")
    return matches[0]


def arm(root, slot, run_id, now):
    """Persist 'sending' on main before any Telegram request is made."""
    ledger = bot.read_list(ledger_path(root))
    entry = find_entry(ledger, slot, run_id, "ready")
    if entry["target"] and not pacing_allowed(history(root), now):
        raise ValueError("Publication spacing has not elapsed")
    entry["status"] = "sending"
    entry["sending_at"] = aware(now).isoformat()
    bot.write_json(ledger_path(root), ledger)


def deliver(root, slot, run_id, token, clock=utc_now, sender=bot.telegram_send):
    ledger = bot.read_list(ledger_path(root))
    entry = find_entry(ledger, slot, run_id, "sending")
    kind, key = entry["kind"], entry["key"]
    value = bot.candidates(root, kind)[key]
    records = history(root)
    if not token:
        raise ValueError("BOT_TOKEN is required")
    # A failed or ambiguous request leaves the pushed 'sending' record unresolved.
    message_id = sender(kind, value, token)
    records.append({
        "kind": kind, "key": key, "message_id": message_id,
        "published_at": aware(clock()).isoformat(),
        "source": "schedule" if entry["target"] else "workflow_dispatch",
        "slot": slot,
        "text" if kind == "text" else "filename": value if kind == "text" else value.name,
    })
    bot.write_json(bot.data_dir(root) / "history.json", records)
    state_name = "state.json" if kind == "text" else "photo_state.json"
    bot.write_json(bot.data_dir(root) / state_name, entry["state_keys"])
    entry["status"] = "sent"
    entry["message_id"] = message_id
    bot.write_json(ledger_path(root), ledger)
    return "sent"
