import base64
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from .errors import WebError

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
 task_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, title TEXT NOT NULL,
 archived INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS recent_projects ON projects(archived, updated_at DESC, task_id DESC);
CREATE TABLE IF NOT EXISTS flowgraph_layout (
 task_id TEXT NOT NULL, ir_id TEXT NOT NULL, block_id TEXT NOT NULL,
 x REAL NOT NULL, y REAL NOT NULL, PRIMARY KEY(task_id, ir_id, block_id));
CREATE TABLE IF NOT EXISTS task_views (task_id TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deleted_projects (task_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS workspace_state (
 task_id TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS run_history (
 id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, action TEXT NOT NULL,
 status TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS project_activity (
 task_id TEXT NOT NULL, event_key TEXT NOT NULL, occurred_at TEXT NOT NULL,
 PRIMARY KEY(task_id, event_key));
CREATE TABLE IF NOT EXISTS activity_baselines (task_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS automatic_titles (task_id TEXT PRIMARY KEY);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def activity_time(value):
    """Normalize actual source times for SQLite ordering; never use filesystem mtime."""
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None or date > datetime.now(timezone.utc):
            return None
        return date.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except ValueError:
        return None


class Repository:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.on_activity = None
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.row_factory = sqlite3.Row
            with db:
                yield db
        finally:
            db.close()

    def register(
        self, task_id, session_id, title, *, historical=False, auto_title=False
    ):
        with self.connect() as db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO projects VALUES(?,?,?,0,?)",
                (task_id, session_id, title, ""),
            ).rowcount
            if inserted and not historical:
                self._record(db, task_id, [("project-created", now())])
            if inserted and auto_title:
                db.execute(
                    "INSERT OR IGNORE INTO automatic_titles VALUES(?)", (task_id,)
                )

    def sync_title(self, task_id, title):
        """Mirror native OpenCode titles only for conversations using auto titles."""
        if not isinstance(title, str) or not title.strip():
            return
        with self.connect() as db:
            changed = db.execute(
                "UPDATE projects SET title=? WHERE task_id=? AND title<>? "
                "AND EXISTS(SELECT 1 FROM automatic_titles WHERE task_id=?)",
                (title.strip(), task_id, title.strip(), task_id),
            ).rowcount
        if changed and self.on_activity:
            self.on_activity(task_id, self.get(task_id))

    def automatic_title(self, task_id):
        with self.connect() as db:
            return (
                db.execute(
                    "SELECT 1 FROM automatic_titles WHERE task_id=?", (task_id,)
                ).fetchone()
                is not None
            )

    @staticmethod
    def _record(db, task_id, records):
        before = db.execute(
            "SELECT updated_at FROM projects WHERE task_id=?", (task_id,)
        ).fetchone()
        if before is None:
            return False
        # Previous versions touched every task on startup. Reset that untrustworthy
        # value exactly once; explicit edits and deduplicated source records survive.
        if db.execute(
            "INSERT OR IGNORE INTO activity_baselines VALUES(?)", (task_id,)
        ).rowcount:
            records = list(records) + [
                (f"run-history:{row['id']}", row["created_at"])
                for row in db.execute(
                    "SELECT id,created_at FROM run_history WHERE task_id=?", (task_id,)
                )
            ]
        for key, source_time in records:
            timestamp = activity_time(source_time)
            if timestamp and isinstance(key, str) and key:
                db.execute(
                    "INSERT OR IGNORE INTO project_activity VALUES(?,?,?)",
                    (task_id, key, timestamp),
                )
        timestamp = db.execute(
            "SELECT COALESCE(MAX(occurred_at),'') FROM project_activity WHERE task_id=?",
            (task_id,),
        ).fetchone()[0]
        if timestamp != before[0]:
            db.execute(
                "UPDATE projects SET updated_at=? WHERE task_id=?", (timestamp, task_id)
            )
        return timestamp != before[0]

    def reconcile_activity(self, task_id, records):
        with self.connect() as db:
            changed = self._record(db, task_id, records)
        if changed and self.on_activity:
            self.on_activity(task_id, self.get(task_id))
        return changed

    def activity(self, task_id, kind, *, event_key=None, occurred_at=None):
        return self.reconcile_activity(
            task_id, [(event_key or f"{kind}:{uuid4().hex}", occurred_at or now())]
        )

    def get(self, task_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM projects WHERE task_id=?", (task_id,)
            ).fetchone()
            return dict(row) if row else None

    def owns_session(self, session_id):
        with self.connect() as db:
            return (
                db.execute(
                    "SELECT 1 FROM projects WHERE session_id=? LIMIT 1", (session_id,)
                ).fetchone()
                is not None
            )

    def list(self):
        with self.connect() as db:
            return [
                dict(r)
                for r in db.execute("SELECT * FROM projects ORDER BY updated_at DESC")
            ]

    def recent_page(self, limit, before=None, archived=False):
        boundary = None
        if before:
            try:
                boundary = json.loads(base64.urlsafe_b64decode(before).decode())
                if (
                    not isinstance(boundary, list)
                    or len(boundary) != 2
                    or not all(isinstance(value, str) for value in boundary)
                ):
                    raise ValueError("Invalid recent cursor")
            except (ValueError, UnicodeError) as error:
                raise WebError(
                    "INVALID_CURSOR", "Invalid recent cursor", 400
                ) from error
        parameters = [int(archived)]
        condition = "archived=?"
        if boundary:
            condition += " AND (updated_at < ? OR (updated_at = ? AND task_id < ?))"
            parameters += [boundary[0], boundary[0], boundary[1]]
        with self.connect() as db:
            rows = db.execute(
                "SELECT task_id,title,updated_at FROM projects WHERE "
                + condition
                + " ORDER BY updated_at DESC,task_id DESC LIMIT ?",
                [*parameters, limit + 1],
            ).fetchall()
        page = rows[:limit]
        cursor = None
        if len(rows) > limit:
            last = page[-1]
            cursor = base64.urlsafe_b64encode(
                json.dumps([last["updated_at"], last["task_id"]]).encode()
            ).decode()
        return {
            "projects": [
                {"task_id": row["task_id"], "title": row["title"]} for row in page
            ],
            "next_before": cursor,
        }

    def view(self, task_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT value FROM task_views WHERE task_id=?", (task_id,)
            ).fetchone()
        try:
            return json.loads(row[0]) if row else None
        except ValueError:
            return None

    def save_view(self, task_id, value):
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO task_views VALUES(?,?)",
                (task_id, json.dumps(value)),
            )

    def update(self, task_id, **fields):
        with self.connect() as db:
            if fields.get("title") is not None:
                db.execute("DELETE FROM automatic_titles WHERE task_id=?", (task_id,))
            row = db.execute(
                "SELECT * FROM projects WHERE task_id=?", (task_id,)
            ).fetchone()
            changed = False
            for key, value in fields.items():
                if (
                    key in {"title", "archived"}
                    and value is not None
                    and row is not None
                    and row[key] != value
                ):
                    db.execute(
                        f"UPDATE projects SET {key}=? WHERE task_id=?", (value, task_id)
                    )
                    changed = True
            if changed:
                self._record(db, task_id, [(f"project-edited:{uuid4().hex}", now())])
        if changed and self.on_activity:
            self.on_activity(task_id, self.get(task_id))
        return changed

    def hidden(self, task_id):
        with self.connect() as db:
            return (
                db.execute(
                    "SELECT 1 FROM deleted_projects WHERE task_id=?", (task_id,)
                ).fetchone()
                is not None
            )

    def delete(self, task_id):
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO deleted_projects VALUES(?)", (task_id,))
            for table in (
                "projects",
                "task_views",
                "flowgraph_layout",
                "workspace_state",
                "run_history",
                "project_activity",
                "activity_baselines",
                "automatic_titles",
            ):
                db.execute(f"DELETE FROM {table} WHERE task_id=?", (task_id,))

    def layout(self, task_id, ir_id):
        with self.connect() as db:
            rows = db.execute(
                "SELECT block_id,x,y FROM flowgraph_layout WHERE task_id=? AND ir_id=?",
                (task_id, ir_id),
            )
            positions = {r["block_id"]: {"x": r["x"], "y": r["y"]} for r in rows}
            row = db.execute(
                "SELECT value FROM workspace_state WHERE task_id=?", (task_id,)
            ).fetchone()
            return {
                "ir_id": ir_id,
                "positions": positions,
                "workspace": json.loads(row[0]) if row else {},
            }

    def save_layout(self, task_id, value):
        with self.connect() as db:
            for block_id, position in value.positions.items():
                db.execute(
                    "INSERT OR REPLACE INTO flowgraph_layout VALUES(?,?,?,?,?)",
                    (task_id, value.ir_id, block_id, position.x, position.y),
                )
            row = db.execute(
                "SELECT value FROM workspace_state WHERE task_id=?", (task_id,)
            ).fetchone()
            workspace = json.loads(row[0]) if row else {}
            workspace.update(value.workspace)
            db.execute(
                "INSERT OR REPLACE INTO workspace_state VALUES(?,?)",
                (task_id, json.dumps(workspace)),
            )

    def copy_layout(self, task_id, old_id, new_id):
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO flowgraph_layout SELECT task_id,?,block_id,x,y FROM flowgraph_layout WHERE task_id=? AND ir_id=?",
                (new_id, task_id, old_id),
            )

    def run(self, task_id, action, status, detail):
        with self.connect() as db:
            if action in {"execute_final", "hardware_execute"}:
                db.execute(
                    "DELETE FROM run_history WHERE task_id=? AND action IN ('execute_final', 'hardware_execute')",
                    (task_id,),
                )
                # Runner owns one current report. The activity index stores only
                # its identity, never another full or historical report.
                detail = {
                    key: detail[key]
                    for key in ("run_id", "report_id", "mode")
                    if key in detail
                }
                detail["report_path"] = (
                    "runner/report.json" if detail.get("report_id") else None
                )
            timestamp = now()
            cursor = db.execute(
                "INSERT INTO run_history(task_id,action,status,detail,created_at) VALUES(?,?,?,?,?)",
                (task_id, action, status, json.dumps(detail), timestamp),
            )
            changed = self._record(
                db, task_id, [(f"run-history:{cursor.lastrowid}", timestamp)]
            )
        if changed and self.on_activity:
            self.on_activity(task_id, self.get(task_id))

    def history(self, task_id):
        with self.connect() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM run_history WHERE task_id=? ORDER BY id DESC LIMIT 50",
                    (task_id,),
                )
            ]
