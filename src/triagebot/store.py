# SPDX-License-Identifier: Apache-2.0
"""SQLite persistence: Slack items, processed events, account links, pending triage."""

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    team_id TEXT NOT NULL,
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    channel TEXT NOT NULL,
    ts TEXT NOT NULL,
    owned INTEGER NOT NULL,
    phase TEXT NOT NULL,
    controller TEXT NOT NULL,
    minimized INTEGER NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (team_id, key)
);
CREATE TABLE IF NOT EXISTS events (
    team_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    PRIMARY KEY (team_id, event_id)
);
CREATE TABLE IF NOT EXISTS links (
    team_id TEXT NOT NULL,
    slack_user TEXT NOT NULL,
    github_login TEXT NOT NULL,
    refresh_token_enc BLOB NOT NULL,
    PRIMARY KEY (team_id, slack_user)
);
CREATE TABLE IF NOT EXISTS pending (
    team_id TEXT NOT NULL,
    key TEXT NOT NULL,
    channel TEXT NOT NULL,
    thread_ts TEXT NOT NULL,
    due TEXT NOT NULL,
    PRIMARY KEY (team_id, key)
);
CREATE TABLE IF NOT EXISTS pending_seen (
    team_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    key TEXT NOT NULL,
    thread_ts TEXT,
    due TEXT,
    PRIMARY KEY (team_id, event_id)
);
"""


def issue_key(repo: str, number: int) -> str:
    """An issue item's key; `repo` is spelled as in the config."""
    return f"issue:{repo}#{number}"


@dataclass
class Item:
    key: str  # issue_key(repo, n) or "run:<run_id>"
    kind: Literal["issue", "run"]
    channel: str
    ts: str
    owned: bool  # TriageBot posted it, so it can edit it
    phase: str  # see status.py
    controller: str  # "bot" or a Slack user ID
    minimized: bool
    data: dict  # render inputs


@dataclass
class Link:
    slack_user: str
    github_login: str
    refresh_token_enc: bytes


@dataclass
class PendingTriage:
    key: str
    channel: str
    thread_ts: str
    due: datetime


def _to_text(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    # Fixed-width UTC text so lexicographic order equals chronological order.
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _from_text(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


class Store:
    """Items and pending triage outside `channel_id` (the configured channel)
    are never returned, so a retired channel receives nothing."""

    def __init__(self, path: str, team_id: str, channel_id: str):
        self._team = team_id
        self._channel = channel_id
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS items_by_ts ON items (team_id, channel, ts)"
            )
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def get_item(self, key: str) -> Item | None:
        with self._lock:
            row = self._db.execute(
                "SELECT key, kind, channel, ts, owned, phase, controller, minimized, data "
                "FROM items WHERE team_id = ? AND key = ? AND channel = ?",
                (self._team, key, self._channel),
            ).fetchone()
        return None if row is None else self._item_from_row(row)

    def get_item_by_ts(self, channel: str, ts: str) -> Item | None:
        with self._lock:
            row = self._db.execute(
                "SELECT key, kind, channel, ts, owned, phase, controller, minimized, data "
                "FROM items WHERE team_id = ? AND channel = ? AND ts = ?",
                (self._team, channel, ts),
            ).fetchone()
        return None if row is None else self._item_from_row(row)

    def items_with_data(self, name: str) -> list[Item]:
        """Items whose data has a `name` entry."""
        with self._lock:
            rows = self._db.execute(
                "SELECT key, kind, channel, ts, owned, phase, controller, minimized, data "
                "FROM items WHERE team_id = ? AND channel = ? "
                "AND json_extract(data, ?) IS NOT NULL ORDER BY key",
                (self._team, self._channel, f'$."{name}"'),
            ).fetchall()
        return [self._item_from_row(r) for r in rows]

    @staticmethod
    def _item_from_row(row: tuple) -> Item:
        return Item(
            key=row[0],
            kind=row[1],
            channel=row[2],
            ts=row[3],
            owned=bool(row[4]),
            phase=row[5],
            controller=row[6],
            minimized=bool(row[7]),
            data=json.loads(row[8]),
        )

    def put_item(self, item: Item) -> None:
        with self._lock, self._db:
            self._put_item(item)

    def put_item_taking_pending(self, item: Item, note: Callable[[bool], None]) -> None:
        """In one transaction: take the item's pending request, tell `note`
        whether there was one (it may change the item), and save the item."""
        with self._lock, self._db:
            found = self._db.execute(
                "DELETE FROM pending WHERE team_id = ? AND key = ? AND channel = ? "
                "RETURNING 1",
                (self._team, item.key, self._channel),
            ).fetchall()
            note(bool(found))
            self._put_item(item)

    def _put_item(self, item: Item) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO items "
            "(team_id, key, kind, channel, ts, owned, phase, controller, minimized, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self._team,
                item.key,
                item.kind,
                item.channel,
                item.ts,
                int(item.owned),
                item.phase,
                item.controller,
                int(item.minimized),
                json.dumps(item.data),
            ),
        )

    def claim_event(self, event_id: str) -> bool:
        """Return True the first time an event ID is seen, False afterwards."""
        with self._lock, self._db:
            try:
                self._db.execute(
                    "INSERT INTO events (team_id, event_id) VALUES (?, ?)",
                    (self._team, event_id),
                )
            except sqlite3.IntegrityError:
                return False
        return True

    def has_event(self, event_id: str) -> bool:
        """True if the event ID has been recorded (claimed); records nothing."""
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM events WHERE team_id = ? AND event_id = ?",
                (self._team, event_id),
            ).fetchone()
        return row is not None

    def put_link(self, link: Link) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO links "
                "(team_id, slack_user, github_login, refresh_token_enc) "
                "VALUES (?, ?, ?, ?)",
                (
                    self._team,
                    link.slack_user,
                    link.github_login,
                    link.refresh_token_enc,
                ),
            )

    def get_link(self, slack_user: str) -> Link | None:
        with self._lock:
            row = self._db.execute(
                "SELECT slack_user, github_login, refresh_token_enc "
                "FROM links WHERE team_id = ? AND slack_user = ?",
                (self._team, slack_user),
            ).fetchone()
        if row is None:
            return None
        return Link(row[0], row[1], bytes(row[2]))

    def slack_user_for(self, github_login: str) -> str | None:
        """A Slack user linked to this GitHub login, if any."""
        with self._lock:
            row = self._db.execute(
                "SELECT slack_user FROM links WHERE team_id = ? "
                "AND github_login = ? COLLATE NOCASE ORDER BY slack_user LIMIT 1",
                (self._team, github_login),
            ).fetchone()
        return row[0] if row else None

    def delete_link(self, slack_user: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM links WHERE team_id = ? AND slack_user = ?",
                (self._team, slack_user),
            )

    def add_pending(self, p: PendingTriage) -> None:
        due = _to_text(p.due)
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO pending (team_id, key, channel, thread_ts, due) "
                "VALUES (?, ?, ?, ?, ?)",
                (self._team, p.key, p.channel, p.thread_ts, due),
            )

    def see_pending(self, event_id: str, key: str) -> None:
        """Record which pending request `key` had when `event_id` was first
        seen; a later call for the same event keeps the first record."""
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO pending_seen "
                "(team_id, event_id, key, thread_ts, due) "
                "SELECT ?, ?, ?, p.thread_ts, p.due FROM (SELECT 1) "
                "LEFT JOIN pending p ON p.team_id = ? AND p.key = ? AND p.channel = ?",
                (self._team, event_id, key, self._team, key, self._channel),
            )

    def take_seen_pending(self, event_id: str) -> None:
        """Clear the pending request see_pending recorded for `event_id`, if
        it is still the one waiting; a request that replaced it stays."""
        with self._lock, self._db:
            row = self._db.execute(
                "DELETE FROM pending_seen WHERE team_id = ? AND event_id = ? "
                "RETURNING key, thread_ts, due",
                (self._team, event_id),
            ).fetchone()
            if row is None or row[1] is None:
                return
            self._db.execute(
                "DELETE FROM pending WHERE team_id = ? AND key = ? "
                "AND thread_ts = ? AND due = ?",
                (self._team, row[0], row[1], row[2]),
            )

    def clear_pending(self, key: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM pending WHERE team_id = ? AND key = ?",
                (self._team, key),
            )

    def due_pending(self, now: datetime) -> list[PendingTriage]:
        cutoff = _to_text(now)
        with self._lock:
            rows = self._db.execute(
                "SELECT key, channel, thread_ts, due FROM pending "
                "WHERE team_id = ? AND channel = ? AND due <= ? ORDER BY due, key",
                (self._team, self._channel, cutoff),
            ).fetchall()
        return [PendingTriage(r[0], r[1], r[2], _from_text(r[3])) for r in rows]
