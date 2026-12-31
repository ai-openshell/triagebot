# SPDX-License-Identifier: Apache-2.0
import pytest

from triagebot.slack_markdown import to_github_markdown

LINKED = {"U0000000001": "octo-dev"}


@pytest.mark.parametrize(
    ("slack", "github"),
    [
        ("a &lt;b&gt; &amp;amp; *c*", "a <b> &amp; *c*"),
        (
            "<https://example.com/a?x=1&amp;y=2|the docs>",
            "[the docs](https://example.com/a?x=1&y=2)",
        ),
        ("see <https://example.com>", "see https://example.com"),
        (
            "<https://example.slack.com/archives/C0000000000/p1|this thread> "
            "<https://example.slack.com/archives/C0000000000/p1>",
            "this thread a Slack link",
        ),
        (
            "see `https://example.slack.com/archives/C0000000000/p1` or "
            "<slack://channel?team=T0000000000&amp;id=C0000000000|the channel> "
            "(slack://channel?team=T0000000000&id=C0000000000)",
            "see `a Slack link` or the channel (a Slack link)",
        ),
        (
            "<https://slack.com.example.test/guide|the guide> "
            "`https://slack.com.example.test/guide`",
            "[the guide](https://slack.com.example.test/guide) "
            "`https://slack.com.example.test/guide`",
        ),
        ("ask <@U0000000001>", "ask @octo-dev"),
        ("ask <@U0000000002>", "ask a maintainer"),
        ("in <#C0000000000|design> or <#C0000000001>", "in #design or a channel"),
        ("<!here>", "here"),
        ("<!subteam^S0000000000|@triagers> <!subteam^S0000000000>", "triagers a group"),
    ],
)
def test_to_github_markdown(slack, github):
    assert to_github_markdown(slack, LINKED.get) == github
