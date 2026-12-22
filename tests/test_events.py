# SPDX-License-Identifier: Apache-2.0
import json
import re
import tomllib
from pathlib import Path

import pytest

from triagebot.events import InvalidEvent, decode, event_type
from triagebot.gen.triagebot.v1 import envelope_pb2

FIXTURES = Path(__file__).parent.parent / "fixtures" / "events"


def _base(**payload) -> dict:
    return {
        "schema_version": 1,
        "id": "evt-1",
        "ordering_key": "issue:openshell#6767",
        "sent_at": "2026-12-21T12:00:00Z",
        **payload,
    }


def _raw(obj: dict) -> bytes:
    return json.dumps(obj).encode()


def _triage_text(markdown: str) -> dict:
    return _base(
        issue_triage_report={
            "issue": {"repo": "openshell", "number": 6767},
            "triage_id": "t-1",
            "markdown": markdown,
        }
    )


def test_decodes_every_fixture():
    files = sorted(FIXTURES.glob("*.json"))
    assert len(files) == 10
    for path in files:
        env = decode(path.read_bytes())
        head, _, rest = path.stem.partition("_")
        assert event_type(env) == f"{head}.{rest}"


def test_rejects_unknown_field():
    with pytest.raises(InvalidEvent):
        decode(_raw({**_base(run_failed={"repo": "openshell"}), "bogus": 1}))


def test_rejects_invalid_json():
    with pytest.raises(InvalidEvent):
        decode(b"{not json")


def test_rejects_missing_payload():
    with pytest.raises(InvalidEvent):
        decode(_raw(_base()))


def test_rejects_schema_version_2():
    obj = _base(run_failed={"repo": "openshell"})
    obj["schema_version"] = 2
    with pytest.raises(InvalidEvent):
        decode(_raw(obj))


def test_rejects_empty_id():
    obj = _base(run_failed={"repo": "openshell"})
    obj["id"] = ""
    with pytest.raises(InvalidEvent):
        decode(_raw(obj))


@pytest.mark.parametrize(
    "sent_at",
    [
        None,
        "",
        "not a time",
        "2026-12-21",
        "2026-12-21T12:00:00",
        "20261221T120000Z",
        "2026-13-21T12:00:00Z",
        "2026-12-21T25:00:00Z",
    ],
)
def test_rejects_missing_or_invalid_sent_at(sent_at):
    obj = _valid()
    if sent_at is None:
        del obj["sent_at"]
    else:
        obj["sent_at"] = sent_at
    with pytest.raises(InvalidEvent) as exc:
        decode(_raw(obj))
    assert str(exc.value) == "sent_at is not an RFC 3339 time"


@pytest.mark.parametrize(
    "sent_at",
    ["2026-12-21T12:00:00Z", "2026-12-21T12:00:00.123456+01:00"],
)
def test_accepts_rfc3339_sent_at(sent_at):
    obj = _valid()
    obj["sent_at"] = sent_at
    assert decode(_raw(obj)).sent_at == sent_at


@pytest.mark.parametrize(
    "event_id",
    ["has space", "a/b", "x" * 129, "line\nbreak", "é"],
)
def test_rejects_unsafe_id(event_id):
    obj = _valid()
    obj["id"] = event_id
    with pytest.raises(InvalidEvent) as exc:
        decode(_raw(obj))
    assert str(exc.value) == "id has characters or length outside the allowed set"


@pytest.mark.parametrize(
    "event_id", ["6f1c2a10-0001-4a00-8000-000000000001", "a.b:c_d-e", "x" * 128]
)
def test_accepts_safe_id(event_id):
    obj = _valid()
    obj["id"] = event_id
    assert decode(_raw(obj)).id == event_id


def test_truncates_markdown_to_3000():
    env = decode(_raw(_triage_text("x" * 5000)))
    md = env.issue_triage_report.markdown
    assert len(md) == 3000
    assert md.endswith("…")


def test_truncates_excerpt_to_300():
    env = decode(
        _raw(
            _base(
                issue_triage_requested={
                    "issue": {"repo": "openshell", "number": 6767},
                    "triage_id": "t-1",
                    "body_excerpt": "y" * 1000,
                }
            )
        )
    )
    excerpt = env.issue_triage_requested.body_excerpt
    assert len(excerpt) == 300
    assert excerpt.endswith("…")


def test_does_not_truncate_at_cap():
    env = decode(_raw(_triage_text("x" * 3000)))
    assert env.issue_triage_report.markdown == "x" * 3000


def test_rejects_verdict_unspecified():
    obj = _base(run_analysis_result={"run_id": 1, "attempt": 1, "markdown": "m"})
    with pytest.raises(InvalidEvent):
        decode(_raw(obj))


def test_accepts_verdict_rerun():
    env = decode(_raw(_base(run_analysis_result={"run_id": 1, "verdict": "RERUN"})))
    assert event_type(env) == "run.analysis_result"
    assert env.run_analysis_result.verdict == (
        envelope_pb2.Envelope.AnalysisResult.RERUN
    )


def test_error_message_has_no_content():
    secret = "super-secret-body"
    obj = _base(run_failed={"repo": secret})
    obj["bogus"] = secret
    with pytest.raises(InvalidEvent) as exc:
        decode(_raw(obj))
    assert secret not in str(exc.value)
    assert exc.value.__context__ is None
    assert exc.value.__cause__ is None


def _valid() -> dict:
    return _base(run_failed={"repo": "openshell", "run_id": 1})


def _hostile_cases() -> dict[str, bytes]:
    nested_unknown = _valid()
    nested_unknown["run_failed"]["bogus"] = "x"
    wrong_id = _valid()
    wrong_id["id"] = 5
    wrong_version = _valid()
    wrong_version["schema_version"] = "abc"
    overflow = _valid()
    overflow["run_failed"]["run_id"] = 2**70
    return {
        "top_level_array": b"[1, 2, 3]",
        "scalar": b"42",
        "id_wrong_type": _raw(wrong_id),
        "schema_version_wrong_type": _raw(wrong_version),
        "int64_overflow": _raw(overflow),
        "non_utf8": b"\xff\xfe\xfa{",
        "utf16": json.dumps(_valid()).encode("utf-16"),
        "deeply_nested": b"[" * 100000,
        "nested_unknown_field": _raw(nested_unknown),
    }


@pytest.mark.parametrize("name", list(_hostile_cases()))
def test_rejects_hostile_input(name):
    with pytest.raises(InvalidEvent):
        decode(_hostile_cases()[name])


def test_rejects_oversized_input():
    with pytest.raises(InvalidEvent, match="event too large"):
        decode(b" " * (1024 * 1024 + 1))


def test_declared_protobuf_floor_runs_the_generated_code():
    root = Path(__file__).parent.parent
    deps = tomllib.loads((root / "pyproject.toml").read_text())["project"][
        "dependencies"
    ]
    floor = next(d for d in deps if d.startswith("protobuf>=")).removeprefix(
        "protobuf>="
    )
    generated = re.search(
        r"^# Protobuf Python Version: (\S+)$",
        Path(envelope_pb2.__file__).read_text(),
        re.MULTILINE,
    )
    assert generated is not None
    assert tuple(map(int, floor.split("."))) >= tuple(map(int, generated[1].split(".")))
