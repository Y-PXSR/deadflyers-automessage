"""Claim and deliver a publication in separate workflow steps."""
import argparse
import json
import os

from .bot import ROOT, publish
from . import delivery
from .delivery import SCHEDULES


def route(event, schedule, kind, dry_run):
    if event == "schedule" and schedule in {*SCHEDULES, delivery.RECOVERY}:
        return SCHEDULES.get(schedule), False
    if event == "workflow_dispatch" and kind in ("text", "photo"):
        if dry_run not in ("true", "false"):
            raise ValueError("Invalid dry-run setting")
        return kind, dry_run == "true"
    raise ValueError("Unrecognized workflow event or schedule")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("claim", "arm", "deliver"))
    args = parser.parse_args()
    event = os.environ.get("EVENT_NAME", "")
    schedule = os.environ.get("SCHEDULE", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if args.step == "arm":
        delivery.arm(ROOT, os.environ["PUBLICATION_SLOT"], run_id, delivery.utc_now())
        print("Publication marked as sending")
        return
    if args.step == "deliver":
        result = delivery.deliver(ROOT, os.environ["PUBLICATION_SLOT"], run_id,
                                  os.environ.get("BOT_TOKEN"))
        print("Publication:", result)
        return

    kind, dry_run = route(event, schedule, os.environ.get("INPUT_KIND", ""),
                          os.environ.get("DRY_RUN", ""))
    slot = None
    if dry_run:
        publish(ROOT, kind, dry_run=True)
        print("Preview only; no reservation or publication")
    else:
        if event == "schedule":
            delivery.wait_for_primary(schedule)
        slot = delivery.claim(ROOT, event, schedule, kind, run_id, delivery.utc_now())
        print("Publication reserved" if slot else "No due publication or spacing not elapsed")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write("claimed=" + ("true" if slot else "false") + "\n")
        if slot:
            output.write("slot=" + slot + "\n")


if __name__ == "__main__":
    main()
