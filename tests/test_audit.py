# SPDX-License-Identifier: Apache-2.0
import json
import logging

from triagebot.audit import audit, set_bot_id


def test_audit_writes_one_json_line(caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    set_bot_id("B0000000000")
    audit("posted_card", user="U0000000000", channel="C0000000000", correlation_id="e1")
    records = [r for r in caplog.records if r.name == "triagebot.audit"]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    assert json.loads(records[0].getMessage()) == {
        "action": "posted_card",
        "user": "U0000000000",
        "bot_id": "B0000000000",
        "channel": "C0000000000",
        "correlation_id": "e1",
    }


def test_audit_bot_id_defaults_to_empty(caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    audit("posted_card", user=None, channel="C0000000000", correlation_id="e1")
    (record,) = caplog.records
    assert json.loads(record.getMessage())["bot_id"] == ""


def test_audit_user_may_be_none(caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    audit("ignored_unknown_item", user=None, channel="C0000000000", correlation_id="e2")
    (record,) = caplog.records
    assert json.loads(record.getMessage())["user"] is None


def test_audit_status_is_recorded_only_when_given(caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    audit(
        "github_error",
        user=None,
        channel="C0000000000",
        correlation_id="e3",
        status=403,
    )
    audit("github_error", user=None, channel="C0000000000", correlation_id="e4")
    first, second = (json.loads(r.message) for r in caplog.records)
    assert first["status"] == 403
    assert "status" not in second
