# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from triagebot.store import Item, Link, PendingTriage, Store

TEAM_A = "T0000000000"
TEAM_B = "T0000000001"


def make_item(**overrides) -> Item:
    fields = {
        "key": "issue:example/repo#1",
        "kind": "issue",
        "channel": "C0000000000",
        "ts": "1700000000.000100",
        "owned": True,
        "phase": "triaging",
        "controller": "bot",
        "minimized": False,
        "data": {"title": "Example", "labels": ["bug"]},
    }
    fields.update(overrides)
    return Item(**fields)


def db(tmp_path: Path) -> str:
    return str(tmp_path / "store.db")


def test_item_roundtrip(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    assert store.get_item("issue:example/repo#1") is None
    item = make_item()
    store.put_item(item)
    assert store.get_item(item.key) == item
    updated = make_item(phase="done", minimized=True, controller="U0000000000")
    store.put_item(updated)
    assert store.get_item(item.key) == updated


def test_claim_event_once(tmp_path):
    path = db(tmp_path)
    store = Store(path, TEAM_A)
    assert store.claim_event("Ev1") is True
    assert store.claim_event("Ev1") is False
    assert Store(path, TEAM_A).claim_event("Ev1") is False


def test_has_event_reads_without_claiming(tmp_path):
    path = db(tmp_path)
    store = Store(path, TEAM_A)
    assert store.has_event("Ev1") is False
    assert store.has_event("Ev1") is False  # reading does not record it
    assert store.claim_event("Ev1") is True
    assert store.has_event("Ev1") is True
    assert Store(path, TEAM_B).has_event("Ev1") is False


def test_team_isolation(tmp_path):
    path = db(tmp_path)
    a = Store(path, TEAM_A)
    b = Store(path, TEAM_B)
    a.put_item(make_item())
    assert b.get_item("issue:example/repo#1") is None
    assert a.claim_event("Ev1") is True
    assert b.claim_event("Ev1") is True
    a.put_link(Link("U0000000000", "octocat", b"tok", datetime(2030, 1, 1, tzinfo=UTC)))
    assert b.get_link("U0000000000") is None
    a.add_pending(
        PendingTriage("k", "C0000000000", "1.1", datetime(2020, 1, 1, tzinfo=UTC))
    )
    assert b.due_pending(datetime(2030, 1, 1, tzinfo=UTC)) == []


def test_link_roundtrip_and_delete(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    assert store.get_link("U0000000000") is None
    link = Link(
        "U0000000000", "octocat", b"\x00\x01enc", datetime(2030, 1, 1, tzinfo=UTC)
    )
    store.put_link(link)
    assert store.get_link("U0000000000") == link
    link2 = Link("U0000000000", "hubot", b"new", datetime(2031, 1, 1, tzinfo=UTC))
    store.put_link(link2)
    assert store.get_link("U0000000000") == link2
    store.delete_link("U0000000000")
    assert store.get_link("U0000000000") is None


def test_due_pending_returns_only_past_due(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    store.add_pending(
        PendingTriage("late", "C0000000000", "3.3", now - timedelta(minutes=1))
    )
    store.add_pending(
        PendingTriage("early", "C0000000000", "2.2", now - timedelta(hours=1))
    )
    store.add_pending(
        PendingTriage("future", "C0000000000", "4.4", now + timedelta(minutes=1))
    )
    store.add_pending(PendingTriage("exact", "C0000000000", "5.5", now))
    assert [p.key for p in store.due_pending(now)] == ["early", "late", "exact"]
    store.clear_pending("early")
    assert [p.key for p in store.due_pending(now)] == ["late", "exact"]


def test_add_pending_replaces_same_key(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    store.add_pending(PendingTriage("k", "C0000000000", "1.1", now))
    store.add_pending(PendingTriage("k", "C0000000000", "9.9", now))
    due = store.due_pending(now)
    assert len(due) == 1
    assert due[0].thread_ts == "9.9"


def test_datetimes_are_aware_utc(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    local = timezone(timedelta(hours=5))
    store.add_pending(
        PendingTriage("k", "C0000000000", "1.1", datetime(2026, 1, 1, 5, tzinfo=local))
    )
    (got,) = store.due_pending(datetime(2026, 1, 1, tzinfo=UTC))
    assert got.due == datetime(2026, 1, 1, tzinfo=UTC)
    assert got.due.utcoffset() == timedelta(0)


def test_naive_datetimes_rejected(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    naive = datetime(2026, 1, 1)
    with pytest.raises(ValueError):
        store.add_pending(PendingTriage("k", "C0000000000", "1.1", naive))
    with pytest.raises(ValueError):
        store.put_link(Link("U0000000000", "octocat", b"x", naive))
    with pytest.raises(ValueError):
        store.due_pending(naive)


def test_get_item_by_ts_roundtrip(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    item = make_item()
    store.put_item(item)
    assert store.get_item_by_ts(item.channel, item.ts) == item


def test_get_item_by_ts_unknown_returns_none(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    store.put_item(make_item())
    assert store.get_item_by_ts("C0000000000", "9.9") is None
    assert store.get_item_by_ts("C0000000001", "1700000000.000100") is None


def test_get_item_by_ts_respects_team(tmp_path):
    path = db(tmp_path)
    a = Store(path, TEAM_A)
    b = Store(path, TEAM_B)
    item = make_item()
    a.put_item(item)
    assert b.get_item_by_ts(item.channel, item.ts) is None


def test_get_item_by_ts_follows_updated_ts(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    store.put_item(make_item())
    moved = make_item(ts="1700000001.000200")
    store.put_item(moved)
    assert store.get_item_by_ts("C0000000000", "1700000000.000100") is None
    assert store.get_item_by_ts("C0000000000", "1700000001.000200") == moved


def test_close_is_idempotent(tmp_path):
    store = Store(db(tmp_path), TEAM_A)
    store.close()
    store.close()


def test_delete_and_clear_respect_team(tmp_path):
    path = db(tmp_path)
    a = Store(path, TEAM_A)
    b = Store(path, TEAM_B)
    when = datetime(2020, 1, 1, tzinfo=UTC)
    a.put_link(Link("U0000000000", "octocat", b"tok", when))
    a.add_pending(PendingTriage("k", "C0000000000", "1.1", when))
    b.delete_link("U0000000000")
    b.clear_pending("k")
    assert a.get_link("U0000000000") is not None
    assert [p.key for p in a.due_pending(when)] == ["k"]
