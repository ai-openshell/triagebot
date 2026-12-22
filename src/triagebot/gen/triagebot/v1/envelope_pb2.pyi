from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Envelope(_message.Message):
    __slots__ = ("schema_version", "id", "ordering_key", "sent_at", "issue_triage_requested", "issue_contributor_context", "issue_triage_report", "issue_triage_failed", "issue_state_changed", "run_failed", "run_succeeded", "run_analysis_started", "run_analysis_result", "run_rerun_started")
    class IssueRef(_message.Message):
        __slots__ = ("repo", "number")
        REPO_FIELD_NUMBER: _ClassVar[int]
        NUMBER_FIELD_NUMBER: _ClassVar[int]
        repo: str
        number: int
        def __init__(self, repo: _Optional[str] = ..., number: _Optional[int] = ...) -> None: ...
    class TriageRequested(_message.Message):
        __slots__ = ("issue", "triage_id", "title", "author", "labels", "body_excerpt", "url")
        ISSUE_FIELD_NUMBER: _ClassVar[int]
        TRIAGE_ID_FIELD_NUMBER: _ClassVar[int]
        TITLE_FIELD_NUMBER: _ClassVar[int]
        AUTHOR_FIELD_NUMBER: _ClassVar[int]
        LABELS_FIELD_NUMBER: _ClassVar[int]
        BODY_EXCERPT_FIELD_NUMBER: _ClassVar[int]
        URL_FIELD_NUMBER: _ClassVar[int]
        issue: Envelope.IssueRef
        triage_id: str
        title: str
        author: str
        labels: _containers.RepeatedScalarFieldContainer[str]
        body_excerpt: str
        url: str
        def __init__(self, issue: _Optional[_Union[Envelope.IssueRef, _Mapping]] = ..., triage_id: _Optional[str] = ..., title: _Optional[str] = ..., author: _Optional[str] = ..., labels: _Optional[_Iterable[str]] = ..., body_excerpt: _Optional[str] = ..., url: _Optional[str] = ...) -> None: ...
    class TriageText(_message.Message):
        __slots__ = ("issue", "triage_id", "markdown")
        ISSUE_FIELD_NUMBER: _ClassVar[int]
        TRIAGE_ID_FIELD_NUMBER: _ClassVar[int]
        MARKDOWN_FIELD_NUMBER: _ClassVar[int]
        issue: Envelope.IssueRef
        triage_id: str
        markdown: str
        def __init__(self, issue: _Optional[_Union[Envelope.IssueRef, _Mapping]] = ..., triage_id: _Optional[str] = ..., markdown: _Optional[str] = ...) -> None: ...
    class StateChanged(_message.Message):
        __slots__ = ("issue", "labels", "state", "actor")
        ISSUE_FIELD_NUMBER: _ClassVar[int]
        LABELS_FIELD_NUMBER: _ClassVar[int]
        STATE_FIELD_NUMBER: _ClassVar[int]
        ACTOR_FIELD_NUMBER: _ClassVar[int]
        issue: Envelope.IssueRef
        labels: _containers.RepeatedScalarFieldContainer[str]
        state: str
        actor: str
        def __init__(self, issue: _Optional[_Union[Envelope.IssueRef, _Mapping]] = ..., labels: _Optional[_Iterable[str]] = ..., state: _Optional[str] = ..., actor: _Optional[str] = ...) -> None: ...
    class RunOutcome(_message.Message):
        __slots__ = ("repo", "workflow", "run_id", "attempt", "tag", "failed_jobs", "url")
        REPO_FIELD_NUMBER: _ClassVar[int]
        WORKFLOW_FIELD_NUMBER: _ClassVar[int]
        RUN_ID_FIELD_NUMBER: _ClassVar[int]
        ATTEMPT_FIELD_NUMBER: _ClassVar[int]
        TAG_FIELD_NUMBER: _ClassVar[int]
        FAILED_JOBS_FIELD_NUMBER: _ClassVar[int]
        URL_FIELD_NUMBER: _ClassVar[int]
        repo: str
        workflow: str
        run_id: int
        attempt: int
        tag: str
        failed_jobs: _containers.RepeatedScalarFieldContainer[str]
        url: str
        def __init__(self, repo: _Optional[str] = ..., workflow: _Optional[str] = ..., run_id: _Optional[int] = ..., attempt: _Optional[int] = ..., tag: _Optional[str] = ..., failed_jobs: _Optional[_Iterable[str]] = ..., url: _Optional[str] = ...) -> None: ...
    class AnalysisStarted(_message.Message):
        __slots__ = ("run_id", "attempt")
        RUN_ID_FIELD_NUMBER: _ClassVar[int]
        ATTEMPT_FIELD_NUMBER: _ClassVar[int]
        run_id: int
        attempt: int
        def __init__(self, run_id: _Optional[int] = ..., attempt: _Optional[int] = ...) -> None: ...
    class AnalysisResult(_message.Message):
        __slots__ = ("run_id", "attempt", "verdict", "markdown")
        class Verdict(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            VERDICT_UNSPECIFIED: _ClassVar[Envelope.AnalysisResult.Verdict]
            RERUN: _ClassVar[Envelope.AnalysisResult.Verdict]
            NO_RERUN: _ClassVar[Envelope.AnalysisResult.Verdict]
            ERROR: _ClassVar[Envelope.AnalysisResult.Verdict]
        VERDICT_UNSPECIFIED: Envelope.AnalysisResult.Verdict
        RERUN: Envelope.AnalysisResult.Verdict
        NO_RERUN: Envelope.AnalysisResult.Verdict
        ERROR: Envelope.AnalysisResult.Verdict
        RUN_ID_FIELD_NUMBER: _ClassVar[int]
        ATTEMPT_FIELD_NUMBER: _ClassVar[int]
        VERDICT_FIELD_NUMBER: _ClassVar[int]
        MARKDOWN_FIELD_NUMBER: _ClassVar[int]
        run_id: int
        attempt: int
        verdict: Envelope.AnalysisResult.Verdict
        markdown: str
        def __init__(self, run_id: _Optional[int] = ..., attempt: _Optional[int] = ..., verdict: _Optional[_Union[Envelope.AnalysisResult.Verdict, str]] = ..., markdown: _Optional[str] = ...) -> None: ...
    class RerunStarted(_message.Message):
        __slots__ = ("run_id", "new_attempt", "url")
        RUN_ID_FIELD_NUMBER: _ClassVar[int]
        NEW_ATTEMPT_FIELD_NUMBER: _ClassVar[int]
        URL_FIELD_NUMBER: _ClassVar[int]
        run_id: int
        new_attempt: int
        url: str
        def __init__(self, run_id: _Optional[int] = ..., new_attempt: _Optional[int] = ..., url: _Optional[str] = ...) -> None: ...
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ID_FIELD_NUMBER: _ClassVar[int]
    ORDERING_KEY_FIELD_NUMBER: _ClassVar[int]
    SENT_AT_FIELD_NUMBER: _ClassVar[int]
    ISSUE_TRIAGE_REQUESTED_FIELD_NUMBER: _ClassVar[int]
    ISSUE_CONTRIBUTOR_CONTEXT_FIELD_NUMBER: _ClassVar[int]
    ISSUE_TRIAGE_REPORT_FIELD_NUMBER: _ClassVar[int]
    ISSUE_TRIAGE_FAILED_FIELD_NUMBER: _ClassVar[int]
    ISSUE_STATE_CHANGED_FIELD_NUMBER: _ClassVar[int]
    RUN_FAILED_FIELD_NUMBER: _ClassVar[int]
    RUN_SUCCEEDED_FIELD_NUMBER: _ClassVar[int]
    RUN_ANALYSIS_STARTED_FIELD_NUMBER: _ClassVar[int]
    RUN_ANALYSIS_RESULT_FIELD_NUMBER: _ClassVar[int]
    RUN_RERUN_STARTED_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    id: str
    ordering_key: str
    sent_at: str
    issue_triage_requested: Envelope.TriageRequested
    issue_contributor_context: Envelope.TriageText
    issue_triage_report: Envelope.TriageText
    issue_triage_failed: Envelope.TriageText
    issue_state_changed: Envelope.StateChanged
    run_failed: Envelope.RunOutcome
    run_succeeded: Envelope.RunOutcome
    run_analysis_started: Envelope.AnalysisStarted
    run_analysis_result: Envelope.AnalysisResult
    run_rerun_started: Envelope.RerunStarted
    def __init__(self, schema_version: _Optional[int] = ..., id: _Optional[str] = ..., ordering_key: _Optional[str] = ..., sent_at: _Optional[str] = ..., issue_triage_requested: _Optional[_Union[Envelope.TriageRequested, _Mapping]] = ..., issue_contributor_context: _Optional[_Union[Envelope.TriageText, _Mapping]] = ..., issue_triage_report: _Optional[_Union[Envelope.TriageText, _Mapping]] = ..., issue_triage_failed: _Optional[_Union[Envelope.TriageText, _Mapping]] = ..., issue_state_changed: _Optional[_Union[Envelope.StateChanged, _Mapping]] = ..., run_failed: _Optional[_Union[Envelope.RunOutcome, _Mapping]] = ..., run_succeeded: _Optional[_Union[Envelope.RunOutcome, _Mapping]] = ..., run_analysis_started: _Optional[_Union[Envelope.AnalysisStarted, _Mapping]] = ..., run_analysis_result: _Optional[_Union[Envelope.AnalysisResult, _Mapping]] = ..., run_rerun_started: _Optional[_Union[Envelope.RerunStarted, _Mapping]] = ...) -> None: ...
