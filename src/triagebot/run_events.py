# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Turns `run.*` queue events into Slack actions."""

from collections.abc import Callable
from datetime import datetime, timedelta

from triagebot.audit import audit
from triagebot.config import Config, configured_repo
from triagebot.events import Envelope
from triagebot.finder import find_message
from triagebot.presenter import BOT, HELD, Presenter, RetryLater
from triagebot.render import link, markdown_reply
from triagebot.slack_port import RateLimited, SlackPort
from triagebot.store import Item, Store

# How long a `find` workflow waits for its webhook notice before posting its own.
_FIND_WINDOW = timedelta(minutes=5)
# Seconds before redelivery while a `find` workflow's webhook notice is missing.
_FIND_RETRY_AFTER = 30
_VERDICT_PHASE = {
    Envelope.AnalysisResult.RERUN: "rerunning",
    Envelope.AnalysisResult.NO_RERUN: "failed",
    Envelope.AnalysisResult.ERROR: "error",
}
# Event IDs whose thread reply was posted, so a redelivered event does not
# reply twice.
_REPLIED = "replied_events"


def _key(run_id: int) -> str:
    return f"run:{run_id}"


def _older_than_window(sent_at: str, now: datetime) -> bool:
    try:
        sent = datetime.fromisoformat(sent_at)
    except ValueError:
        return True
    if sent.tzinfo is None:
        return True
    return now - sent >= _FIND_WINDOW


class RunEvents:
    def __init__(
        self,
        cfg: Config,
        store: Store,
        slack: SlackPort,
        presenter: Presenter,
        now: Callable[[], datetime],
    ):
        self._cfg = cfg
        self._store = store
        self._slack = slack
        self._presenter = presenter
        self._now = now
        self._bot_apps: dict[str, str | None] = {}

    def _audit(self, action: str, env: Envelope) -> None:
        audit(action, user=None, channel=self._cfg.channel_id, correlation_id=env.id)

    def handle(self, env: Envelope) -> None:
        kind = env.WhichOneof("payload")
        if kind in ("run_failed", "run_succeeded"):
            self._outcome(env, kind)
        elif kind == "run_analysis_started":
            self._analysis_started(env)
        elif kind == "run_analysis_result":
            self._analysis_result(env)
        elif kind == "run_rerun_started":
            self._rerun_started(env)
        else:
            raise ValueError(f"not a run event: {kind}")

    def _item(self, run_id: int, env: Envelope) -> Item | None:
        item = self._store.get_item(_key(run_id))
        if item is None:
            self._audit("ignored_unknown_item", env)
        return item

    def _reply_once(self, item: Item, env: Envelope, text: str) -> None:
        replied = item.data.get(_REPLIED) or []
        if env.id in replied:
            return
        self._presenter.reply(item, text)
        item.data[_REPLIED] = [*replied, env.id]
        self._store.put_item(item)
        self._audit("replied", env)

    def _release(self, item: Item) -> None:
        """End the hold a failure notice is posted with and add its reaction.

        Any event after the notice ends the hold, so the reaction is never
        missing. The hold stays stored until the reaction lands, so a
        redelivery releases it again.
        """
        if item.controller == BOT and item.data.get(HELD):
            self._presenter.resume_control(item)

    def _set_phase(self, item: Item, phase: str) -> None:
        self._presenter.set_phase(item, phase)
        self._release(item)

    def _refresh(self, item: Item) -> None:
        self._presenter.refresh(item)
        self._store.put_item(item)

    # run.failed / run.succeeded

    def _outcome(self, env: Envelope, kind: str) -> None:
        p: Envelope.RunOutcome = getattr(env, kind)
        repo = configured_repo(self._cfg, p.repo)
        if repo is None:
            self._audit("ignored_unknown_repo", env)
            return
        wf = self._cfg.workflows.get(p.workflow)
        if wf is None:
            self._audit("ignored_unknown_workflow", env)
            return
        passed = kind == "run_succeeded"
        if p.attempt <= 1:
            self._first_outcome(env, p, repo, passed, wf.mode, wf.mentions)
        else:
            self._later_outcome(env, p, passed)

    def _first_outcome(
        self,
        env: Envelope,
        p: Envelope.RunOutcome,
        repo: str,
        passed: bool,
        mode: str,
        mentions: tuple[str, ...],
    ) -> None:
        key = _key(p.run_id)
        item = self._store.get_item(key)
        if item is not None:
            # Redelivery after a partial failure: finish the first-pass
            # reaction if nothing has moved on, and never post again.
            if item.phase == "first_pass" and item.controller == BOT:
                self._presenter.resume_control(item)
            return

        item = Item(
            key=key,
            kind="run",
            channel=self._cfg.channel_id,
            ts="",
            owned=True,
            phase="first_pass" if passed else "working",
            controller=BOT,
            minimized=passed,
            data={
                "repo": repo,
                "run_id": p.run_id,
                "workflow": p.workflow,
                "tag": p.tag,
                "attempt": p.attempt or 1,
                "outcome": "passed" if passed else "failed",
                "failed_jobs": list(p.failed_jobs),
                "url": p.url,
                "mentions": [] if passed else list(mentions),
                "bar": "passed" if passed else "failed",
            },
        )

        if mode == "find":
            ts = self._find(p.run_id)
            if ts is not None and self._store.get_item_by_ts(item.channel, ts):
                # Already another item's message: never share one ts.
                ts = None
            if ts is not None:
                item.ts = ts
                item.owned = False
                item.minimized = False
                if passed:
                    self._store.put_item(item)
                    self._presenter.resume_control(item)
                else:
                    # Hold reactions until the analysis starts, as post does.
                    item.data[HELD] = True
                    self._store.put_item(item)
                self._audit("found_notice", env)
                return
            if not _older_than_window(env.sent_at, self._now()):
                raise RetryLater(_FIND_RETRY_AFTER)

        # A failure notice gets no reaction until its analysis starts.
        self._presenter.post(item, react=passed)
        self._audit("posted_notice", env)

    def _find(self, run_id: int) -> str | None:
        try:
            return find_message(
                self._slack,
                self._cfg.channel_id,
                f"actions/runs/{run_id}/attempts/1",
                self._cfg,
                self._bot_apps,
            )
        except RateLimited as exc:
            raise RetryLater(exc.retry_after) from None

    def _later_outcome(
        self, env: Envelope, p: Envelope.RunOutcome, passed: bool
    ) -> None:
        item = self._item(p.run_id, env)
        if item is None:
            return
        word = "passed" if passed else "failed"
        # Update first, so a repost (the notice was deleted) shows the new state.
        item.data.update(
            attempt=p.attempt,
            outcome=word,
            failed_jobs=list(p.failed_jobs),
            url=p.url,
            bar=word,
        )
        self._reply_once(item, env, f"Attempt {p.attempt} {word}: {link(p.url, 'run')}")
        # A failed rerun ends the run at once; a later analysis event may
        # still move it on.
        was_minimized = item.minimized
        self._set_phase(item, "done" if passed else "failed")
        if item.minimized == was_minimized:
            self._refresh(item)
        self._audit("updated_notice", env)

    # run.analysis_started / run.analysis_result / run.rerun_started

    def _analysis_started(self, env: Envelope) -> None:
        item = self._item(env.run_analysis_started.run_id, env)
        if item is None:
            return
        self._set_phase(item, "working")

    def _analysis_result(self, env: Envelope) -> None:
        p = env.run_analysis_result
        phase = _VERDICT_PHASE.get(p.verdict)
        if phase is None:
            self._audit("ignored_unknown_verdict", env)
            return
        item = self._item(p.run_id, env)
        if item is None:
            return
        self._reply_once(item, env, markdown_reply("Failure analysis", p.markdown))
        self._set_phase(item, phase)

    def _rerun_started(self, env: Envelope) -> None:
        p = env.run_rerun_started
        item = self._item(p.run_id, env)
        if item is None:
            return
        item.data["bar"] = "rerunning"
        self._refresh(item)
        self._reply_once(
            item, env, f"Rerun started: {link(p.url, f'attempt {p.new_attempt}')}"
        )
        self._release(item)
