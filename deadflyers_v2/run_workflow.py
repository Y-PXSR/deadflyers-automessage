"""Route GitHub Actions events to a single publication."""
import json
import os

from .bot import ROOT, publish

SCHEDULES = {
    "30 23 * * *": "text",
    "30 7 * * *": "text",
    "30 14 * * *": "text",
    "30 19 * * *": "text",
    "30 20 * * *": "photo",
}


def route(event, schedule, kind, dry_run):
    if event == "schedule" and schedule in SCHEDULES:
        return SCHEDULES[schedule], False
    if event == "workflow_dispatch" and kind in ("text", "photo"):
        if dry_run not in ("true", "false"):
            raise ValueError("Invalid dry-run setting")
        return kind, dry_run == "true"
    raise ValueError("Unrecognized workflow event or schedule")


def main():
    kind, dry_run = route(os.environ.get("EVENT_NAME", ""),
                          os.environ.get("SCHEDULE", ""),
                          os.environ.get("INPUT_KIND", ""),
                          os.environ.get("DRY_RUN", ""))
    result = publish(ROOT, kind, os.environ.get("BOT_TOKEN"), dry_run)
    print(json.dumps({k: v for k, v in result.items() if k != "text"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
