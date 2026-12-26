"""Bound scheduled deliveries to a slot and persist an at-most-once claim."""
from datetime import datetime, timedelta, timezone
import time

from . import bot

PRIMARY_SCHEDULES = {
    "30 23 * * *": "text",
    "30 7 * * *": "text",
    "30 14 * * *": "text",
    "30 19 * * *": "text",
    "30 20 * * *": "photo",
}
FALLBACK_SCHEDULES = {
    cron.replace("30 ", "31 ", 1): cron for cron in PRIMARY_SCHEDULES
}
SCHEDULES = {
    **PRIMARY_SCHEDULES,
    **{fallback: PRIMARY_SCHEDULES[primary] for fallback, primary in FALLBACK_SCHEDULES.items()},
}
EARLY_SECONDS = 120
LATE_SECONDS = 120


def utc_now():
    return datetime.now(timezone.utc)


def target_in_window(schedule, now):
    """Return today's nominal UTC slot only inside the permitted window."""
    if schedule not in SCHEDULES or now.tzinfo is None:
        return None
    now = now.astimezone(timezone.utc)
    primary = FALLBACK_SCHEDULES.get(schedule, schedule)
    minute, hour, *_ = primary.split()
    target = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    offset = (now - target).total_seconds()
    if -EARLY_SECONDS <= offset <= LATE_SECONDS:
        return target
    return None


def wait_for_slot(schedule, clock=utc_now, sleep=time.sleep):
    target = target_in_window(schedule, clock())
    if target is None:
        return None
    remaining = (target - clock()).total_seconds()
    if remaining > 0:
        sleep(remaining)
    now = clock()
    return target if target <= now <= target + timedelta(seconds=LATE_SECONDS) else None


def ledger_path(root):
    return bot.data_dir(root) / "deliveries.json"


def claim(root, event, schedule, kind, run_id, now, chooser=None):
    """Write a claim locally. The workflow must push it before calling deliver."""
    if not run_id:
        raise ValueError("A workflow run ID is required")
    if event == "schedule":
        target = target_in_window(schedule, now)
        if target is None or now < target:
            return None
        kind = SCHEDULES[schedule]
        slot = "schedule:" + target.isoformat()
    elif event == "workflow_dispatch" and kind in ("text", "photo"):
        slot = "manual:" + str(run_id)
        target = None
    else:
        raise ValueError("Unsupported publication event")
    ledger = bot.read_list(ledger_path(root))
    if any(entry["slot"] == slot for entry in ledger):
        return None
    blocked = {entry["key"] for entry in ledger
               if entry["kind"] == kind and entry["status"] == "reserved"}
    kwargs = {"blocked": blocked}
    if chooser is not None:
        kwargs["chooser"] = chooser
    key, _, used, _ = bot.select(root, kind, **kwargs)
    entry = {
        "slot": slot, "run_id": str(run_id), "kind": kind, "key": key,
        "target": target.isoformat() if target else None,
        "status": "reserved", "state_keys": sorted(used | {key}),
        "reserved_at": now.astimezone(timezone.utc).isoformat(),
    }
    ledger.append(entry)
    bot.write_json(ledger_path(root), ledger)
    return slot


def deliver(root, slot, run_id, token, clock=utc_now, sender=bot.telegram_send):
    ledger = bot.read_list(ledger_path(root))
    matches = [entry for entry in ledger if entry["slot"] == slot]
    if len(matches) != 1:
        raise ValueError("Publication reservation not found or ambiguous")
    entry = matches[0]
    if entry["run_id"] != str(run_id) or entry["status"] != "reserved":
        raise ValueError("Publication reservation is not available")
    kind, key = entry["kind"], entry["key"]
    value = bot.candidates(root, kind)[key]
    history_path = bot.data_dir(root) / "history.json"
    history = bot.read_list(history_path if history_path.exists() else root / "history.json")
    now = clock()
    if entry["target"]:
        target = datetime.fromisoformat(entry["target"])
        if not target <= now <= target + timedelta(seconds=LATE_SECONDS):
            entry["status"] = "expired"
            bot.write_json(ledger_path(root), ledger)
            return "expired"
    if not token:
        raise ValueError("BOT_TOKEN is required")
    # A failed or ambiguous request leaves the pushed reservation unresolved.
    # Never automatically send it again.
    message_id = sender(kind, value, token)
    record = {
        "kind": kind, "key": key, "message_id": message_id,
        "published_at": clock().astimezone(timezone.utc).isoformat(),
        "source": "schedule" if entry["target"] else "workflow_dispatch",
        "slot": slot,
        "text" if kind == "text" else "filename": value if kind == "text" else value.name,
    }
    history.append(record)
    bot.write_json(history_path, history)
    state_name = "state.json" if kind == "text" else "photo_state.json"
    bot.write_json(bot.data_dir(root) / state_name, entry["state_keys"])
    entry["status"] = "sent"
    entry["message_id"] = message_id
    bot.write_json(ledger_path(root), ledger)
    return "sent"
