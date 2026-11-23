"""Read saved conversation pages without depending on a running Agent process."""

import base64
import json
import sqlite3
from contextlib import closing

from .errors import WebError


class SavedHistory:
    def __init__(self, settings, repository=None):
        self.root = settings.root
        self.repository = repository
        self.database = settings.root / ".cache/opencode-data/opencode/opencode.db"

    def page(self, session_id, *, limit, before=None):
        boundary = None
        if before:
            try:
                if not before.startswith("history-"):
                    raise ValueError("Unknown history cursor")
                boundary = json.loads(base64.urlsafe_b64decode(before[8:]))
                if (
                    not isinstance(boundary, list)
                    or len(boundary) != 2
                    or type(boundary[0]) is not int
                    or not isinstance(boundary[1], str)
                ):
                    raise ValueError("Invalid history cursor")
            except (ValueError, UnicodeError) as error:
                raise WebError(
                    "INVALID_CURSOR", "Invalid saved history cursor", 400
                ) from error
        with closing(
            sqlite3.connect(
                self.database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2
            )
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            session = db.execute(
                "SELECT directory FROM session WHERE id=?", (session_id,)
            ).fetchone()
            owned = (
                self.repository.owns_session(session_id)
                if self.repository is not None
                else session and session["directory"] == str(self.root)
            )
            if not session or not owned:
                raise WebError(
                    "SESSION_MISSING",
                    "Saved conversation not found in this workspace",
                    404,
                )
            where, values = "session_id=?", [session_id]
            if boundary:
                where += " AND (time_created < ? OR (time_created = ? AND id < ?))"
                values += [boundary[0], boundary[0], boundary[1]]
            rows = db.execute(
                "SELECT id,time_created,data FROM message WHERE "
                + where
                + " ORDER BY time_created DESC,id DESC LIMIT ?",
                [*values, limit + 1],
            ).fetchall()
            page = rows[:limit]
            cursor = None
            if len(rows) > limit:
                last = page[-1]
                cursor = (
                    "history-"
                    + base64.urlsafe_b64encode(
                        json.dumps([last["time_created"], last["id"]]).encode()
                    ).decode()
                )
            messages = []
            for row in reversed(page):
                info = {
                    **json.loads(row["data"]),
                    "id": row["id"],
                    "sessionID": session_id,
                }
                # Project only the fields shown by the UI; tool bodies can be megabytes.
                parts = db.execute(
                    """
                    SELECT id, CASE json_extract(data,'$.type')
                      WHEN 'text' THEN json_object('type','text','text',json_extract(data,'$.text'),
                                                   'synthetic',json_extract(data,'$.synthetic'))
                      WHEN 'reasoning' THEN json_object('type','reasoning','text','','time',json_extract(data,'$.time'))
                      WHEN 'tool' THEN json_object('type','tool','tool',json_extract(data,'$.tool'),
                        'state',json_object('status',json_extract(data,'$.state.status'),
                          'time',json_extract(data,'$.state.time'),'error',json_extract(data,'$.state.error'),
                          'input',json_object('description',json_extract(data,'$.state.input.description'),
                                             'subagent_type',json_extract(data,'$.state.input.subagent_type')),
                          'metadata',json_object('sessionId',json_extract(data,'$.state.metadata.sessionId'))))
                      END AS data
                    FROM part WHERE message_id=? AND session_id=?
                      AND json_extract(data,'$.type') IN ('text','tool','reasoning')
                    ORDER BY id
                """,
                    (row["id"], session_id),
                ).fetchall()
                messages.append(
                    {
                        "info": info,
                        "parts": [
                            {**json.loads(part["data"]), "id": part["id"]}
                            for part in parts
                        ],
                    }
                )
            return messages, cursor
