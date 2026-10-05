import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
 task_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, title TEXT NOT NULL,
 archived INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS flowgraph_layout (
 task_id TEXT NOT NULL, ir_id TEXT NOT NULL, block_id TEXT NOT NULL,
 x REAL NOT NULL, y REAL NOT NULL, PRIMARY KEY(task_id, ir_id, block_id));
CREATE TABLE IF NOT EXISTS deleted_projects (task_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS workspace_state (
 task_id TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS run_history (
 id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, action TEXT NOT NULL,
 status TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def now():
    return datetime.now(timezone.utc).isoformat()


class Repository:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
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

    def register(self, task_id, session_id, title):
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO projects VALUES(?,?,?,0,?)",
                (task_id, session_id, title, now()),
            )

    def get(self, task_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM projects WHERE task_id=?", (task_id,)
            ).fetchone()
            return dict(row) if row else None

    def list(self):
        with self.connect() as db:
            return [
                dict(r)
                for r in db.execute("SELECT * FROM projects ORDER BY updated_at DESC")
            ]

    def update(self, task_id, **fields):
        with self.connect() as db:
            for key, value in fields.items():
                if key in {"title", "archived"} and value is not None:
                    db.execute(
                        f"UPDATE projects SET {key}=? WHERE task_id=?", (value, task_id)
                    )
            db.execute(
                "UPDATE projects SET updated_at=? WHERE task_id=?", (now(), task_id)
            )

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
                "flowgraph_layout",
                "workspace_state",
                "run_history",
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
            db.execute(
                "INSERT INTO run_history(task_id,action,status,detail,created_at) VALUES(?,?,?,?,?)",
                (task_id, action, status, json.dumps(detail), now()),
            )

    def history(self, task_id):
        with self.connect() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM run_history WHERE task_id=? ORDER BY id DESC LIMIT 50",
                    (task_id,),
                )
            ]
