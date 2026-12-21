# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
from types import MappingProxyType

import pytest

from tests.fakes import FakeSlack
from triagebot.config import Config
from triagebot.finder import find_message
from triagebot.slack_port import RateLimited

CH = "C0000000000"
KEY = "example-org/example#7"
OWN = "B0000000000"
WEBHOOK = "B0000000001"


def _cfg() -> Config:
    return Config(
        team_id="T0000000000",
        channel_id=CH,
        app_id="A0000000000",
        bot_id="B0000000000",
        webhook_bot_ids=("B0000000001",),
        org="example-org",
        repos=("example",),
        workflows=MappingProxyType({}),
        github_client_id="client",
        reactions=MappingProxyType({}),
        db_path=":memory:",
        pubsub_subscription="projects/example-project/subscriptions/s",
    )


def _msg(ts: str, **kw) -> dict:
    return {"ts": ts, "text": f"card {KEY}", **kw}


def test_find_matches_webhook_bot_via_bots_info():
    slack = FakeSlack()
    slack.bot_apps["B0000000009"] = "A0000000000"
    slack.seed_message(CH, _msg("1.1", bot_id="B0000000009"))
    assert find_message(slack, CH, KEY, _cfg(), {}) == "1.1"


def test_find_matches_listed_webhook_bot_without_lookup():
    slack = FakeSlack()
    slack.seed_message(CH, _msg("1.1", bot_id=WEBHOOK))
    assert find_message(slack, CH, KEY, _cfg(), {}) == "1.1"
    assert not [c for c in slack.calls if c[0] == "bot_app_id"]


def test_find_never_matches_own_posts():
    slack = FakeSlack()
    # bots.info maps the bot's own ID to the app, yet its posts never match.
    slack.bot_apps[OWN] = "A0000000000"
    slack.seed_message(CH, _msg("1.1", bot_id=WEBHOOK))
    slack.seed_message(CH, _msg("1.2", bot_id=OWN))
    assert find_message(slack, CH, KEY, _cfg(), {}) == "1.1"
    assert not [c for c in slack.calls if c[0] == "bot_app_id"]


def test_find_returns_none_when_only_own_post_matches():
    slack = FakeSlack()
    slack.bot_apps[OWN] = "A0000000000"
    slack.seed_message(CH, _msg("1.1", bot_id=OWN))
    assert find_message(slack, CH, KEY, _cfg(), {}) is None


def test_find_matches_key_in_attachments():
    slack = FakeSlack()
    slack.seed_message(
        CH,
        {
            "ts": "1.1",
            "text": "x",
            "bot_id": WEBHOOK,
            "attachments": [{"blocks": [{"text": {"text": KEY}}]}],
        },
    )
    assert find_message(slack, CH, KEY, _cfg(), {}) == "1.1"


def test_find_returns_newest_match():
    slack = FakeSlack()
    slack.seed_message(CH, _msg("1.1", bot_id=WEBHOOK))
    slack.seed_message(CH, _msg("1.2", bot_id=WEBHOOK))
    assert find_message(slack, CH, KEY, _cfg(), {}) == "1.2"


def test_find_ignores_matching_text_from_a_person():
    slack = FakeSlack()
    slack.seed_message(CH, _msg("1.1", user="U0000000000"))
    assert find_message(slack, CH, KEY, _cfg(), {}) is None


def test_find_ignores_other_app():
    slack = FakeSlack()
    slack.bot_apps["B0000000009"] = "A0000000009"
    slack.seed_message(CH, _msg("1.1", bot_id="B0000000009"))
    assert find_message(slack, CH, KEY, _cfg(), {}) is None


def test_find_ignores_thread_replies():
    slack = FakeSlack()
    slack.seed_message(CH, _msg("1.2", bot_id=WEBHOOK, thread_ts="1.1"))
    assert find_message(slack, CH, KEY, _cfg(), {}) is None


def test_find_ignores_key_in_other_fields():
    slack = FakeSlack()
    slack.seed_message(
        CH, {"ts": "1.1", "text": "x", "bot_id": WEBHOOK, "username": KEY}
    )
    assert find_message(slack, CH, KEY, _cfg(), {}) is None


RUN = "https://github.com/example-org/example/actions/runs/123/attempts/1"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"<{RUN}|run>", "1.1"),
        (f"<{RUN}>", "1.1"),
        (f"{RUN}", "1.1"),
        (f"{RUN}0", None),
        (f"{RUN}x", None),
    ],
)
def test_find_key_must_end_at_a_boundary(text, expected):
    slack = FakeSlack()
    slack.seed_message(CH, {"ts": "1.1", "text": text, "bot_id": WEBHOOK})
    assert find_message(slack, CH, RUN, _cfg(), {}) == expected


def test_find_ignores_person_message_that_also_carries_a_bot_id_of_another_app():
    slack = FakeSlack()
    slack.bot_apps["B0000000009"] = "A0000000009"
    slack.seed_message(CH, _msg("1.1", bot_id="B0000000009", user="U0000000000"))
    assert find_message(slack, CH, KEY, _cfg(), {}) is None


def test_find_survives_bots_info_error_for_one_bot():
    slack = FakeSlack()
    slack.seed_message(CH, _msg("1.1", bot_id=WEBHOOK))
    slack.seed_message(CH, _msg("1.2", bot_id="B0000000008"))  # unknown to bots.info
    cache: dict[str, str | None] = {}
    assert find_message(slack, CH, KEY, _cfg(), cache) == "1.1"
    assert cache == {"B0000000008": None}


def test_find_propagates_rate_limit_from_bots_info():
    slack = FakeSlack()
    slack.seed_message(CH, _msg("1.1", bot_id="B0000000008"))
    slack.fail_next("bot_app_id", RateLimited(5))
    with pytest.raises(RateLimited):
        find_message(slack, CH, KEY, _cfg(), {})


def test_find_caches_bots_info():
    slack = FakeSlack()
    slack.bot_apps["B0000000009"] = "A0000000009"
    slack.seed_message(CH, _msg("1.1", bot_id="B0000000009"))
    slack.seed_message(CH, _msg("1.2", bot_id="B0000000009"))
    cache: dict[str, str | None] = {}
    find_message(slack, CH, KEY, _cfg(), cache)
    find_message(slack, CH, KEY, _cfg(), cache)
    assert len([c for c in slack.calls if c[0] == "bot_app_id"]) == 1
    assert cache == {"B0000000009": "A0000000009"}
