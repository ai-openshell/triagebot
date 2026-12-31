# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

import pytest
import yaml

from triagebot.config import Config, configured_repo, load
from triagebot.status import reaction_status

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.yaml"
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "events"


def _example() -> dict:
    return yaml.safe_load(EXAMPLE.read_text())


def _write(tmp_path: Path, data: dict) -> str:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data))
    return str(path)


def test_every_fixture_replays_against_the_example_config():
    """Each fixture's repo, and each run fixture's workflow, is configured."""
    cfg = load(str(EXAMPLE))
    files = sorted(FIXTURES.glob("*.json"))
    assert files
    run_fixtures = 0
    for path in files:
        doc = json.loads(path.read_text())
        (payload,) = [v for k, v in doc.items() if k.startswith(("issue_", "run_"))]
        repo = payload.get("repo") or payload.get("issue", {}).get("repo")
        if repo is not None:
            assert configured_repo(cfg, repo) is not None, path.name
        if "workflow" in payload:
            run_fixtures += 1
            assert payload["workflow"] in cfg.workflows, path.name
    assert run_fixtures >= 2


def test_loads_example():
    cfg = load(str(EXAMPLE))
    assert isinstance(cfg, Config)
    assert cfg.team_id == "T0000000000"
    assert cfg.channel_id == "C0000000000"
    assert cfg.app_id == "A0000000000"
    assert cfg.bot_id == "B0000000000"
    assert cfg.org == "ai-openshell"
    assert cfg.repos[0] == "openshell"
    assert cfg.workflows["release-prerelease"].mode == "find"
    assert cfg.workflows["Release"].mode == "post"
    assert cfg.workflows["Release"].mentions == ()
    assert cfg.github_client_id == "Iv0000000000"
    assert cfg.db_path == "/data/triagebot.db"
    assert cfg.pubsub_subscription == "projects/example-project/subscriptions/triagebot"


def test_rejects_workflow_mode_other_than_post_or_find(tmp_path):
    data = _example()
    data["workflows"]["Release"]["mode"] = "delete"
    with pytest.raises(ValueError, match="mode"):
        load(_write(tmp_path, data))


def test_reaction_defaults_apply():
    cfg = load(str(EXAMPLE))
    assert cfg.reactions == {
        "working": ("eyes",),
        "waiting": ("waiting-for-someone-to-do-something",),
        "needs_info": ("hourglass_flowing_sand",),
        "rerunning": ("rerunning-once", "repeat_one"),
        "error": ("warning",),
        "first_pass": ("tada",),
        "done": ("white_check_mark",),
        "failed": ("x",),
    }


def test_partial_reactions_override_only_named_keys(tmp_path):
    data = _example()
    data["reactions"] = {"working": ["hourglass"]}
    cfg = load(_write(tmp_path, data))
    assert cfg.reactions["working"] == ("hourglass",)
    assert cfg.reactions["done"] == ("white_check_mark",)


def test_an_emoji_configured_for_another_status_outranks_the_needs_info_default(
    tmp_path,
):
    data = _example()
    data["reactions"] = {"done": ["white_check_mark", "hourglass_flowing_sand"]}
    cfg = load(_write(tmp_path, data))
    assert reaction_status("hourglass_flowing_sand", cfg.reactions) == "done"


def test_missing_team_id_fails(tmp_path):
    data = _example()
    del data["team_id"]
    with pytest.raises(ValueError, match="team_id"):
        load(_write(tmp_path, data))


def test_unknown_top_level_key_fails(tmp_path):
    data = _example()
    data["chanel_id"] = "C0000000000"
    with pytest.raises(ValueError, match="chanel_id"):
        load(_write(tmp_path, data))


def test_empty_repos_fails(tmp_path):
    data = _example()
    data["repos"] = []
    with pytest.raises(ValueError, match="repos"):
        load(_write(tmp_path, data))


def test_mappings_are_read_only():
    cfg = load(str(EXAMPLE))
    with pytest.raises(TypeError):
        cfg.workflows["x"] = cfg.workflows["Release"]  # type: ignore[index]
    with pytest.raises(TypeError):
        cfg.reactions["x"] = ("y",)  # type: ignore[index]
