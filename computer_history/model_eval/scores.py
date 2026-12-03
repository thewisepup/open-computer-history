from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum

from computer_history.classify import MIN_CONFIDENCE, MONTHLY_CAP
from computer_history.model_eval.runner import ModelRun, PickKind, WindowAnswer
from computer_history.model_eval.window_files import WindowSource

MIN_VALID_SHARE = 0.98
MAX_P90_LATENCY_SECONDS = 60.0
MIN_DOMAIN_ACCURACY = 0.70
LATENCY_PERCENTILE = 0.9
PROJECTED_WINDOWS_PER_MONTH = 216 * 30
JEV_MODEL = "typesafe/jev-1.14"
JEV_ACCURACY_MARGIN = 0.03
JEV_MIN_NONE_FITS = 0.80


class Gate(Enum):
    VALID = "valid output"
    ROUTED = "ZDR + structured output"
    LATENCY = "p90 latency"
    COST = "monthly cost"
    DOMAIN_FLOOR = "domain floor"


@dataclass(frozen=True)
class ModelScore:
    """One model's row of the score table: accuracies on the ranked windows, how well its
    confidence flags its mistakes, validity, latency and cost, and the gates it failed."""

    model: str
    ranked_windows: int
    project_accuracy: float
    work_type_accuracy: float | None
    none_fits: float | None
    calibration: float | None
    mistakes_flagged: float | None
    valid_share: float
    p90_latency_seconds: float | None
    reasoning_tokens_per_call: float | None
    cost_usd: float
    monthly_cost_usd: float | None
    domain_accuracy: Mapping[str, float]
    failed: tuple[Gate, ...]


@dataclass(frozen=True)
class JevVerdict:
    """Whether Jev stays in the running for a two-model design, against the best model that
    passed the gates, with each test it missed."""

    keep: bool
    compared_with: str | None
    missed: tuple[str, ...]


@dataclass(frozen=True)
class ScoreTable:
    """Every model's score, models passing every gate first, each group in ranking order."""

    ranked_on: WindowSource
    scores: tuple[ModelScore, ...]
    jev: JevVerdict | None


def score_table(runs: Sequence[ModelRun]) -> ScoreTable:
    """Score and rank the runs: real windows decide the ranking when there are any, synthetic
    ones set the per-domain floor."""
    ranked_on = (
        WindowSource.REAL
        if any(a.source is WindowSource.REAL for run in runs for a in run.answers)
        else WindowSource.SYNTHETIC
    )
    scores = sorted(
        (_score(run, ranked_on) for run in runs), key=lambda s: (bool(s.failed), _rank(s))
    )
    names = [s.model for s in scores]
    jev = _jev(scores) if JEV_MODEL in names else None
    return ScoreTable(ranked_on, tuple(scores), jev)


def project_right(answer: WindowAnswer) -> bool:
    """Whether the model's project fits the label: the labelled project, or no listed project
    when the label is a hidden project or none."""
    if answer.pick is None:
        return False
    if answer.hidden:
        return answer.pick is not PickKind.LISTED
    if answer.window.label.project is None:
        return answer.pick is PickKind.NONE
    return answer.pick is PickKind.LISTED and answer.project == answer.window.label.project


def work_type_right(answer: WindowAnswer) -> bool:
    return answer.label is not None and answer.label.work_type == answer.window.label.work_type


def _score(run: ModelRun, ranked_on: WindowSource) -> ModelScore:
    ranked = [a for a in run.answers if a.source is ranked_on]
    valid = [a for a in ranked if a.label is not None]
    typed = [a for a in ranked if a.typed]
    hidden = [a for a in ranked if a.hidden]
    wrong = [a for a in valid if not project_right(a)]
    latencies = sorted(call.latency_seconds for call in run.calls)
    reasoning = [u.reasoning_tokens for u in run.priced() if u.reasoning_tokens is not None]
    priced_windows = sum(call.windows for call in run.calls if call.usage is not None)
    sent = len(run.answers)
    domains: dict[str, list[WindowAnswer]] = defaultdict(list)
    for answer in run.answers:
        if answer.source is WindowSource.SYNTHETIC:
            domains[answer.domain].append(answer)
    score = ModelScore(
        model=run.model,
        ranked_windows=len(ranked),
        project_accuracy=_share(ranked, project_right) or 0.0,
        work_type_accuracy=_share(typed, work_type_right),
        none_fits=_share(hidden, project_right),
        calibration=_mean(
            [((a.label.confidence if a.label else 0) - project_right(a)) ** 2 for a in valid]
        ),
        mistakes_flagged=_share(wrong, _flagged),
        valid_share=sum(a.label is not None for a in run.answers) / sent if sent else 0.0,
        p90_latency_seconds=_percentile(latencies, LATENCY_PERCENTILE),
        reasoning_tokens_per_call=_mean([float(tokens) for tokens in reasoning]),
        cost_usd=run.cost_usd(),
        monthly_cost_usd=(
            run.cost_usd() / priced_windows * PROJECTED_WINDOWS_PER_MONTH
            if priced_windows
            else None
        ),
        domain_accuracy={
            domain: _share(answers, project_right) or 0.0
            for domain, answers in sorted(domains.items())
        },
        failed=(),
    )
    return _with_gates(score, replied=any(call.replied for call in run.calls))


def _with_gates(score: ModelScore, *, replied: bool) -> ModelScore:
    failed = [
        gate
        for gate, passed in (
            (Gate.VALID, score.valid_share >= MIN_VALID_SHARE),
            (Gate.ROUTED, replied),
            (
                Gate.LATENCY,
                score.p90_latency_seconds is not None
                and score.p90_latency_seconds < MAX_P90_LATENCY_SECONDS,
            ),
            (
                Gate.COST,
                score.monthly_cost_usd is not None and score.monthly_cost_usd < MONTHLY_CAP.default,
            ),
            (
                Gate.DOMAIN_FLOOR,
                all(share >= MIN_DOMAIN_ACCURACY for share in score.domain_accuracy.values()),
            ),
        )
        if not passed
    ]
    return replace(score, failed=tuple(failed))


def _rank(score: ModelScore) -> tuple[float, float, float, float]:
    return (
        -score.project_accuracy,
        -(score.work_type_accuracy or 0.0),
        score.calibration if score.calibration is not None else math.inf,
        score.monthly_cost_usd if score.monthly_cost_usd is not None else math.inf,
    )


def _jev(scores: Sequence[ModelScore]) -> JevVerdict:
    jev = next(s for s in scores if s.model == JEV_MODEL)
    best = next((s for s in scores if s.model != JEV_MODEL and not s.failed), None)
    if best is None:
        return JevVerdict(False, None, ("no other model passed the gates",))
    missed: list[str] = []
    if jev.failed:
        missed.append("failed the gates: " + ", ".join(gate.value for gate in jev.failed))
    if jev.project_accuracy < best.project_accuracy - JEV_ACCURACY_MARGIN:
        missed.append(f"project accuracy more than {JEV_ACCURACY_MARGIN:.0%} below {best.model}'s")
    if jev.none_fits is None or jev.none_fits < JEV_MIN_NONE_FITS:
        missed.append(f'"none fits" under {JEV_MIN_NONE_FITS:.0%} on hidden-project windows')
    if jev.calibration is None or (
        best.calibration is not None and jev.calibration > best.calibration
    ):
        missed.append(f"calibration worse than {best.model}'s")
    return JevVerdict(not missed, best.model, tuple(missed))


def _flagged(answer: WindowAnswer) -> bool:
    return answer.label is not None and answer.label.confidence < MIN_CONFIDENCE


def _share(answers: Sequence[WindowAnswer], right: Callable[[WindowAnswer], bool]) -> float | None:
    if not answers:
        return None
    return sum(right(a) for a in answers) / len(answers)


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _percentile(values: Sequence[float], share: float) -> float | None:
    """The nearest-rank percentile of sorted values."""
    if not values:
        return None
    return values[max(math.ceil(share * len(values)) - 1, 0)]
