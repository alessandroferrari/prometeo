"""`prometeo <command>` — one process per event, state in SQLite."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from prometeo import __version__
from prometeo.backends.openclaw_infer import OpenclawInferBackend
from prometeo.conversation import conversation_db, parse_key, prometeo_home, write_state
from prometeo.imagegen import GeminiImageBackend, image_enabled
from prometeo.jsonout import buttons_for, hint_for, split_messages, with_hint
from prometeo.runner import Runner
from prometeo.store import Store
from prometeo.timeutil import zone

DOWNLOAD_CAP = 20 * 1024 * 1024
DOWNLOAD_TIMEOUT = 30
PROGRESS_RE = re.compile(r"^(?:Mapped (\d+) of (\d+)\.|Mapping started\. (\d+) parts?\.)$")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prometeo")
    parser.add_argument("--version", action="version", version=f"prometeo {__version__}")
    parser.add_argument("--db", default=None)
    parser.add_argument("--conversation", default=None)
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest")
    ingest.add_argument("path")
    ingest.add_argument("--name", default=None)
    ingest.add_argument("--topic", default=None)
    topic = sub.add_parser("topic")
    topic_sub = topic.add_subparsers(dest="topic_command", required=True)
    topic_new = topic_sub.add_parser("new")
    topic_new.add_argument("title")
    topic_sub.add_parser("list")
    add = sub.add_parser("add")
    add.add_argument("path")
    add.add_argument("--name", default=None)
    add.add_argument("--topic", default=None)
    sub.add_parser("sources")
    remove_source = sub.add_parser("remove-source")
    remove_source.add_argument("source_id")
    scope = sub.add_parser("scope")
    scope.add_argument("answer")
    scope.add_argument("--defer-map", action="store_true")
    mapping = sub.add_parser("map")
    mapping.add_argument("item_id")
    sessions = sub.add_parser("sessions")
    sessions.add_argument("--stopped", action="store_true")
    use = sub.add_parser("use")
    use.add_argument("item_id")
    sub.add_parser("today")
    reply = sub.add_parser("reply")
    reply.add_argument("text")
    text = sub.add_parser("text")
    text.add_argument("body")
    sub.add_parser("done")
    sub.add_parser("quiz")
    answer = sub.add_parser("answer")
    answer.add_argument("text")
    sub.add_parser("test")
    sub.add_parser("another")
    sub.add_parser("wrap")
    review = sub.add_parser("review")
    review.add_argument("concept_key")
    sub.add_parser("bites")
    refresh = sub.add_parser("refresh")
    refresh.add_argument("sub_id", nargs="?", default="")
    check = sub.add_parser("check")
    check.add_argument("sub_id", nargs="?", default="")
    check.add_argument("text", nargs="?", default=None)
    check_answer = sub.add_parser("check-answer")
    check_answer.add_argument("text")
    sub.add_parser("pause")
    sub.add_parser("snooze")
    sub.add_parser("stop")
    resume = sub.add_parser("resume")
    resume.add_argument("item_id", nargs="?")
    morning = sub.add_parser("morning")
    morning.add_argument("--all", action="store_true")
    image = sub.add_parser("image")
    image.add_argument("prompt")
    image.add_argument("--caption", default="")
    sub.add_parser("status")

    args = parser.parse_args(argv)
    backend_name = os.environ.get("PROMETEO_BACKEND")
    if args.command == "morning" and args.all:
        return _morning_all(args)
    if backend_name and not args.conversation:
        return _fail(args, "PROMETEO_BACKEND is set, so --conversation is required", created=False)

    db_path, key, route = _resolve_db(args, backend_name)
    if isinstance(db_path, int):
        return db_path
    calls: list[dict] = []
    try:
        llm, backend = _llm_factory(calls)
    except RuntimeError as exc:
        return _fail(args, str(exc), created=False)
    image_gen = _image_gen_factory(calls)
    store = Store(db_path)
    try:
        if key and route:
            store.ensure_route(key, route)
        if backend is not None and not backend.supports_temperature and store.settings()["judge_samples"] > 1:
            return _fail(
                args,
                "judge_samples is above 1, and the openclaw-infer backend does not support temperature",
                created=True,
            )
        runner = Runner(store, llm, now=_clock, progress=_progress(args), image_gen=image_gen)
        if args.command == "status":
            _emit_status(args, store, key)
            return 0
        if args.command == "image":
            if image_gen is None:
                return _fail(
                    args,
                    "Gemini image generation is not configured (set GEMINI_API_KEY or ~/gemini).",
                    created=True,
                )
            prompt = _read_text(args.prompt).strip()
            if not prompt:
                return _fail(args, "image prompt cannot be empty", created=True)
            media_item = image_gen(prompt, args.caption or "")
            runner.last_media = [media_item]
            output = ""
            _finish(args, store, key, output, calls, job=None, media=runner.last_media)
            return 0
        if args.command == "text":
            body = _read_text(args.body)
            with store.transaction():
                event = _claim_event(store)
            if event is None:
                return 3
            if event == "scope":
                output = runner.scope(body)
            elif event == "answer":
                output = runner.answer(body)
            elif event == "check_answer":
                output = runner.check_answer(body)
            else:
                output = runner.reply(body)
        elif args.command == "ingest":
            data, name = _load_ingest(args.path, args.name)
            output = runner.ingest(name, data=data, topic_id=args.topic)
        elif args.command == "topic":
            if args.topic_command == "new":
                output = runner.create_topic(_read_text(args.title))
            else:
                output = runner.sessions()
        elif args.command == "add":
            data, name = _load_ingest(args.path, args.name)
            output = runner.add_source(name, data=data, topic_id=args.topic)
        elif args.command == "sources":
            output = runner.sources()
        elif args.command == "remove-source":
            output = runner.remove_source(args.source_id)
        elif args.command == "scope":
            output = runner.scope(_read_text(args.answer), defer_map=args.defer_map)
        elif args.command == "map":
            output = runner.map_item(args.item_id)
        elif args.command == "sessions":
            output = runner.sessions()
            if args.stopped:
                output = "\n".join(line for line in output.splitlines() if " · stopped" in line)
        elif args.command == "use":
            output = runner.use(args.item_id)
        elif args.command == "today":
            output = runner.today()
        elif args.command == "reply":
            output = runner.reply(_read_text(args.text))
        elif args.command == "done":
            output = runner.done()
        elif args.command == "quiz":
            output = runner.quiz()
        elif args.command == "answer":
            output = runner.answer(_read_text(args.text))
        elif args.command == "test":
            output = runner.test()
        elif args.command == "another":
            output = runner.another()
        elif args.command == "wrap":
            output = runner.wrap()
        elif args.command == "review":
            output = runner.review(args.concept_key)
        elif args.command == "bites":
            output = runner.bites()
        elif args.command == "refresh":
            output = runner.refresh(args.sub_id)
        elif args.command == "check":
            inline = _read_text(args.text) if args.text is not None else None
            output = runner.check_understanding(args.sub_id, text=inline)
        elif args.command == "check-answer":
            output = runner.check_answer(_read_text(args.text))
        elif args.command == "pause":
            output = runner.pause()
        elif args.command == "snooze":
            output = runner.snooze()
        elif args.command == "stop":
            output = runner.stop()
        elif args.command == "resume":
            if not args.item_id:
                output = runner.sessions()
                output = "\n".join(line for line in output.splitlines() if " · stopped" in line)
                args.command = "resume"
            else:
                output = runner.resume(args.item_id)
        else:
            output = runner.morning()
        _finish(args, store, key, output, calls, job=runner.deferred_job, media=runner.last_media)
        return 0
    except Exception as exc:  # noqa: BLE001 — command errors become ok:false and change nothing further
        _flush_calls(store, calls)
        return _fail(args, str(exc), created=True)
    finally:
        store.close()


def _image_gen_factory(calls: list[dict]):
    if not image_enabled():
        return None
    backend = GeminiImageBackend()

    def generate(prompt: str, caption: str = "") -> dict:
        try:
            return backend(prompt, caption)
        finally:
            if backend.last:
                calls.append(dict(backend.last))

    return generate


def _llm_factory(calls: list[dict]):
    name = os.environ.get("PROMETEO_BACKEND")
    if not name:
        return _unconfigured, None
    if name != "openclaw-infer":
        raise RuntimeError(f"Unknown PROMETEO_BACKEND {name}")
    backend = OpenclawInferBackend()

    def llm(skill: str, payload: dict, temperature: float) -> dict:
        try:
            return backend(skill, payload, temperature)
        finally:
            if backend.last:
                calls.append(dict(backend.last))

    return llm, backend


def _progress(args):
    def report(message: str) -> None:
        if getattr(args, "json", False):
            line = {"progress": message}
            counted = PROGRESS_RE.match(message)
            if counted:
                line["done"] = int(counted.group(1) or 0)
                line["total"] = int(counted.group(2) or counted.group(3))
            print(json.dumps(line), file=sys.stderr, flush=True)

    return report


def _unconfigured(skill: str, payload: dict, temperature: float) -> dict:
    raise RuntimeError(
        "No model backend is configured. Tests inject a stub; set a backend before live mapping."
    )


def _resolve_db(args, backend_name):
    if args.conversation:
        try:
            route = parse_key(args.conversation)
        except ValueError:
            return _fail(args, f"conversation key {args.conversation!r} is not channel:account:chat", created=False)
        path = conversation_db(args.conversation)
        path.parent.mkdir(parents=True, exist_ok=True)
        return str(path), args.conversation, route
    db = args.db or os.environ.get("PROMETEO_DB", "prometeo.sqlite")
    return db, None, None


def _finish(
    args,
    store: Store,
    key: str | None,
    output: str,
    calls: list[dict],
    job: dict | None = None,
    media: list[dict] | None = None,
) -> None:
    _flush_calls(store, calls)
    state = _state(store)
    if key:
        write_state(key, state)
    if args.json:
        envelope = _envelope(args, store, key, output, error=None, media=media)
        envelope["state"] = state
        envelope["job"] = job
        print(json.dumps(envelope, ensure_ascii=False))
    else:
        if output:
            print(output)
        for item in media or []:
            print(f"[image] {item['path']}")


def _flush_calls(store: Store, calls: list[dict]) -> None:
    from prometeo.timeutil import iso

    for row in calls:
        row["at"] = iso(datetime.now(timezone.utc))
        store.insert_model_call(row)
    calls.clear()


def _envelope(
    args,
    store: Store,
    key: str | None,
    output: str,
    error: str | None,
    media: list[dict] | None = None,
) -> dict:
    focus_id = store.focus() if error is None else None
    phase = None
    bite_id = None
    if focus_id:
        phase = store.item(focus_id)["phase"]
        pending = store.pending(focus_id)
        bite_id = pending["bite_id"] if pending else None
    parts = []
    if error is None and output:
        parts = with_hint(split_messages(output), hint_for(store, args.command))
    return {
        "ok": error is None,
        "conversation": key,
        "messages": parts if error is None else [],
        "media": list(media or []) if error is None else [],
        "item_id": focus_id,
        "bite_id": bite_id,
        "phase": phase,
        "buttons": buttons_for(store, args.command) if error is None else [],
        "error": error,
    }


def _state(store: Store) -> dict:
    return Runner(store, _unconfigured).state_snapshot()


def _claim_event(store: Store):
    """Re-check the open turn. No write lock beyond the read."""
    runner = Runner(store, _unconfigured)
    return runner.free_text_event()


def _emit_status(args, store: Store, key: str | None) -> None:
    payload = {"conversation": key, **_state(store)}
    print(json.dumps(payload, ensure_ascii=False))


def _fail(args, message: str, created: bool) -> int:
    if getattr(args, "json", False):
        print(json.dumps({
            "ok": False,
            "conversation": getattr(args, "conversation", None),
            "messages": [],
            "media": [],
            "item_id": None,
            "bite_id": None,
            "phase": None,
            "buttons": [],
            "error": message,
        }))
    else:
        print(message, file=sys.stderr)
    return 1


def _read_text(value: str) -> str:
    if value == "-":
        return sys.stdin.read()
    return value


def _load_ingest(path: str, name: str | None) -> tuple[bytes, str]:
    if not path or path.strip() in {".", ""}:
        raise ValueError(
            "ingest needs an http(s) URL or a file path. An attached PDF is not read."
        )
    if path == "-":
        if not name:
            raise ValueError("ingest from stdin needs --name")
        return sys.stdin.buffer.read(), name
    if path.startswith("http://") or path.startswith("https://"):
        request = urllib.request.Request(path, headers={"User-Agent": "prometeo"})
        try:
            with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
                data = response.read(DOWNLOAD_CAP + 1)
        except urllib.error.URLError as exc:
            raise RuntimeError(f"could not download {path}: {exc}") from exc
        if len(data) > DOWNLOAD_CAP:
            raise RuntimeError(f"download exceeds {DOWNLOAD_CAP} bytes")
        filename = name or path.rstrip("/").rsplit("/", 1)[-1].split("?", 1)[0] or "download.md"
        return data, filename
    file_path = Path(path)
    if file_path.is_dir():
        raise ValueError(
            "ingest needs an http(s) URL or a file path. An attached PDF is not read."
        )
    return file_path.read_bytes(), path


def _clock() -> datetime:
    raw = os.environ.get("PROMETEO_NOW")
    if raw:
        value = datetime.fromisoformat(raw)
        if value.tzinfo is None:
            raise ValueError("PROMETEO_NOW must be timezone-aware")
        return value.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def _morning_all(args) -> int:
    home = prometeo_home() / "conversations"
    if not home.is_dir():
        return 0
    now = _clock()
    for path in sorted(home.glob("*.sqlite")):
        store = Store(str(path))
        calls: list[dict] = []
        try:
            settings = store.settings()
            local = now.astimezone(zone(settings["timezone"]))
            if local.hour < settings["morning_hour"]:
                continue
            today = local.date().isoformat()
            if settings["last_morning_day"] == today:
                continue
            if settings["judge_samples"] > 1 and os.environ.get("PROMETEO_BACKEND") == "openclaw-infer":
                print(json.dumps({
                    "ok": False,
                    "conversation": settings["conversation_key"],
                    "error": "judge_samples is above 1, and the openclaw-infer backend does not support temperature",
                }))
                continue
            llm, _backend = _llm_factory(calls)
            image_gen = _image_gen_factory(calls)
            runner = Runner(store, llm, now=_clock, image_gen=image_gen)
            try:
                text = runner.morning()
            except Exception as exc:
                _flush_calls(store, calls)
                print(json.dumps({
                    "ok": False,
                    "conversation": settings["conversation_key"],
                    "error": str(exc),
                }))
                continue
            _flush_calls(store, calls)
            store.set_last_morning_day(today)
            key = settings["conversation_key"]
            if key:
                write_state(key, _state(store))
            if not text.strip():
                continue
            route = {
                "channel": settings["route_channel"],
                "account": settings["route_account"],
                "target": settings["route_target"],
                "thread": settings["route_thread"],
            }
            line = {
                "ok": True,
                "conversation": key,
                "messages": with_hint(split_messages(text), hint_for(store)),
                "media": list(runner.last_media),
                "buttons": buttons_for(store, "morning"),
                "route": route,
                "error": None,
            }
            print(json.dumps(line, ensure_ascii=False))
        finally:
            store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
