# SPDX-License-Identifier: Apache-2.0
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from triagebot.github import (
    AuthExpired,
    DeviceCode,
    GitHubClient,
    GitHubError,
    NotFound,
    SlowDown,
    TokenSet,
)

API = "https://api.github.com"
NOW = datetime(2026, 1, 1, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures" / "MAINTAINERS.md"
MAINTAINER_LOGINS = {
    "example-maintainer-1",
    "example-maintainer-2",
    "example-maintainer-3",
    "example-one",
    "example-two",
}


class Clock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def gh(clock):
    with httpx.Client() as http:
        yield GitHubClient("example-org", "cid", "csecret", http, now=clock)


@respx.mock
def test_device_flow_pending_then_token(gh):
    respx.post("https://github.com/login/device/code").respond(
        json={
            "device_code": "dc",
            "user_code": "ABCD-1234",
            "verification_uri": "https://github.com/login/device",
            "expires_in": 900,
            "interval": 5,
        }
    )
    route = respx.post("https://github.com/login/oauth/access_token")
    route.side_effect = [
        httpx.Response(200, json={"error": "authorization_pending"}),
        httpx.Response(200, json={"error": "slow_down"}),
        httpx.Response(
            200,
            json={
                "access_token": "at",
                "expires_in": 28800,
                "refresh_token": "rt",
                "refresh_token_expires_in": 15811200,
            },
        ),
    ]
    code = gh.start_device_flow()
    assert code.user_code == "ABCD-1234"
    assert code.interval == 5
    assert gh.poll_device_flow(code.device_code) is None
    with pytest.raises(SlowDown):
        gh.poll_device_flow(code.device_code)
    ts = gh.poll_device_flow(code.device_code)
    assert ts.access_token == "at"
    assert ts.refresh_token == "rt"
    assert ts.expires_at == NOW + timedelta(seconds=28800)
    body = route.calls[0].request.content.decode()
    assert "urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Adevice_code" in body
    assert route.calls[0].request.headers["accept"] == "application/json"


@respx.mock
@pytest.mark.parametrize("error", ["expired_token", "access_denied"])
def test_poll_terminal_errors_raise_auth_expired(gh, error):
    respx.post("https://github.com/login/oauth/access_token").respond(
        json={"error": error}
    )
    with pytest.raises(AuthExpired):
        gh.poll_device_flow("dc")


@respx.mock
def test_refresh_posts_refresh_grant(gh):
    route = respx.post("https://github.com/login/oauth/access_token").respond(
        json={
            "access_token": "at2",
            "expires_in": 100,
            "refresh_token": "rt2",
            "refresh_token_expires_in": 200,
        }
    )
    ts = gh.refresh("rt1")
    assert ts.refresh_token == "rt2"
    body = route.calls[0].request.content.decode()
    assert "grant_type=refresh_token" in body
    assert "client_secret=csecret" in body


@respx.mock
def test_refresh_bad_token_raises_auth_expired(gh):
    respx.post("https://github.com/login/oauth/access_token").respond(
        json={"error": "bad_refresh_token", "error_description": "secret-ish"}
    )
    with pytest.raises(AuthExpired) as exc:
        gh.refresh("rt1")
    assert "rt1" not in str(exc.value)


@respx.mock
def test_can_triage_true_for_triage_and_push_false_for_pull(gh):
    route = respx.get(f"{API}/repos/example-org/repo")
    route.respond(json={"permissions": {"pull": True, "triage": True}})
    assert gh.can_triage("tok", "repo") is True
    assert route.calls[0].request.headers["authorization"] == "Bearer tok"
    assert route.calls[0].request.headers["x-github-api-version"] == "2022-11-28"
    route.respond(json={"permissions": {"pull": True, "push": True}})
    assert gh.can_triage("tok", "repo") is True
    route.respond(json={"permissions": {"pull": True, "triage": False, "push": False}})
    assert gh.can_triage("tok", "repo") is False
    route.respond(json={})
    assert gh.can_triage("tok", "repo") is False


@respx.mock
def test_whoami(gh):
    respx.get(f"{API}/user").respond(json={"login": "example-maintainer-1"})
    assert gh.whoami("tok") == "example-maintainer-1"


@respx.mock
def test_maintainers_parses_openshell_table(gh):
    route = respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text=FIXTURE.read_text()
    )
    got = gh.maintainers("repo")
    assert got == MAINTAINER_LOGINS
    assert "maintainers" not in got
    req = route.calls[0].request
    assert req.url.params["ref"] == "main"
    assert req.headers["accept"] == "application/vnd.github.raw+json"
    assert "authorization" not in req.headers


@respx.mock
def test_maintainers_asks_github_every_time_and_reuses_only_on_304(gh):
    route = respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md")
    route.respond(text=FIXTURE.read_text(), headers={"ETag": '"v1"'})
    first = gh.maintainers("repo")
    route.respond(304)
    assert gh.maintainers("repo") == first
    assert route.call_count == 2
    assert route.calls[1].request.headers["if-none-match"] == '"v1"'


@respx.mock
@pytest.mark.parametrize(
    "answer",
    [
        {"status_code": 500},
        {"status_code": 404},
        {"text": "# Maintainers\n"},
        {"text": "| Name | GitHub ID |\n| --- | --- |\n"},
    ],
)
def test_maintainers_never_serves_an_old_list_when_github_fails(gh, answer):
    route = respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md")
    route.respond(text=FIXTURE.read_text(), headers={"ETag": '"v1"'})
    gh.maintainers("repo")
    route.respond(**answer)
    with pytest.raises(GitHubError):
        gh.maintainers("repo")
    # The failure also drops the copy a later 304 could have revived.
    route.respond(304)
    with pytest.raises(GitHubError):
        gh.maintainers("repo")


@respx.mock
def test_maintainers_updated_list_replaces_the_old_one(gh):
    route = respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md")
    route.respond(text=FIXTURE.read_text(), headers={"ETag": '"v1"'})
    gh.maintainers("repo")
    route.respond(
        text="| Name | GitHub ID |\n| --- | --- |\n"
        "| A | [@example-one](https://github.com/example-one) |\n",
        headers={"ETag": '"v2"'},
    )
    assert gh.maintainers("repo") == {"example-one"}


@respx.mock
def test_maintainers_failure_without_cache_raises(gh):
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(500)
    with pytest.raises(GitHubError):
        gh.maintainers("repo")


@respx.mock
def test_maintainers_401_is_github_error_not_auth_expired(gh):
    # The fetch carries no user token, so a 401 says nothing about the user's.
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(401)
    with pytest.raises(GitHubError) as exc:
        gh.maintainers("repo")
    assert not isinstance(exc.value, AuthExpired)
    assert exc.value.status == 401


def test_token_and_device_code_reprs_hide_secrets():
    tokens = TokenSet(
        access_token="access-secret",
        expires_at=NOW,
        refresh_token="refresh-secret",
    )
    code = DeviceCode(
        device_code="device-secret",
        user_code="ABCD-1234",
        verification_uri="https://github.com/login/device",
        interval=5,
        expires_in=900,
    )
    assert "access-secret" not in repr(tokens)
    assert "refresh-secret" not in repr(tokens)
    assert "device-secret" not in repr(code)
    assert "ABCD-1234" in repr(code)


@respx.mock
def test_maintainers_without_any_login_raises(gh):
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text="# Maintainers\n"
    )
    with pytest.raises(GitHubError):
        gh.maintainers("repo")


@respx.mock
def test_is_pull_request_true_when_pull_request_key_present(gh):
    route = respx.get(f"{API}/repos/example-org/repo/issues/7")
    route.respond(json={"number": 7, "pull_request": {"url": "x"}})
    assert gh.is_pull_request("tok", "repo", 7) is True
    route.respond(json={"number": 7})
    assert gh.is_pull_request("tok", "repo", 7) is False


@respx.mock
def test_remove_label_404_ok(gh):
    route = respx.delete(
        f"{API}/repos/example-org/repo/issues/7/labels/state%3Atriage-needed"
    )
    route.respond(404)
    gh.remove_label("tok", "repo", 7, "state:triage-needed")
    route.respond(200, json=[])
    gh.remove_label("tok", "repo", 7, "state:triage-needed")
    route.respond(403)
    with pytest.raises(GitHubError) as exc:
        gh.remove_label("tok", "repo", 7, "state:triage-needed")
    assert exc.value.status == 403


@respx.mock
def test_add_labels_posts_labels(gh):
    route = respx.post(f"{API}/repos/example-org/repo/issues/7/labels").respond(
        200, json=[]
    )
    gh.add_labels("tok", "repo", 7, ["a", "b"])
    assert json.loads(route.calls[0].request.content) == {"labels": ["a", "b"]}


@respx.mock
def test_401_raises_auth_expired(gh):
    respx.get(f"{API}/user").respond(401, json={"message": "Bad credentials"})
    with pytest.raises(AuthExpired):
        gh.whoami("tok-secret")


@respx.mock
def test_error_does_not_leak_token_or_body(gh):
    respx.get(f"{API}/user").respond(500, text="body-with-tok-secret")
    with pytest.raises(GitHubError) as exc:
        gh.whoami("tok-secret")
    assert "tok-secret" not in str(exc.value)
    assert "body-with" not in str(exc.value)


# --- input validation and edge cases ---


@respx.mock
@pytest.mark.parametrize(
    "repo",
    [
        "../../user",
        "..",
        ".",
        "x/issues/1/labels/foo",
        "a?b=c",
        "a#frag",
        "",
        "a b",
        "a%2e",
    ],
)
def test_bad_repo_rejected_before_any_request(gh, repo):
    with pytest.raises(ValueError):
        gh.can_triage("tok", repo)
    with pytest.raises(ValueError):
        gh.is_pull_request("tok", repo, 1)
    with pytest.raises(ValueError):
        gh.remove_label("tok", repo, 1, "x")
    with pytest.raises(ValueError):
        gh.add_labels("tok", repo, 1, ["x"])
    with pytest.raises(ValueError):
        gh.maintainers(repo)
    assert respx.calls.call_count == 0


@respx.mock
@pytest.mark.parametrize("number", [0, -1, True, "1", 1.0, None])
def test_bad_number_rejected_before_any_request(gh, number):
    with pytest.raises(ValueError):
        gh.is_pull_request("tok", "repo", number)
    with pytest.raises(ValueError):
        gh.remove_label("tok", "repo", number, "x")
    with pytest.raises(ValueError):
        gh.add_labels("tok", "repo", number, ["x"])
    assert respx.calls.call_count == 0


@respx.mock
def test_maintainers_only_from_first_table(gh):
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text=FIXTURE.read_text()
    )
    got = gh.maintainers("repo")
    assert "someone" not in got
    assert "retired-one" not in got
    assert got == MAINTAINER_LOGINS


@respx.mock
def test_maintainers_no_table_raises(gh):
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text="# Maintainers\n\nThanks [@someone](https://github.com/someone).\n"
    )
    with pytest.raises(GitHubError):
        gh.maintainers("repo")


@respx.mock
def test_maintainers_rejects_invalid_login_shapes(gh):
    text = (
        "| Name | GitHub ID |\n| --- | --- |\n"
        "| A | [@good-one](https://github.com/good-one) |\n"
        "| B | [@-bad](https://github.com/-bad) |\n"
        "| C | [@bad-](https://github.com/bad-) |\n"
        "| D | [@bad--x](https://github.com/bad--x) |\n"
        "| E | [@a](https://github.com/other) |\n"
    )
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text=text
    )
    assert gh.maintainers("repo") == {"good-one"}


@respx.mock
def test_maintainers_reads_only_the_github_id_column_of_a_three_column_table(gh):
    text = (
        "| Name | GitHub ID | Company/Organization |\n| --- | --- | --- |\n"
        "| [@name-cell](https://github.com/name-cell) "
        "| [@example-one](https://github.com/example-one) "
        "| [@company-cell](https://github.com/company-cell) |\n"
        "| B | [@example-two](https://github.com/example-two) | Example |\n"
        "\nThanks [@someone](https://github.com/someone).\n"
    )
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text=text
    )
    assert gh.maintainers("repo") == {"example-one", "example-two"}


@respx.mock
def test_whoami_lowercases_login(gh):
    respx.get(f"{API}/user").respond(json={"login": "Example-Maintainer-2"})
    assert gh.whoami("tok") == "example-maintainer-2"


@respx.mock
def test_refresh_other_oauth_error_is_github_error_not_auth_expired(gh):
    respx.post("https://github.com/login/oauth/access_token").respond(
        json={"error": "incorrect_client_credentials"}
    )
    with pytest.raises(GitHubError):
        gh.refresh("rt1")


@respx.mock
def test_refresh_http_401_is_auth_expired(gh):
    respx.post("https://github.com/login/oauth/access_token").respond(401)
    with pytest.raises(AuthExpired):
        gh.refresh("rt1")


@respx.mock
def test_poll_other_error_is_github_error(gh):
    respx.post("https://github.com/login/oauth/access_token").respond(
        json={"error": "incorrect_device_code"}
    )
    with pytest.raises(GitHubError):
        gh.poll_device_flow("dc")


@respx.mock
def test_transport_error_leaves_no_context_or_cause(gh):
    respx.get(f"{API}/user").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(GitHubError) as exc:
        gh.whoami("tok-secret")
    assert exc.value.__context__ is None and exc.value.__cause__ is None


@respx.mock
def test_oauth_transport_error_leaves_no_context_or_cause(gh):
    respx.post("https://github.com/login/oauth/access_token").mock(
        side_effect=httpx.ConnectError("boom")
    )
    with pytest.raises(GitHubError) as exc:
        gh.refresh("rt-secret")
    assert exc.value.__context__ is None and exc.value.__cause__ is None


@respx.mock
@pytest.mark.parametrize("missing", ["refresh_token", "expires_in"])
def test_token_response_without_expiry_fields_is_clear_error(gh, missing):
    body = {
        "access_token": "at",
        "expires_in": 100,
        "refresh_token": "rt",
        "refresh_token_expires_in": 200,
    }
    del body[missing]
    respx.post("https://github.com/login/oauth/access_token").respond(json=body)
    with pytest.raises(GitHubError) as exc:
        gh.refresh("rt1")
    assert "expiration" in str(exc.value)


@respx.mock
def test_device_code_401_is_github_error(gh):
    respx.post("https://github.com/login/device/code").respond(401)
    with pytest.raises(GitHubError) as exc:
        gh.start_device_flow()
    assert exc.value.status == 401


@respx.mock
def test_poll_401_is_github_error(gh):
    respx.post("https://github.com/login/oauth/access_token").respond(401)
    with pytest.raises(GitHubError) as exc:
        gh.poll_device_flow("dc")
    assert exc.value.status == 401


@respx.mock
@pytest.mark.parametrize("header", ["|Name|GitHub ID|", "| name | github id |"])
def test_maintainers_header_spacing_and_case(gh, header):
    text = (
        f"{header}\n|---|---|\n"
        "| A | [@example-maintainer-1](https://github.com/example-maintainer-1) |\n"
    )
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text=text
    )
    assert gh.maintainers("repo") == {"example-maintainer-1"}


@respx.mock
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"error": "slow_down", "interval": 10}, 10),
        ({"error": "slow_down"}, None),
        ({"error": "slow_down", "interval": "evil"}, None),
        ({"error": "slow_down", "interval": -5}, None),
        ({"error": "slow_down", "interval": 0}, None),
        ({"error": "slow_down", "interval": 5.5}, None),
        ({"error": "slow_down", "interval": True}, None),
        ({"error": "slow_down", "interval": 10**9}, 60),
    ],
)
def test_poll_slow_down_raises_with_bounded_interval(gh, body, expected):
    respx.post("https://github.com/login/oauth/access_token").respond(json=body)
    with pytest.raises(SlowDown) as exc:
        gh.poll_device_flow("dc")
    assert exc.value.interval == expected
    assert not isinstance(exc.value, (GitHubError, AuthExpired))
    assert "evil" not in str(exc.value)


@respx.mock
def test_poll_authorization_pending_still_none(gh):
    respx.post("https://github.com/login/oauth/access_token").respond(
        json={"error": "authorization_pending", "interval": 10}
    )
    assert gh.poll_device_flow("dc") is None


@respx.mock
def test_is_pull_request_404_is_not_found(gh):
    respx.get(f"{API}/repos/example-org/repo/issues/7").respond(404)
    with pytest.raises(NotFound) as exc:
        gh.is_pull_request("tok", "repo", 7)
    assert exc.value.status == 404
    assert isinstance(exc.value, GitHubError)
    assert exc.value.__context__ is None


@respx.mock
def test_maintainers_column_survives_blank_cells_and_escaped_pipes(gh):
    text = (
        "| Name | GitHub ID | Notes |\n|---|---|---|\n"
        "|| [@example-one](https://github.com/example-one) ||\n"
        "| A \\| B | [@example-two](https://github.com/example-two) | x \\| y |\n"
        "| [@name-cell](https://github.com/name-cell) \\| C | | "
        "[@notes-cell](https://github.com/notes-cell) |\n"
    )
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text=text
    )
    assert gh.maintainers("repo") == {"example-one", "example-two"}


def _maintainers_from(gh, text):
    respx.get(f"{API}/repos/example-org/repo/contents/MAINTAINERS.md").respond(
        text=text
    )
    return gh.maintainers("repo")


@respx.mock
def test_maintainers_body_rows_without_leading_pipe(gh):
    text = (
        "| Name | GitHub ID |\n| --- | --- |\n"
        "A | [@example-one](https://github.com/example-one) |\n"
        "B | [@example-two](https://github.com/example-two)\n"
    )
    assert _maintainers_from(gh, text) == {"example-one", "example-two"}


@respx.mock
def test_maintainers_table_without_outer_pipes(gh):
    text = (
        "  Name | GitHub ID | Notes\n  :--- | :---: | ---:\n"
        "A | [@example-one](https://github.com/example-one) | x\n"
        "[@name-cell](https://github.com/name-cell) | "
        "[@example-two](https://github.com/example-two) | y\n"
    )
    assert _maintainers_from(gh, text) == {"example-one", "example-two"}


@respx.mock
def test_maintainers_mixed_piped_and_unpiped_rows_keep_every_maintainer(gh):
    text = (
        "Name | GitHub ID |\n|--- | ---\n"
        "| A | [@example-one](https://github.com/example-one) |\n"
        "B | [@example-two](https://github.com/example-two) |\n"
        "| C | [@example-three](https://github.com/example-three)\n"
        "   D | [@example-four](https://github.com/example-four)\n"
    )
    assert _maintainers_from(gh, text) == {
        "example-one",
        "example-two",
        "example-three",
        "example-four",
    }


@respx.mock
def test_maintainers_short_row_yields_no_login_from_another_column(gh):
    text = (
        "| Name | GitHub ID |\n| --- | --- |\n"
        "| [@name-cell](https://github.com/name-cell) |\n"
        "[@also-name](https://github.com/also-name) |\n"
        "| A | [@example-one](https://github.com/example-one) |\n"
    )
    assert _maintainers_from(gh, text) == {"example-one"}


@respx.mock
def test_maintainers_table_ends_at_blank_line_and_prose_is_not_a_table(gh):
    text = (
        "Logins go in the A | GitHub ID column, see "
        "[@someone](https://github.com/someone).\n\n"
        "| Name | GitHub ID |\n| --- | --- |\n"
        "| A | [@example-one](https://github.com/example-one) |\n"
        "\n"
        "Thanks | [@someone](https://github.com/someone) | too\n"
        "B | [@other](https://github.com/other)\n"
    )
    assert _maintainers_from(gh, text) == {"example-one"}


@respx.mock
@pytest.mark.parametrize(
    "ending",
    ["## Emeritus | x", "> B | [@other](https://github.com/other)", "- B | x"],
)
def test_maintainers_table_ends_at_another_block(gh, ending):
    text = (
        "| Name | GitHub ID |\n| --- | --- |\n"
        "| A | [@example-one](https://github.com/example-one) |\n"
        f"{ending}\n"
        "| B | [@other](https://github.com/other) |\n"
    )
    assert _maintainers_from(gh, text) == {"example-one"}


@respx.mock
def test_maintainers_header_needs_a_matching_delimiter_row(gh):
    text = (
        "| Name | GitHub ID |\n"
        "| A | [@other](https://github.com/other) |\n"
        "\n"
        "| Name | GitHub ID |\n| --- |\n"
        "| B | [@other-two](https://github.com/other-two) |\n"
        "\n"
        "| Name | GitHub ID |\n| --- | --- |\n"
        "| C | [@example-one](https://github.com/example-one) |\n"
    )
    assert _maintainers_from(gh, text) == {"example-one"}
