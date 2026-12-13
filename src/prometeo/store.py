"""SQLite persistence for the learning loop."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from prometeo.timeutil import iso, parse_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  timezone TEXT NOT NULL,
  day_rollover_hour INTEGER NOT NULL,
  desired_retention REAL NOT NULL,
  enable_fuzzing INTEGER NOT NULL,
  judge_samples INTEGER NOT NULL,
  judge_temperature REAL NOT NULL,
  quote_match_threshold REAL NOT NULL,
  route_channel TEXT,
  route_account TEXT,
  route_target TEXT,
  route_thread TEXT,
  morning_hour INTEGER NOT NULL DEFAULT 8,
  last_morning_day TEXT,
  conversation_key TEXT,
  quiz_min_questions INTEGER NOT NULL DEFAULT 4,
  quiz_max_questions INTEGER NOT NULL DEFAULT 5,
  quiz_max_per_concept INTEGER NOT NULL DEFAULT 3
);
CREATE TABLE IF NOT EXISTS items (
  item_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  content_hash TEXT NOT NULL UNIQUE,
  phase TEXT NOT NULL,
  scope_json TEXT,
  scope_draft_json TEXT,
  hidden_until TEXT,
  day_closed_until TEXT,
  diagnostic_queue_json TEXT
);
CREATE TABLE IF NOT EXISTS sections (
  item_id TEXT NOT NULL,
  section_id TEXT NOT NULL,
  parent_id TEXT,
  level INTEGER NOT NULL,
  section_order INTEGER NOT NULL,
  label TEXT NOT NULL,
  text TEXT NOT NULL,
  PRIMARY KEY (item_id, section_id)
);
CREATE TABLE IF NOT EXISTS chunk_outputs (
  item_id TEXT NOT NULL,
  section_id TEXT NOT NULL,
  chunk INTEGER NOT NULL,
  text_hash TEXT NOT NULL,
  output_json TEXT NOT NULL,
  PRIMARY KEY (item_id, section_id, chunk, text_hash)
);
CREATE TABLE IF NOT EXISTS nodes (
  item_id TEXT NOT NULL,
  concept_key TEXT NOT NULL,
  title TEXT NOT NULL,
  principle TEXT NOT NULL,
  source_spans_json TEXT NOT NULL,
  supporting_context_json TEXT NOT NULL,
  examples_json TEXT NOT NULL,
  visualizations_json TEXT NOT NULL,
  angles_json TEXT NOT NULL,
  material_gaps_json TEXT NOT NULL,
  PRIMARY KEY (item_id, concept_key)
);
CREATE TABLE IF NOT EXISTS edges (
  item_id TEXT NOT NULL,
  src TEXT NOT NULL,
  dst TEXT NOT NULL,
  relation TEXT NOT NULL,
  PRIMARY KEY (item_id, src, dst)
);
CREATE TABLE IF NOT EXISTS cards (
  concept_key TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  principle TEXT NOT NULL,
  card_json TEXT,
  mastery_probability REAL,
  last_rating TEXT,
  last_probe_type TEXT,
  seen_in_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending (
  item_id TEXT PRIMARY KEY,
  bite_id TEXT NOT NULL,
  concept_key TEXT NOT NULL,
  kind TEXT NOT NULL,
  pending_phase TEXT NOT NULL,
  transcript_json TEXT NOT NULL,
  probe_json TEXT,
  answer TEXT,
  last_outbound TEXT NOT NULL,
  quiz_json TEXT,
  done_at TEXT
);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL,
  concept_key TEXT NOT NULL,
  probe_json TEXT NOT NULL,
  reply TEXT NOT NULL,
  transcript_json TEXT NOT NULL,
  lesson_overlap REAL NOT NULL,
  rubric_json TEXT NOT NULL,
  downgrades_json TEXT NOT NULL,
  delta_json TEXT NOT NULL,
  review_log_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS focus (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  focused_item_id TEXT
);
CREATE TABLE IF NOT EXISTS cycle_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL,
  src TEXT NOT NULL,
  dst TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  skill TEXT NOT NULL,
  turn TEXT,
  backend TEXT NOT NULL,
  provider TEXT,
  model TEXT,
  prompt_bytes INTEGER NOT NULL,
  elapsed_ms INTEGER NOT NULL,
  ok INTEGER NOT NULL,
  error TEXT
);
"""


def _loads(value: str | None, default):
    if value is None:
        return default
    return json.loads(value)


class Store:
    def __init__(self, path: str):
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        row = self.conn.execute("SELECT id FROM settings WHERE id = 1").fetchone()
        if row is None:
            self.conn.execute(
                """INSERT INTO settings
                (id, timezone, day_rollover_hour, desired_retention, enable_fuzzing,
                 judge_samples, judge_temperature, quote_match_threshold)
                VALUES (1, 'UTC', 4, 0.9, 1, 1, 0.7, 90)"""
            )
        if self.conn.execute("SELECT id FROM focus WHERE id = 1").fetchone() is None:
            self.conn.execute("INSERT INTO focus (id, focused_item_id) VALUES (1, NULL)")

    def close(self) -> None:
        self.conn.close()

    def _migrate(self) -> None:
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(settings)")}
        additions = {
            "route_channel": "TEXT",
            "route_account": "TEXT",
            "route_target": "TEXT",
            "route_thread": "TEXT",
            "morning_hour": "INTEGER NOT NULL DEFAULT 8",
            "last_morning_day": "TEXT",
            "conversation_key": "TEXT",
            "quiz_min_questions": "INTEGER NOT NULL DEFAULT 4",
            "quiz_max_questions": "INTEGER NOT NULL DEFAULT 5",
            "quiz_max_per_concept": "INTEGER NOT NULL DEFAULT 3",
        }
        for name, decl in additions.items():
            if name not in cols:
                self.conn.execute(f"ALTER TABLE settings ADD COLUMN {name} {decl}")
        pending_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(pending)")}
        for name, decl in {"quiz_json": "TEXT", "done_at": "TEXT"}.items():
            if name not in pending_cols:
                self.conn.execute(f"ALTER TABLE pending ADD COLUMN {name} {decl}")

    def transaction(self):
        return _Txn(self.conn)

    def settings(self) -> dict:
        row = self.conn.execute("SELECT * FROM settings WHERE id = 1").fetchone()
        return {
            "timezone": row["timezone"],
            "day_rollover_hour": row["day_rollover_hour"],
            "desired_retention": row["desired_retention"],
            "enable_fuzzing": bool(row["enable_fuzzing"]),
            "judge_samples": row["judge_samples"],
            "judge_temperature": row["judge_temperature"],
            "quote_match_threshold": row["quote_match_threshold"],
            "route_channel": row["route_channel"],
            "route_account": row["route_account"],
            "route_target": row["route_target"],
            "route_thread": row["route_thread"],
            "morning_hour": row["morning_hour"] if row["morning_hour"] is not None else 8,
            "last_morning_day": row["last_morning_day"],
            "conversation_key": row["conversation_key"],
            "quiz_min_questions": row["quiz_min_questions"] if row["quiz_min_questions"] is not None else 4,
            "quiz_max_questions": row["quiz_max_questions"] if row["quiz_max_questions"] is not None else 5,
            "quiz_max_per_concept": row["quiz_max_per_concept"] if row["quiz_max_per_concept"] is not None else 3,
        }

    def update_settings(self, **fields) -> None:
        current = self.settings()
        current.update(fields)
        self.conn.execute(
            """UPDATE settings SET timezone=?, day_rollover_hour=?, desired_retention=?,
            enable_fuzzing=?, judge_samples=?, judge_temperature=?, quote_match_threshold=?,
            quiz_min_questions=?, quiz_max_questions=?, quiz_max_per_concept=?
            WHERE id = 1""",
            (
                current["timezone"],
                current["day_rollover_hour"],
                current["desired_retention"],
                int(current["enable_fuzzing"]),
                current["judge_samples"],
                current["judge_temperature"],
                current["quote_match_threshold"],
                current["quiz_min_questions"],
                current["quiz_max_questions"],
                current["quiz_max_per_concept"],
            ),
        )

    def item_by_hash(self, content_hash: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM items WHERE content_hash = ?", (content_hash,)).fetchone()
        return self._item(row) if row else None

    def item(self, item_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
        return self._item(row) if row else None

    def items(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM items ORDER BY item_id").fetchall()
        return [self._item(row) for row in rows]

    def _item(self, row: sqlite3.Row) -> dict:
        return {
            "item_id": row["item_id"],
            "title": row["title"],
            "content_hash": row["content_hash"],
            "phase": row["phase"],
            "scope": _loads(row["scope_json"], None),
            "scope_draft": _loads(row["scope_draft_json"], None),
            "hidden_until": parse_iso(row["hidden_until"]) if row["hidden_until"] else None,
            "day_closed_until": parse_iso(row["day_closed_until"]) if row["day_closed_until"] else None,
            "diagnostic_queue": _loads(row["diagnostic_queue_json"], None),
        }

    def insert_item(self, item_id: str, title: str, content_hash: str) -> None:
        self.conn.execute(
            """INSERT INTO items
            (item_id, title, content_hash, phase, scope_json, scope_draft_json,
             hidden_until, day_closed_until, diagnostic_queue_json)
            VALUES (?, ?, ?, 'SCOPING', NULL, NULL, NULL, NULL, NULL)""",
            (item_id, title, content_hash),
        )

    def save_item_flags(self, item: dict) -> None:
        self.conn.execute(
            """UPDATE items SET phase=?, scope_json=?, scope_draft_json=?,
            hidden_until=?, day_closed_until=?, diagnostic_queue_json=? WHERE item_id=?""",
            (
                item["phase"],
                json.dumps(item["scope"]) if item["scope"] is not None else None,
                json.dumps(item["scope_draft"]) if item["scope_draft"] is not None else None,
                iso(item["hidden_until"]) if item["hidden_until"] else None,
                iso(item["day_closed_until"]) if item["day_closed_until"] else None,
                json.dumps(item["diagnostic_queue"]) if item["diagnostic_queue"] is not None else None,
                item["item_id"],
            ),
        )

    def item_id_taken(self, item_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM items WHERE item_id = ?", (item_id,)).fetchone() is not None

    def insert_sections(self, item_id: str, sections: list) -> None:
        self.conn.executemany(
            """INSERT INTO sections
            (item_id, section_id, parent_id, level, section_order, label, text)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (item_id, s.section_id, s.parent_id, s.level, s.order, s.label, s.text)
                for s in sections
            ],
        )

    def sections(self, item_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM sections WHERE item_id = ? ORDER BY section_order", (item_id,)
        ).fetchall()
        return [
            {
                "section_id": row["section_id"],
                "parent_id": row["parent_id"],
                "level": row["level"],
                "order": row["section_order"],
                "label": row["label"],
                "text": row["text"],
            }
            for row in rows
        ]

    def put_chunk_output(self, item_id: str, section_id: str, chunk: int, text_hash: str, output: dict) -> None:
        self.conn.execute(
            """INSERT OR REPLACE INTO chunk_outputs
            (item_id, section_id, chunk, text_hash, output_json) VALUES (?, ?, ?, ?, ?)""",
            (item_id, section_id, chunk, text_hash, json.dumps(output)),
        )

    def chunk_output(self, item_id: str, section_id: str, chunk: int, text_hash: str) -> dict | None:
        row = self.conn.execute(
            """SELECT output_json FROM chunk_outputs
            WHERE item_id=? AND section_id=? AND chunk=? AND text_hash=?""",
            (item_id, section_id, chunk, text_hash),
        ).fetchone()
        return json.loads(row["output_json"]) if row else None

    def replace_dag(self, item_id: str, nodes: list, edges: list) -> None:
        self.conn.execute("DELETE FROM nodes WHERE item_id = ?", (item_id,))
        self.conn.execute("DELETE FROM edges WHERE item_id = ?", (item_id,))
        self.conn.executemany(
            """INSERT INTO nodes
            (item_id, concept_key, title, principle, source_spans_json, supporting_context_json,
             examples_json, visualizations_json, angles_json, material_gaps_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    item_id,
                    node.concept_key,
                    node.title,
                    node.principle,
                    json.dumps(node.source_spans),
                    json.dumps(node.supporting_context),
                    json.dumps(node.examples),
                    json.dumps(node.visualizations),
                    json.dumps(node.angles),
                    json.dumps(node.material_gaps),
                )
                for node in nodes
            ],
        )
        self.conn.executemany(
            "INSERT INTO edges (item_id, src, dst, relation) VALUES (?, ?, ?, ?)",
            [(item_id, edge.src, edge.dst, edge.relation) for edge in edges],
        )

    def nodes(self, item_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM nodes WHERE item_id = ?", (item_id,)).fetchall()
        result = []
        for row in rows:
            result.append(
                {
                    "concept_key": row["concept_key"],
                    "title": row["title"],
                    "principle": row["principle"],
                    "source_spans": json.loads(row["source_spans_json"]),
                    "supporting_context": json.loads(row["supporting_context_json"]),
                    "examples": json.loads(row["examples_json"]),
                    "visualizations": json.loads(row["visualizations_json"]),
                    "angles": json.loads(row["angles_json"]),
                    "material_gaps": json.loads(row["material_gaps_json"]),
                }
            )
        return result

    def edges(self, item_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM edges WHERE item_id = ?", (item_id,)).fetchall()
        return [{"src": row["src"], "dst": row["dst"], "relation": row["relation"]} for row in rows]

    def log_cycles(self, item_id: str, drops: list[tuple[str, str]], now: datetime) -> None:
        self.conn.executemany(
            "INSERT INTO cycle_log (item_id, src, dst, created_at) VALUES (?, ?, ?, ?)",
            [(item_id, src, dst, iso(now)) for src, dst in drops],
        )

    def cycle_drops(self, item_id: str) -> list[tuple[str, str]]:
        rows = self.conn.execute(
            "SELECT src, dst FROM cycle_log WHERE item_id = ? ORDER BY id", (item_id,)
        ).fetchall()
        return [(row["src"], row["dst"]) for row in rows]

    def card(self, concept_key: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM cards WHERE concept_key = ?", (concept_key,)).fetchone()
        return self._card(row) if row else None

    def cards(self) -> list[dict]:
        return [self._card(row) for row in self.conn.execute("SELECT * FROM cards").fetchall()]

    def _card(self, row: sqlite3.Row) -> dict:
        return {
            "concept_key": row["concept_key"],
            "title": row["title"],
            "principle": row["principle"],
            "card_json": row["card_json"],
            "mastery_probability": row["mastery_probability"],
            "last_rating": row["last_rating"],
            "last_probe_type": row["last_probe_type"],
            "seen_in": json.loads(row["seen_in_json"]),
        }

    def ensure_card_row(self, concept_key: str, title: str, principle: str, item_id: str) -> None:
        row = self.card(concept_key)
        if row is None:
            self.conn.execute(
                """INSERT INTO cards
                (concept_key, title, principle, card_json, mastery_probability, last_rating, last_probe_type, seen_in_json)
                VALUES (?, ?, ?, NULL, NULL, NULL, NULL, ?)""",
                (concept_key, title, principle, json.dumps([item_id])),
            )
            return
        seen = list(row["seen_in"])
        if item_id not in seen:
            seen.append(item_id)
        self.conn.execute("UPDATE cards SET seen_in_json = ? WHERE concept_key = ?", (json.dumps(seen), concept_key))

    def save_card(self, card: dict) -> None:
        self.conn.execute(
            """UPDATE cards SET card_json=?, mastery_probability=?, last_rating=?, last_probe_type=?
            WHERE concept_key=?""",
            (
                card["card_json"],
                card["mastery_probability"],
                card["last_rating"],
                card["last_probe_type"],
                card["concept_key"],
            ),
        )

    def pending(self, item_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM pending WHERE item_id = ?", (item_id,)).fetchone()
        if row is None:
            return None
        return {
            "item_id": row["item_id"],
            "bite_id": row["bite_id"],
            "concept_key": row["concept_key"],
            "kind": row["kind"],
            "pending_phase": row["pending_phase"],
            "transcript": json.loads(row["transcript_json"]),
            "probe": json.loads(row["probe_json"]) if row["probe_json"] else None,
            "answer": row["answer"],
            "last_outbound": row["last_outbound"],
            "quiz": json.loads(row["quiz_json"]) if row["quiz_json"] else None,
            "done_at": parse_iso(row["done_at"]) if row["done_at"] else None,
        }

    def save_pending(self, pending: dict) -> None:
        done_at = pending.get("done_at")
        done_at_str = iso(done_at) if isinstance(done_at, datetime) else done_at
        self.conn.execute(
            """INSERT INTO pending
            (item_id, bite_id, concept_key, kind, pending_phase, transcript_json, probe_json,
             answer, last_outbound, quiz_json, done_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(item_id) DO UPDATE SET
              bite_id=excluded.bite_id, concept_key=excluded.concept_key, kind=excluded.kind,
              pending_phase=excluded.pending_phase, transcript_json=excluded.transcript_json,
              probe_json=excluded.probe_json, answer=excluded.answer, last_outbound=excluded.last_outbound,
              quiz_json=excluded.quiz_json, done_at=excluded.done_at""",
            (
                pending["item_id"],
                pending["bite_id"],
                pending["concept_key"],
                pending["kind"],
                pending["pending_phase"],
                json.dumps(pending["transcript"]),
                json.dumps(pending["probe"]) if pending["probe"] is not None else None,
                pending["answer"],
                pending["last_outbound"],
                json.dumps(pending["quiz"]) if pending.get("quiz") is not None else None,
                done_at_str,
            ),
        )

    def clear_pending(self, item_id: str) -> None:
        self.conn.execute("DELETE FROM pending WHERE item_id = ?", (item_id,))

    def insert_review(self, row: dict) -> None:
        self.conn.execute(
            """INSERT INTO reviews
            (item_id, concept_key, probe_json, reply, transcript_json, lesson_overlap,
             rubric_json, downgrades_json, delta_json, review_log_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                row["item_id"],
                row["concept_key"],
                json.dumps(row["probe"]),
                row["reply"],
                json.dumps(row["transcript"]),
                row["lesson_overlap"],
                json.dumps(row["rubric"]),
                json.dumps(row["downgrades"]),
                json.dumps(row["delta"]),
                row["review_log_json"],
                iso(row["created_at"]),
            ),
        )

    def reviews_for(self, concept_key: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM reviews WHERE concept_key = ? ORDER BY id", (concept_key,)
        ).fetchall()
        result = []
        for row in rows:
            result.append(
                {
                    "item_id": row["item_id"],
                    "concept_key": row["concept_key"],
                    "probe": json.loads(row["probe_json"]),
                    "reply": row["reply"],
                    "transcript": json.loads(row["transcript_json"]),
                    "lesson_overlap": row["lesson_overlap"],
                    "rubric": json.loads(row["rubric_json"]),
                    "downgrades": json.loads(row["downgrades_json"]),
                    "delta": json.loads(row["delta_json"]),
                    "review_log_json": row["review_log_json"],
                    "created_at": parse_iso(row["created_at"]),
                }
            )
        return result

    def focus(self) -> str | None:
        row = self.conn.execute("SELECT focused_item_id FROM focus WHERE id = 1").fetchone()
        return row["focused_item_id"]

    def set_focus(self, item_id: str | None) -> None:
        self.conn.execute("UPDATE focus SET focused_item_id = ? WHERE id = 1", (item_id,))

    def ensure_route(self, key: str, route: dict) -> None:
        current = self.settings()
        if current["conversation_key"]:
            return
        self.conn.execute(
            """UPDATE settings SET conversation_key=?, route_channel=?, route_account=?,
            route_target=?, route_thread=? WHERE id = 1""",
            (key, route["channel"], route["account"], route["target"], route["thread"]),
        )

    def set_last_morning_day(self, day: str) -> None:
        self.conn.execute("UPDATE settings SET last_morning_day = ? WHERE id = 1", (day,))

    def set_morning_hour(self, hour: int) -> None:
        self.conn.execute("UPDATE settings SET morning_hour = ? WHERE id = 1", (hour,))

    def insert_model_call(self, row: dict) -> None:
        self.conn.execute(
            """INSERT INTO model_calls
            (at, skill, turn, backend, provider, model, prompt_bytes, elapsed_ms, ok, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                row["at"],
                row["skill"],
                row.get("turn"),
                row["backend"],
                row.get("provider"),
                row.get("model"),
                row["prompt_bytes"],
                row["elapsed_ms"],
                int(row["ok"]),
                row.get("error"),
            ),
        )

    def model_calls(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM model_calls ORDER BY id").fetchall()
        return [dict(row) for row in rows]


class _Txn:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.conn.execute("COMMIT")
        else:
            self.conn.execute("ROLLBACK")
        return False
