from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from itertools import groupby

from computer_history.classify import (
    MAX_BATCH_GAP,
    MIN_CONFIDENCE,
    NO_PROJECT,
    NO_WORK_TYPE,
    Hint,
    InvalidReply,
    ModelCallFailed,
    ModelClient,
    ModelRateLimited,
    ModelTimeout,
    ModelUnreachable,
    ParsedLabel,
    Usage,
    WindowActivity,
    build_request,
    classification_batches,
    parse_labels,
    project_choices,
    window_key,
)
from computer_history.logs import fields, unit
from computer_history.model_eval.window_files import (
    LabelledWindow,
    WindowFile,
    WindowSet,
    WindowSource,
)
from computer_history.store.classification import ListedProject

log = logging.getLogger(__name__)


class PickKind(Enum):
    LISTED = "listed"
    NEW = "new"
    NONE = "none"


class CallFailure(Enum):
    TIMED_OUT = "timed-out"
    RATE_LIMITED = "rate-limited"
    UNREACHABLE = "unreachable"
    FAILED = "call-failed"


@dataclass(frozen=True)
class WindowAnswer:
    """What one model answered for one labelled window: its label, the project it picked as a
    listed project's name, a new one or none, or why there is no label."""

    window: LabelledWindow
    domain: str
    source: WindowSource
    hidden: bool
    typed: bool
    label: ParsedLabel | None
    pick: PickKind | None
    project: str | None
    problem: str | None


@dataclass(frozen=True)
class CallRecord:
    """One call: how many windows it asked about, how long it took, the usage reported for it,
    and whether a reply came back."""

    windows: int
    latency_seconds: float
    usage: Usage | None
    replied: bool


@dataclass(frozen=True)
class ModelRun:
    model: str
    answers: tuple[WindowAnswer, ...]
    calls: tuple[CallRecord, ...]

    def labelled(self) -> int:
        return sum(answer.label is not None for answer in self.answers)

    def priced(self) -> list[Usage]:
        """The usage of every call that reported one."""
        return [call.usage for call in self.calls if call.usage is not None]

    def cost_usd(self) -> float:
        return sum(usage.cost for usage in self.priced())


def run_model(
    files: Sequence[WindowFile],
    model: str,
    client: ModelClient,
    *,
    text_budget: int,
    clock: Callable[[], float],
) -> ModelRun:
    """Send every labelled window to the model through the classifier's batches, digest, prompt
    and reply validation, timing each call."""
    answers: list[WindowAnswer] = []
    calls: list[CallRecord] = []
    with unit(log, "model eval finished") as summary:
        for file in files:
            for window_set in file.sets:
                set_answers, set_calls = _run_set(
                    file.source, window_set, client, text_budget, clock
                )
                answers += set_answers
                calls += set_calls
        run = ModelRun(model, tuple(answers), tuple(calls))
        summary.add(
            model=model,
            windows=len(run.answers),
            labelled=run.labelled(),
            calls=len(run.calls),
            input_tokens=sum(usage.prompt_tokens for usage in run.priced()),
            output_tokens=sum(usage.completion_tokens for usage in run.priced()),
            cost_usd=run.cost_usd(),
        )
    return run


def _run_set(
    source: WindowSource,
    window_set: WindowSet,
    client: ModelClient,
    text_budget: int,
    clock: Callable[[], float],
) -> tuple[list[WindowAnswer], list[CallRecord]]:
    answers: list[WindowAnswer] = []
    calls: list[CallRecord] = []
    listed = project_choices(window_set.listed())
    types = [w.name for w in window_set.work_types]
    by_start = {w.activity.start: w for w in window_set.windows}
    last: tuple[datetime, Hint] | None = None

    def answer(
        activity: WindowActivity, label: ParsedLabel | None, problem: str | None
    ) -> WindowAnswer:
        return _answer(source, window_set, listed, by_start[activity.start], label, problem)

    ordered = sorted((w.activity for w in window_set.windows), key=lambda a: a.start)
    days = groupby(ordered, key=lambda a: a.start.astimezone().date())
    batches = [batch for _, day in days for batch in classification_batches(list(day))]
    for batch in batches:
        hint = last[1] if last is not None and batch[0].start - last[0] <= MAX_BATCH_GAP else None
        request = build_request(
            batch,
            {a.start: by_start[a.start].captures for a in batch},
            listed,
            window_set.work_types,
            text_budget=text_budget,
            hint=hint,
        )
        keys = [window_key(a.start) for a in batch]
        began = clock()
        try:
            reply = client.complete(request)
        except ModelCallFailed as failed:
            calls.append(CallRecord(len(batch), clock() - began, failed.usage, replied=False))
            failure = _failure(failed)
            log.debug("eval call failed", extra=fields(call=len(calls), error=failure.value))
            answers += [answer(activity, None, failure.value) for activity in batch]
            continue
        calls.append(CallRecord(len(batch), clock() - began, reply.usage, replied=True))
        try:
            parsed = parse_labels(
                reply.text,
                cut_off=reply.cut_off,
                windows=keys,
                projects=list(listed),
                work_types=types,
            )
        except InvalidReply as invalid:
            answers += [answer(activity, None, invalid.rejection.value) for activity in batch]
            continue
        for activity, key in zip(batch, keys, strict=True):
            found = parsed[key]
            if isinstance(found, ParsedLabel):
                answers.append(answer(activity, found, None))
                last = (activity.start, _hint(found, with_work_type=bool(types)))
            else:
                answers.append(answer(activity, None, found.value))
    return answers, calls


def _answer(
    source: WindowSource,
    window_set: WindowSet,
    listed: dict[str, ListedProject],
    window: LabelledWindow,
    label: ParsedLabel | None,
    problem: str | None,
) -> WindowAnswer:
    pick, project = _pick(label, listed)
    return WindowAnswer(
        window,
        window_set.domain,
        source,
        window.label.project in window_set.hidden,
        bool(window_set.work_types),
        label,
        pick,
        project,
        problem,
    )


def _pick(
    label: ParsedLabel | None, listed: dict[str, ListedProject]
) -> tuple[PickKind | None, str | None]:
    if label is None:
        return None, None
    if label.project is not None:
        return PickKind.LISTED, listed[label.project].name
    return (PickKind.NEW if label.proposal is not None else PickKind.NONE), None


def _hint(label: ParsedLabel, *, with_work_type: bool) -> Hint:
    """The hint the classifier would give the next batch after this label. A project under the
    confidence threshold is stored and hinted as none, and a proposed one is left out, as the
    classifier hints only confirmed projects."""
    if label.confidence < MIN_CONFIDENCE:
        project = NO_PROJECT
    elif label.proposal is not None:
        project = None
    else:
        project = label.project or NO_PROJECT
    work_type = (label.work_type or NO_WORK_TYPE) if with_work_type else None
    return Hint(project, work_type)


def _failure(failed: ModelCallFailed) -> CallFailure:
    if isinstance(failed, ModelTimeout):
        return CallFailure.TIMED_OUT
    if isinstance(failed, ModelRateLimited):
        return CallFailure.RATE_LIMITED
    if isinstance(failed, ModelUnreachable):
        return CallFailure.UNREACHABLE
    return CallFailure.FAILED
