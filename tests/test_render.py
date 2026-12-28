# SPDX-License-Identifier: Apache-2.0
import re

import pytest

from triagebot.render import issue_card, link, markdown_reply, run_notice
from triagebot.status import BAR_HEX

ITEM = {
    "repo": "openshell",
    "number": 6767,
    "title": "Sandbox fails to start",
    "author": "octocat",
    "labels": ["bug", "state:triage-needed"],
    "body_excerpt": "It crashes.\nOn start.",
    "url": "https://github.com/example-org/openshell/issues/6767",
}

RUN = {
    "workflow": "Release",
    "tag": "v1.2.3",
    "attempt": 2,
    "outcome": "failed",
    "failed_jobs": ["build-linux", "test-<mac>"],
    "url": "https://github.com/example-org/openshell/actions/runs/1",
}


def _texts(msg):
    return [
        b["text"]["text"] if b["type"] == "section" else b["elements"][0]["text"]
        for b in msg.attachments[0]["blocks"]
    ]


def test_issue_card_full_has_bar_color_and_status():
    msg = issue_card(ITEM, "red", "triage running", minimized=False)
    assert msg.attachments[0]["color"] == BAR_HEX["red"]
    texts = _texts(msg)
    assert (
        "*<https://github.com/example-org/openshell/issues/6767|openshell#6767>  "
        "Sandbox fails to start*" in texts[0]
    )
    joined = "\n".join(texts)
    assert "Opened by @octocat" in joined
    assert "!date" not in joined
    assert "bug" in joined
    assert "> It crashes.\n> On start." in joined
    assert "Status: triage running" in joined
    assert msg.text == "openshell#6767 Sandbox fails to start — triage running"
    assert "<" not in msg.text


def test_link_over_500_characters_is_plain_text():
    url = "https://github.com/example-org/openshell/issues/" + "1" * 460
    assert len(url) > 500
    assert link(url, "run") == "run"
    near = "https://github.com/example-org/openshell/issues/" + "1" * 452
    assert len(near) == 500
    assert link(near, "run") == f"<{near}|run>"


def test_issue_card_with_overlong_url_is_never_cut_mid_link():
    item = {**ITEM, "url": "https://github.com/example-org/x/issues/" + "9" * 3000}
    msg = issue_card(item, "red", "triage running", minimized=False)
    header = _texts(msg)[0]
    assert "<https://" not in header
    assert header.startswith("*openshell#6767  Sandbox fails to start*")


def test_issue_card_minimized_is_one_section():
    msg = issue_card(ITEM, "green", "accepted by @maint", minimized=True)
    blocks = msg.attachments[0]["blocks"]
    assert len(blocks) == 1
    assert blocks[0]["type"] == "section"
    assert blocks[0]["text"]["type"] == "mrkdwn"
    assert blocks[0]["text"]["text"].endswith(" · accepted by @maint")
    assert msg.attachments[0]["color"] == BAR_HEX["green"]


def test_card_mentions_the_actor_in_text_and_links_the_handle_on_the_card():
    item = {**ITEM, "actor": "maint", "actor_slack": "U0000000000"}
    for minimized in (True, False):
        msg = issue_card(item, "green", "accepted by @maint", minimized=minimized)
        assert msg.text.endswith(" — accepted by <@U0000000000>")
        last = _texts(msg)[-1]
        assert last.endswith("accepted by <https://github.com/maint|@maint>")
        assert "<@" not in last


def test_card_without_a_slack_user_keeps_the_handle_in_text():
    msg = issue_card({**ITEM, "actor": "maint"}, "green", "accepted by @maint", True)
    assert msg.text.endswith(" — accepted by @maint")
    assert _texts(msg)[0].endswith("accepted by <https://github.com/maint|@maint>")


@pytest.mark.parametrize(
    ("actor", "slack"),
    [("a|b", "U0000000000"), ("<!here>", "U0000000000"), ("maint", "!channel")],
)
def test_card_never_builds_markup_from_a_malformed_actor(actor, slack):
    item = {**ITEM, "actor": actor, "actor_slack": slack}
    msg = issue_card(item, "green", f"accepted by @{actor}", minimized=True)
    assert "<@" not in msg.text and "<!" not in msg.text
    assert "<!" not in _texts(msg)[0]


def test_card_escapes_angle_brackets_in_title():
    item = {**ITEM, "title": "<script> & more"}
    msg = issue_card(item, "red", "triage running", minimized=False)
    text = _texts(msg)[0]
    assert "&lt;script&gt; &amp; more" in text
    assert "<script>" not in text


def test_card_non_github_url_is_not_linked():
    item = {**ITEM, "url": "https://evil.example/x"}
    msg = issue_card(item, "red", "triage running", minimized=False)
    assert "evil.example" not in _texts(msg)[0]
    assert "openshell#6767" in _texts(msg)[0]


def test_card_truncates_long_body():
    item = {**ITEM, "body_excerpt": "x" * 5000}
    msg = issue_card(item, "red", "triage running", minimized=False)
    assert all(len(t) <= 3000 for t in _texts(msg))


def test_run_notice_failed_lists_jobs_and_mentions():
    msg = run_notice(RUN, "red", ["<@U0000000000>"], minimized=False)
    assert msg.attachments[0]["color"] == BAR_HEX["red"]
    text = "\n".join(_texts(msg))
    assert ":x: OpenShell Release v1.2.3 failed (attempt 2)" in text
    assert "• build-linux" in text
    assert "• test-&lt;mac&gt;" in text
    assert "<https://github.com/example-org/openshell/actions/runs/1|" in text
    assert "<@U0000000000>" in text


def test_run_notice_passed_has_no_mentions():
    item = {**RUN, "outcome": "passed", "failed_jobs": []}
    msg = run_notice(item, "green", ["<@U0000000000>"], minimized=False)
    text = "\n".join(_texts(msg))
    assert ":white_check_mark: OpenShell Release v1.2.3 passed (attempt 2)" in text
    assert "<@U0000000000>" not in text


def test_run_notice_minimized_is_first_line_only():
    msg = run_notice(RUN, "red", ["<@U0000000000>"], minimized=True)
    blocks = msg.attachments[0]["blocks"]
    assert len(blocks) == 1
    text = blocks[0]["text"]["text"]
    assert "\n" not in text
    assert ":x:" in text
    assert "build-linux" not in text
    assert "<@U0000000000>" not in text


def test_markdown_reply_converts_links_bold_headers():
    out = markdown_reply(
        "Triage", "# Heading\nSee [docs](https://example.com/a) and **bold**."
    )
    assert out.startswith("*Triage*\n")
    assert "*Heading*" in out
    assert "<https://example.com/a|docs>" in out
    assert "*bold*" in out
    assert "**" not in out


def test_markdown_reply_neutralizes_channel_mention():
    out = markdown_reply("T", "hey <!channel> and @channel <!here>")
    assert "<!channel>" not in out
    assert "&lt;!channel&gt;" in out
    assert "<!here>" not in out


def test_markdown_reply_javascript_link_stays_plain():
    out = markdown_reply("T", "[click](javascript:alert(1))")
    assert out == "*T*\n[click](javascript:alert(1))"


def test_markdown_reply_does_not_rewrite_inside_link_target():
    out = markdown_reply("T", "[t](https://example.com/a**b**c)")
    assert out == "*T*\n<https://example.com/a**b**c|t>"


def test_text_fallback_cannot_ping():
    item = {**ITEM, "title": "<!channel> hi"}
    msg = issue_card(item, "red", "<!here>", minimized=False)
    assert "<" not in msg.text
    assert "&lt;!channel&gt;" in msg.text
    run = {**RUN, "tag": "<!here>", "workflow": "<@U0000000000>"}
    notice = run_notice(run, "red", [], minimized=False)
    assert "<" not in notice.text


def test_card_untrusted_fields_cannot_ping():
    item = {
        **ITEM,
        "author": "<!channel>",
        "labels": ["<@U0000000000>"],
        "body_excerpt": "<!channel> <@U0000000000>",
    }
    msg = issue_card(item, "red", "triage running", minimized=False)
    joined = "\n".join(_texts(msg))
    assert "<!channel>" not in joined
    assert "<@" not in joined


def test_card_does_not_double_escape():
    item = {**ITEM, "title": "a & b"}
    text = _texts(issue_card(item, "red", "s", minimized=False))[0]
    assert "a &amp; b" in text
    assert "&amp;amp;" not in text


def test_card_truncation_never_splits_an_entity():
    item = {**ITEM, "body_excerpt": "<" * 5000}
    msg = issue_card(item, "red", "triage running", minimized=False)
    for text in _texts(msg):
        assert len(text) <= 3000
        assert not re.search(r"&(?!(?:amp|lt|gt);)", text)
    assert any(t.endswith("…") for t in _texts(msg))


def test_card_long_title_keeps_closing_bold():
    item = {**ITEM, "title": "<" * 5000}
    header = _texts(issue_card(item, "red", "s", minimized=False))[0]
    assert len(header) <= 3000
    assert header.endswith("*")
    assert not re.search(r"&(?!(?:amp|lt|gt);)", header)


def test_run_notice_long_job_list_keeps_mention_whole():
    item = {**RUN, "failed_jobs": [f"job-{i}-" + "x" * 50 for i in range(500)]}
    msg = run_notice(item, "red", ["<@U0000000000>"], minimized=False)
    text = _texts(msg)[0]
    assert len(text) <= 3000
    assert text.startswith(":x: OpenShell Release v1.2.3 failed")
    assert text.endswith("<@U0000000000>")


def test_card_url_with_whitespace_is_not_linked():
    item = {**ITEM, "url": "https://github.com/a b|c>d"}
    text = _texts(issue_card(item, "red", "s", minimized=False))[0]
    assert "<https" not in text
    assert "openshell#6767" in text
    item = {**ITEM, "url": "https://github.com/a\nb"}
    assert "<https" not in _texts(issue_card(item, "red", "s", minimized=False))[0]


def test_card_url_with_pipe_or_gt_is_not_linked():
    for url in ("https://github.com/a|b", "https://github.com/a>b"):
        item = {**ITEM, "url": url}
        assert "<https" not in _texts(issue_card(item, "red", "s", minimized=False))[0]


def test_every_mrkdwn_object_is_verbatim_and_explicit_links_survive():
    item = {
        **ITEM,
        "title": "See https://example.com/x and #general",
        "body_excerpt": "More at https://example.com/y",
    }
    run = {**RUN, "failed_jobs": ["https://example.com/z"]}
    for msg in (
        issue_card(item, "red", "triage running", minimized=False),
        issue_card(item, "red", "triage running", minimized=True),
        run_notice(run, "red", ["<!subteam^S0000000000>"], minimized=False),
        run_notice(run, "red", [], minimized=True),
    ):
        objects = [
            b["text"] if b["type"] == "section" else b["elements"][0]
            for b in msg.attachments[0]["blocks"]
        ]
        assert objects and all(o["verbatim"] is True for o in objects)
    card = "\n".join(_texts(issue_card(item, "red", "s", minimized=False)))
    assert "<https://github.com/example-org/openshell/issues/6767|" in card
    assert "<https://example.com" not in card
    notice = "\n".join(
        _texts(run_notice(run, "red", ["<!subteam^S0000000000>"], False))
    )
    assert "<!subteam^S0000000000>" in notice
    assert "<https://github.com/example-org/openshell/actions/runs/1|run>" in notice
