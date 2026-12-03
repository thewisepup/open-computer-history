from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import datetime

from computer_history.classify import (
    NO_WORK_TYPE,
    ModelClient,
    ModelRateLimited,
    ModelReply,
    ModelRequest,
    ModelTimeout,
)
from computer_history.store import to_utc
from computer_history.synthetic.answer_key import (
    AnswerKeyModel,
    AskedWindows,
    asked_windows,
    labels_reply,
    project_label,
)
from computer_history.synthetic.recordings import (
    RecordedLabel,
    RecordedReply,
    Recording,
    ScriptedFailure,
)
from computer_history.synthetic.timeline import Timeline

MALFORMED_TEXT = '{"labels": [{"window": '


class ReplayModel(ModelClient):
    """Answers each window from its recorded reply whatever the prompt says, and the windows
    with none from the answer key."""

    def __init__(self, timeline: Timeline, recording: Recording | None) -> None:
        self._key = AnswerKeyModel(timeline)
        self._recording = recording
        self._replies: Mapping[datetime, RecordedReply] = (
            {} if recording is None else recording.replies
        )
        self.replayed = 0

    @property
    def answered_from_key(self) -> int:
        return self._key.answered

    def labels(self) -> dict[datetime, RecordedLabel]:
        return {} if self._recording is None else self._recording.labels()

    def complete(self, request: ModelRequest) -> ModelReply:
        asked = asked_windows(request)
        replies = [self._replies.get(to_utc(window)) for window in asked.windows]
        failure = next((r for r in replies if isinstance(r, ScriptedFailure)), None)
        if failure is ScriptedFailure.TIMEOUT:
            raise ModelTimeout("the recording scripts a timeout")
        if failure is ScriptedFailure.RATE_LIMITED:
            raise ModelRateLimited("the recording scripts a rate limit")
        if failure is ScriptedFailure.MALFORMED:
            return dataclasses.replace(labels_reply(request, []), text=MALFORMED_TEXT)
        labels: list[dict[str, object]] = []
        for window, reply in zip(asked.windows, replies, strict=True):
            if isinstance(reply, RecordedLabel):
                labels.append(replayed_label(window, reply, asked))
                self.replayed += 1
            else:
                labels.append(self._key.label(window, asked))
        return labels_reply(request, labels)


def replayed_label(window: str, reply: RecordedLabel, asked: AskedWindows) -> dict[str, object]:
    """The recorded label as this request's reply names it, its project by the request's own
    word for the recorded name."""
    label = project_label(window, reply.project, reply.description, asked)
    label.update(confidence=reply.confidence, summary=reply.summary, tags=list(reply.tags))
    if asked.work_types:
        label["work_type"] = reply.work_type or NO_WORK_TYPE
    return label
