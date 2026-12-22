# SPDX-License-Identifier: Apache-2.0
"""deploy/pubsub.sh against a fake gcloud."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "deploy" / "pubsub.sh"
P = "projects/example-project"

FAKE_GCLOUD = f"""#!{sys.executable}
import json, os, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join(a) + "\\n")
if a[:2] == ["projects", "describe"]:
    print("123")
    sys.exit(0)
kind, verb, name = a[1:4]
if verb == "describe":
    resource = json.load(open(os.environ["FAKE_STATE"])).get(kind + "/" + name)
    if resource is None:
        sys.exit("NOT_FOUND: Resource not found")
    for arg in a:
        if arg.startswith("--format=value("):
            print(resource.get(arg[15:-1], ""))
"""

EXISTING = {
    "schemas/triagebot-events": {},
    "topics/triagebot-events-dead-letter": {},
    "topics/triagebot-events": {
        "schemaSettings.schema": f"{P}/schemas/triagebot-events",
        "schemaSettings.encoding": "JSON",
    },
    "subscriptions/triagebot": {
        "topic": f"{P}/topics/triagebot-events",
        "enableMessageOrdering": "True",
    },
    "subscriptions/triagebot-events-dead-letter": {
        "topic": f"{P}/topics/triagebot-events-dead-letter",
    },
}
CHANGES = (" create ", " update ", " add-iam-policy-binding ")


def run(tmp_path, state):
    fake = tmp_path / "gcloud"
    fake.write_text(FAKE_GCLOUD)
    fake.chmod(0o755)
    log = tmp_path / "log"
    log.touch()
    (tmp_path / "state.json").write_text(json.dumps(state))
    done = subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "PROJECT": "example-project",
            "BOT_SERVICE_ACCOUNT": "bot@example-project.iam.gserviceaccount.com",
            "FACTORY_SERVICE_ACCOUNT": "factory@example-project.iam.gserviceaccount.com",
            "FAKE_LOG": str(log),
            "FAKE_STATE": str(tmp_path / "state.json"),
        },
        capture_output=True,
        text=True,
    )
    return done, log.read_text().splitlines()


def test_fresh_setup_creates_subscriptions_that_never_expire(tmp_path):
    done, calls = run(tmp_path, {})
    assert done.returncode == 0, done.stderr
    creates = [c for c in calls if " subscriptions create " in c]
    assert len(creates) == 2
    assert all("--expiration-period=never" in c for c in creates)
    main = next(c for c in creates if " create triagebot " in c)
    assert "--enable-message-ordering" in main
    assert f"--dead-letter-topic={P}/topics/triagebot-events-dead-letter" in main


def test_rerun_sets_existing_subscriptions_to_never_expire(tmp_path):
    done, calls = run(tmp_path, EXISTING)
    assert done.returncode == 0, done.stderr
    assert not [c for c in calls if " create " in c]
    updates = [c for c in calls if " subscriptions update " in c]
    assert len(updates) == 2
    assert all("--expiration-period=never" in c for c in updates)


@pytest.mark.parametrize(
    ("resource", "field", "wrong"),
    [
        ("subscriptions/triagebot", "topic", f"{P}/topics/other"),
        ("subscriptions/triagebot", "enableMessageOrdering", ""),
        (
            "subscriptions/triagebot-events-dead-letter",
            "topic",
            f"{P}/topics/triagebot-events",
        ),
        (
            "topics/triagebot-events",
            "schemaSettings.schema",
            "projects/other/schemas/triagebot-events",
        ),
        ("topics/triagebot-events", "schemaSettings.encoding", "BINARY"),
    ],
)
def test_a_mismatched_existing_resource_stops_before_any_change(
    tmp_path, resource, field, wrong
):
    state = {**EXISTING, resource: {**EXISTING[resource], field: wrong}}
    done, calls = run(tmp_path, state)
    assert done.returncode != 0
    assert "expected" in done.stderr
    assert not [c for c in calls if any(word in f" {c} " for word in CHANGES)]
