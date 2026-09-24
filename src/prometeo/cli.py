"""`prometeo <command>` — one process per event, state in SQLite."""

from __future__ import annotations

import argparse
import os
import sys

from prometeo.runner import Runner
from prometeo.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prometeo")
    parser.add_argument("--db", default=os.environ.get("PROMETEO_DB", "prometeo.sqlite"))
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest")
    ingest.add_argument("path")
    scope = sub.add_parser("scope")
    scope.add_argument("answer")
    sub.add_parser("sessions")
    use = sub.add_parser("use")
    use.add_argument("item_id")
    sub.add_parser("today")
    reply = sub.add_parser("reply")
    reply.add_argument("text")
    sub.add_parser("test")
    sub.add_parser("another")
    sub.add_parser("wrap")
    review = sub.add_parser("review")
    review.add_argument("concept_key")
    sub.add_parser("pause")
    sub.add_parser("snooze")
    sub.add_parser("stop")
    resume = sub.add_parser("resume")
    resume.add_argument("item_id")
    sub.add_parser("morning")

    args = parser.parse_args(argv)
    store = Store(args.db)
    runner = Runner(store, _llm)
    try:
        if args.command == "ingest":
            text = runner.ingest(args.path)
        elif args.command == "scope":
            text = runner.scope(args.answer)
        elif args.command == "sessions":
            text = runner.sessions()
        elif args.command == "use":
            text = runner.use(args.item_id)
        elif args.command == "today":
            text = runner.today()
        elif args.command == "reply":
            text = runner.reply(args.text)
        elif args.command == "test":
            text = runner.test()
        elif args.command == "another":
            text = runner.another()
        elif args.command == "wrap":
            text = runner.wrap()
        elif args.command == "review":
            text = runner.review(args.concept_key)
        elif args.command == "pause":
            text = runner.pause()
        elif args.command == "snooze":
            text = runner.snooze()
        elif args.command == "stop":
            text = runner.stop()
        elif args.command == "resume":
            text = runner.resume(args.item_id)
        else:
            text = runner.morning()
    finally:
        store.close()
    print(text)
    return 0


def _llm(skill: str, payload: dict, temperature: float) -> dict:
    raise RuntimeError(
        "No model backend is configured. Tests inject a stub; set a backend before live mapping."
    )


if __name__ == "__main__":
    sys.exit(main())
