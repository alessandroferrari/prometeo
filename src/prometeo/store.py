"""SQLite persistence for the learning loop."""

from __future__ import annotations

import json
import re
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
  content_hash TEXT,
  phase TEXT NOT NULL,
  scope_json TEXT,
  scope_draft_json TEXT,
  hidden_until TEXT,
  day_closed_until TEXT,
  diagnostic_queue_json TEXT
);
CREATE TABLE IF NOT EXISTS sources (
  item_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  title TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  source_order INTEGER NOT NULL,
  scope_json TEXT,
  scope_draft_json TEXT,
  added_at TEXT NOT NULL,
  PRIMARY KEY (item_id, source_id),
  UNIQUE (item_id, content_hash)
);
CREATE TABLE IF NOT EXISTS sections (
  item_id TEXT NOT NULL,
  source_id TEXT NOT NULL DEFAULT 's1',
  section_id TEXT NOT NULL,
  parent_id TEXT,
  level INTEGER NOT NULL,
  section_order INTEGER NOT NULL,
  label TEXT NOT NULL,
  text TEXT NOT NULL,
  PRIMARY KEY (item_id, source_id, section_id)
);
CREATE TABLE IF NOT EXISTS chunk_outputs (
  item_id TEXT NOT NULL,
  source_id TEXT NOT NULL DEFAULT 's1',
  section_id TEXT NOT NULL,
  chunk INTEGER NOT NULL,
  text_hash TEXT NOT NULL,
  output_json TEXT NOT NULL,
  PRIMARY KEY (item_id, source_id, section_id, chunk, text_hash)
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
CREATE TABLE IF NOT EXISTS delivered_bites (
  item_id TEXT NOT NULL,
  sub_id TEXT NOT NULL,
  bite_order INTEGER NOT NULL,
  concept_key TEXT NOT NULL,
  title TEXT NOT NULL,
  summary TEXT NOT NULL,
  messages_json TEXT NOT NULL,
  media_json TEXT NOT NULL DEFAULT '[]',
  delivered_at TEXT NOT NULL,
  PRIMARY KEY (item_id, sub_id),
  UNIQUE (item_id, concept_key)
);
CREATE TABLE IF NOT EXISTS understanding_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL,
  sub_id TEXT NOT NULL,
  concept_key TEXT NOT NULL,
  submission TEXT NOT NULL,
  evaluation_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""

_SOURCE_NUM_RE = re.compile(r"^s(\d+)$")
_BITE_SUB_ID_RE = re.compile(r"^b(\d+)$")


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
        self._migrate_multi_source()
        self._migrate_delivered_bites()

    def _migrate_multi_source(self) -> None:
        # 1. Relax legacy NOT NULL UNIQUE constraint on items.content_hash so empty topics
        #    and shared sources across different topics work on upgraded DBs.
        item_sql_row = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='items'"
        ).fetchone()
        item_sql = (item_sql_row["sql"] or "") if item_sql_row else ""
        if "UNIQUE" in item_sql.upper():
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    """CREATE TABLE items_new (
                      item_id TEXT PRIMARY KEY,
                      title TEXT NOT NULL,
                      content_hash TEXT,
                      phase TEXT NOT NULL,
                      scope_json TEXT,
                      scope_draft_json TEXT,
                      hidden_until TEXT,
                      day_closed_until TEXT,
                      diagnostic_queue_json TEXT
                    )"""
                )
                self.conn.execute(
                    """INSERT INTO items_new
                    (item_id, title, content_hash, phase, scope_json, scope_draft_json,
                     hidden_until, day_closed_until, diagnostic_queue_json)
                    SELECT item_id, title, content_hash, phase, scope_json, scope_draft_json,
                           hidden_until, day_closed_until, diagnostic_queue_json
                    FROM items"""
                )
                self.conn.execute("DROP TABLE items")
                self.conn.execute("ALTER TABLE items_new RENAME TO items")
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

        # 2. Add source_id to sections PK if upgrading from single-source schema.
        section_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(sections)")}
        if "source_id" not in section_cols:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    """CREATE TABLE sections_new (
                      item_id TEXT NOT NULL,
                      source_id TEXT NOT NULL DEFAULT 's1',
                      section_id TEXT NOT NULL,
                      parent_id TEXT,
                      level INTEGER NOT NULL,
                      section_order INTEGER NOT NULL,
                      label TEXT NOT NULL,
                      text TEXT NOT NULL,
                      PRIMARY KEY (item_id, source_id, section_id)
                    )"""
                )
                self.conn.execute(
                    """INSERT INTO sections_new
                    (item_id, source_id, section_id, parent_id, level, section_order, label, text)
                    SELECT item_id, 's1', section_id, parent_id, level, section_order, label, text
                    FROM sections"""
                )
                self.conn.execute("DROP TABLE sections")
                self.conn.execute("ALTER TABLE sections_new RENAME TO sections")
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

        # 3. Add source_id to chunk_outputs PK if upgrading from single-source schema.
        chunk_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(chunk_outputs)")}
        if "source_id" not in chunk_cols:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    """CREATE TABLE chunk_outputs_new (
                      item_id TEXT NOT NULL,
                      source_id TEXT NOT NULL DEFAULT 's1',
                      section_id TEXT NOT NULL,
                      chunk INTEGER NOT NULL,
                      text_hash TEXT NOT NULL,
                      output_json TEXT NOT NULL,
                      PRIMARY KEY (item_id, source_id, section_id, chunk, text_hash)
                    )"""
                )
                self.conn.execute(
                    """INSERT INTO chunk_outputs_new
                    (item_id, source_id, section_id, chunk, text_hash, output_json)
                    SELECT item_id, 's1', section_id, chunk, text_hash, output_json
                    FROM chunk_outputs"""
                )
                self.conn.execute("DROP TABLE chunk_outputs")
                self.conn.execute("ALTER TABLE chunk_outputs_new RENAME TO chunk_outputs")
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

        # 4. Backfill sources rows for legacy single-source items.
        legacy_items = self.conn.execute(
            """SELECT i.item_id, i.title, i.content_hash, i.scope_json, i.scope_draft_json
            FROM items i
            WHERE NOT EXISTS (SELECT 1 FROM sources s WHERE s.item_id = i.item_id)
              AND (i.content_hash IS NOT NULL
                   OR EXISTS (SELECT 1 FROM sections sec WHERE sec.item_id = i.item_id))"""
        ).fetchall()
        for row in legacy_items:
            self.conn.execute(
                """INSERT OR IGNORE INTO sources
                (item_id, source_id, title, content_hash, source_order, scope_json, scope_draft_json, added_at)
                VALUES (?, 's1', ?, ?, 0, ?, ?, '')""",
                (
                    row["item_id"],
                    row["title"],
                    row["content_hash"] or f"legacy:{row['item_id']}",
                    row["scope_json"],
                    row["scope_draft_json"],
                ),
            )

        # 5. Backfill source_id and source_title on legacy node source_spans.
        node_rows = self.conn.execute(
            "SELECT item_id, concept_key, source_spans_json FROM nodes"
        ).fetchall()
        source_titles: dict[tuple[str, str], str] = {
            (r["item_id"], r["source_id"]): r["title"]
            for r in self.conn.execute("SELECT item_id, source_id, title FROM sources").fetchall()
        }
        for row in node_rows:
            spans = json.loads(row["source_spans_json"])
            changed = False
            for span in spans:
                if "source_id" not in span:
                    span["source_id"] = "s1"
                    changed = True
                if "source_title" not in span:
                    span["source_title"] = source_titles.get((row["item_id"], span["source_id"]), "")
                    changed = True
            if changed:
                self.conn.execute(
                    "UPDATE nodes SET source_spans_json = ? WHERE item_id = ? AND concept_key = ?",
                    (json.dumps(spans), row["item_id"], row["concept_key"]),
                )

    def _migrate_delivered_bites(self) -> None:
        """Backfill delivered_bites for legacy topics that already have studied cards or an open bite."""
        from prometeo.textutil import FORK_LINE

        item_rows = self.conn.execute("SELECT item_id FROM items ORDER BY item_id").fetchall()
        for item_row in item_rows:
            item_id = item_row["item_id"]
            existing_keys = {
                r["concept_key"]
                for r in self.conn.execute(
                    "SELECT concept_key FROM delivered_bites WHERE item_id = ?", (item_id,)
                ).fetchall()
            }
            pending_row = self.conn.execute(
                "SELECT concept_key, kind, pending_phase, transcript_json FROM pending WHERE item_id = ?",
                (item_id,),
            ).fetchone()
            pending_key = None
            pending_messages: list[str] = []
            if pending_row is not None and pending_row["kind"] in {"new", "diagnostic", "review", "refresh"}:
                pending_key = pending_row["concept_key"]
                try:
                    transcript = json.loads(pending_row["transcript_json"])
                except Exception:  # noqa: BLE001
                    transcript = []
                for turn in transcript:
                    if turn.get("role") != "bite":
                        break
                    text = str(turn.get("text") or "").strip()
                    if text and text != FORK_LINE:
                        pending_messages.append(text)

            studied = self.conn.execute(
                """SELECT n.concept_key, n.title, n.principle,
                          (SELECT MIN(r.created_at) FROM reviews r
                           WHERE r.item_id = n.item_id AND r.concept_key = n.concept_key) AS first_reviewed_at
                FROM nodes n
                LEFT JOIN cards c ON c.concept_key = n.concept_key
                WHERE n.item_id = ?
                  AND (c.card_json IS NOT NULL OR n.concept_key = ?)
                ORDER BY COALESCE(first_reviewed_at, '9999'), n.rowid, n.concept_key""",
                (item_id, pending_key or ""),
            ).fetchall()
            for row in studied:
                key = row["concept_key"]
                if key in existing_keys:
                    continue
                msgs = pending_messages if key == pending_key else []
                self.record_delivered_bite(
                    item_id=item_id,
                    concept_key=key,
                    title=row["title"],
                    summary=row["principle"],
                    messages=msgs,
                    media=[],
                    delivered_at=row["first_reviewed_at"] or "",
                )
                existing_keys.add(key)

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
        """Return an existing single-source item matching content_hash, if any."""
        row = self.conn.execute(
            """SELECT i.* FROM items i
            JOIN sources s ON s.item_id = i.item_id
            WHERE s.content_hash = ?
              AND (SELECT count(*) FROM sources s2 WHERE s2.item_id = i.item_id) = 1
            LIMIT 1""",
            (content_hash,),
        ).fetchone()
        if row is not None:
            return self._item(row)
        row = self.conn.execute(
            "SELECT * FROM items WHERE content_hash = ? LIMIT 1", (content_hash,)
        ).fetchone()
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

    def insert_item(self, item_id: str, title: str, content_hash: str | None = None) -> None:
        self.conn.execute(
            """INSERT INTO items
            (item_id, title, content_hash, phase, scope_json, scope_draft_json,
             hidden_until, day_closed_until, diagnostic_queue_json)
            VALUES (?, ?, ?, 'SCOPING', NULL, NULL, NULL, NULL, NULL)""",
            (item_id, title, content_hash),
        )
        if content_hash is not None:
            self.conn.execute(
                """INSERT OR IGNORE INTO sources
                (item_id, source_id, title, content_hash, source_order, scope_json, scope_draft_json, added_at)
                VALUES (?, 's1', ?, ?, 0, NULL, NULL, '')""",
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

    # --- sources ---

    def _source(self, row: sqlite3.Row) -> dict:
        return {
            "item_id": row["item_id"],
            "source_id": row["source_id"],
            "title": row["title"],
            "content_hash": row["content_hash"],
            "order": row["source_order"],
            "scope": _loads(row["scope_json"], None),
            "scope_draft": _loads(row["scope_draft_json"], None),
            "added_at": row["added_at"],
        }

    def sources(self, item_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM sources WHERE item_id = ? ORDER BY source_order, source_id",
            (item_id,),
        ).fetchall()
        return [self._source(row) for row in rows]

    def source(self, item_id: str, source_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM sources WHERE item_id = ? AND source_id = ?",
            (item_id, source_id),
        ).fetchone()
        return self._source(row) if row else None

    def source_by_hash(self, item_id: str, content_hash: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM sources WHERE item_id = ? AND content_hash = ?",
            (item_id, content_hash),
        ).fetchone()
        return self._source(row) if row else None

    def next_source_id(self, item_id: str) -> str:
        rows = self.conn.execute(
            "SELECT source_id FROM sources WHERE item_id = ?", (item_id,)
        ).fetchall()
        highest = 0
        for row in rows:
            match = _SOURCE_NUM_RE.fullmatch(row["source_id"])
            if match:
                highest = max(highest, int(match.group(1)))
        return f"s{highest + 1}"

    def insert_source(
        self,
        item_id: str,
        source_id: str,
        title: str,
        content_hash: str,
        source_order: int | None = None,
        added_at: str = "",
    ) -> dict:
        if source_order is None:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(source_order), -1) AS mx FROM sources WHERE item_id = ?",
                (item_id,),
            ).fetchone()
            source_order = int(row["mx"]) + 1
        self.conn.execute(
            """INSERT INTO sources
            (item_id, source_id, title, content_hash, source_order, scope_json, scope_draft_json, added_at)
            VALUES (?, ?, ?, ?, ?, NULL, NULL, ?)""",
            (item_id, source_id, title, content_hash, source_order, added_at),
        )
        return self.source(item_id, source_id)

    def save_source_scope(
        self,
        item_id: str,
        source_id: str,
        scope: dict | None,
        scope_draft: dict | None,
    ) -> None:
        self.conn.execute(
            "UPDATE sources SET scope_json = ?, scope_draft_json = ? WHERE item_id = ? AND source_id = ?",
            (
                json.dumps(scope) if scope is not None else None,
                json.dumps(scope_draft) if scope_draft is not None else None,
                item_id,
                source_id,
            ),
        )

    def delete_source(self, item_id: str, source_id: str) -> None:
        self.conn.execute(
            "DELETE FROM sections WHERE item_id = ? AND source_id = ?", (item_id, source_id)
        )
        self.conn.execute(
            "DELETE FROM chunk_outputs WHERE item_id = ? AND source_id = ?", (item_id, source_id)
        )
        self.conn.execute(
            "DELETE FROM sources WHERE item_id = ? AND source_id = ?", (item_id, source_id)
        )

    def sync_item_scope_summary(self, item_id: str) -> None:
        """Keep legacy items.scope_json / scope_draft_json mirrored from sources."""
        sources = self.sources(item_id)
        if not sources:
            scope = None
            draft = None
        elif len(sources) == 1:
            scope = sources[0]["scope"]
            draft = sources[0]["scope_draft"]
        else:
            scoped = {s["source_id"]: s["scope"] for s in sources if s["scope"] is not None}
            drafts = {s["source_id"]: s["scope_draft"] for s in sources if s["scope_draft"] is not None}
            scope = {"mode": "multi", "sources": scoped} if scoped else None
            draft = {"mode": "multi", "sources": drafts} if drafts else None
        self.conn.execute(
            "UPDATE items SET scope_json = ?, scope_draft_json = ? WHERE item_id = ?",
            (
                json.dumps(scope) if scope is not None else None,
                json.dumps(draft) if draft is not None else None,
                item_id,
            ),
        )

    # --- sections & chunks ---

    def insert_sections(self, item_id: str, sections: list, source_id: str = "s1") -> None:
        self.conn.executemany(
            """INSERT INTO sections
            (item_id, source_id, section_id, parent_id, level, section_order, label, text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (item_id, source_id, s.section_id, s.parent_id, s.level, s.order, s.label, s.text)
                for s in sections
            ],
        )

    def sections(self, item_id: str, source_id: str | None = None) -> list[dict]:
        if source_id is not None:
            rows = self.conn.execute(
                """SELECT sec.*, COALESCE(src.title, '') AS source_title,
                          COALESCE(src.source_order, 0) AS source_order
                FROM sections sec
                LEFT JOIN sources src ON src.item_id = sec.item_id AND src.source_id = sec.source_id
                WHERE sec.item_id = ? AND sec.source_id = ?
                ORDER BY sec.section_order""",
                (item_id, source_id),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """SELECT sec.*, COALESCE(src.title, '') AS source_title,
                          COALESCE(src.source_order, 0) AS source_order
                FROM sections sec
                LEFT JOIN sources src ON src.item_id = sec.item_id AND src.source_id = sec.source_id
                WHERE sec.item_id = ?
                ORDER BY COALESCE(src.source_order, 0), sec.source_id, sec.section_order""",
                (item_id,),
            ).fetchall()
        return [
            {
                "source_id": row["source_id"],
                "source_title": row["source_title"],
                "source_order": row["source_order"],
                "section_id": row["section_id"],
                "parent_id": row["parent_id"],
                "level": row["level"],
                "order": row["section_order"],
                "label": row["label"],
                "text": row["text"],
            }
            for row in rows
        ]

    def put_chunk_output(
        self,
        item_id: str,
        section_id: str,
        chunk: int,
        text_hash: str,
        output: dict,
        source_id: str = "s1",
    ) -> None:
        self.conn.execute(
            """INSERT OR REPLACE INTO chunk_outputs
            (item_id, source_id, section_id, chunk, text_hash, output_json) VALUES (?, ?, ?, ?, ?, ?)""",
            (item_id, source_id, section_id, chunk, text_hash, json.dumps(output)),
        )

    def chunk_output(
        self,
        item_id: str,
        section_id: str,
        chunk: int,
        text_hash: str,
        source_id: str = "s1",
    ) -> dict | None:
        row = self.conn.execute(
            """SELECT output_json FROM chunk_outputs
            WHERE item_id=? AND source_id=? AND section_id=? AND chunk=? AND text_hash=?""",
            (item_id, source_id, section_id, chunk, text_hash),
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

    # --- delivered_bites & understanding_checks ---

    def _delivered_bite(self, row: sqlite3.Row) -> dict:
        return {
            "item_id": row["item_id"],
            "sub_id": row["sub_id"],
            "order": row["bite_order"],
            "concept_key": row["concept_key"],
            "title": row["title"],
            "summary": row["summary"],
            "messages": _loads(row["messages_json"], []),
            "media": _loads(row["media_json"], []),
            "delivered_at": row["delivered_at"],
        }

    def next_bite_sub_id(self, item_id: str) -> str:
        rows = self.conn.execute(
            "SELECT sub_id FROM delivered_bites WHERE item_id = ?", (item_id,)
        ).fetchall()
        highest = 0
        for row in rows:
            match = _BITE_SUB_ID_RE.fullmatch(row["sub_id"])
            if match:
                highest = max(highest, int(match.group(1)))
        return f"b{highest + 1}"

    def delivered_bites(self, item_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM delivered_bites WHERE item_id = ? ORDER BY bite_order, sub_id",
            (item_id,),
        ).fetchall()
        return [self._delivered_bite(row) for row in rows]

    def delivered_bite(self, item_id: str, sub_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM delivered_bites WHERE item_id = ? AND sub_id = ?",
            (item_id, sub_id),
        ).fetchone()
        return self._delivered_bite(row) if row else None

    def delivered_bite_by_concept(self, item_id: str, concept_key: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM delivered_bites WHERE item_id = ? AND concept_key = ?",
            (item_id, concept_key),
        ).fetchone()
        return self._delivered_bite(row) if row else None

    def resolve_delivered_bite(self, item_id: str, ref: str) -> dict | None:
        cleaned = str(ref or "").strip().strip("[]").strip()
        if not cleaned:
            return None
        low = cleaned.lower()
        if low.isdigit():
            found = self.delivered_bite(item_id, f"b{int(low)}")
            if found is not None:
                return found
        match = _BITE_SUB_ID_RE.fullmatch(low)
        if match:
            found = self.delivered_bite(item_id, f"b{int(match.group(1))}")
            if found is not None:
                return found
        found = self.delivered_bite(item_id, low)
        if found is not None:
            return found
        return self.delivered_bite_by_concept(item_id, low)

    def record_delivered_bite(
        self,
        *,
        item_id: str,
        concept_key: str,
        title: str,
        summary: str,
        messages: list[str],
        media: list[dict] | None = None,
        delivered_at: str = "",
        overwrite_content: bool = False,
    ) -> dict:
        existing = self.delivered_bite_by_concept(item_id, concept_key)
        clean_messages = [str(m) for m in (messages or []) if str(m).strip()]
        clean_media = list(media or [])
        if existing is not None:
            should_write_msgs = overwrite_content or (not existing["messages"] and bool(clean_messages))
            new_messages = clean_messages if should_write_msgs else existing["messages"]
            new_media = clean_media if should_write_msgs else existing["media"]
            new_title = title or existing["title"]
            new_summary = summary or existing["summary"]
            new_at = existing["delivered_at"] or delivered_at
            self.conn.execute(
                """UPDATE delivered_bites
                SET title = ?, summary = ?, messages_json = ?, media_json = ?, delivered_at = ?
                WHERE item_id = ? AND sub_id = ?""",
                (
                    new_title,
                    new_summary,
                    json.dumps(new_messages),
                    json.dumps(new_media),
                    new_at,
                    item_id,
                    existing["sub_id"],
                ),
            )
            return self.delivered_bite(item_id, existing["sub_id"])

        sub_id = self.next_bite_sub_id(item_id)
        row = self.conn.execute(
            "SELECT COALESCE(MAX(bite_order), -1) AS mx FROM delivered_bites WHERE item_id = ?",
            (item_id,),
        ).fetchone()
        order = int(row["mx"]) + 1
        self.conn.execute(
            """INSERT INTO delivered_bites
            (item_id, sub_id, bite_order, concept_key, title, summary, messages_json, media_json, delivered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                item_id,
                sub_id,
                order,
                concept_key,
                title,
                summary,
                json.dumps(clean_messages),
                json.dumps(clean_media),
                delivered_at,
            ),
        )
        return self.delivered_bite(item_id, sub_id)

    def update_delivered_bite_content(
        self,
        item_id: str,
        sub_id: str,
        messages: list[str],
        media: list[dict] | None = None,
    ) -> None:
        self.conn.execute(
            """UPDATE delivered_bites SET messages_json = ?, media_json = ?
            WHERE item_id = ? AND sub_id = ?""",
            (json.dumps(list(messages)), json.dumps(list(media or [])), item_id, sub_id),
        )

    def insert_understanding_check(self, row: dict) -> None:
        created_at = row["created_at"]
        created_str = iso(created_at) if isinstance(created_at, datetime) else str(created_at)
        self.conn.execute(
            """INSERT INTO understanding_checks
            (item_id, sub_id, concept_key, submission, evaluation_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (
                row["item_id"],
                row["sub_id"],
                row["concept_key"],
                row["submission"],
                json.dumps(row["evaluation"]),
                created_str,
            ),
        )

    def understanding_checks_for(self, item_id: str, concept_key: str | None = None) -> list[dict]:
        if concept_key is not None:
            rows = self.conn.execute(
                "SELECT * FROM understanding_checks WHERE item_id = ? AND concept_key = ? ORDER BY id",
                (item_id, concept_key),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM understanding_checks WHERE item_id = ? ORDER BY id",
                (item_id,),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "item_id": row["item_id"],
                "sub_id": row["sub_id"],
                "concept_key": row["concept_key"],
                "submission": row["submission"],
                "evaluation": _loads(row["evaluation_json"], {}),
                "created_at": parse_iso(row["created_at"]) if row["created_at"] else None,
            }
            for row in rows
        ]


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
