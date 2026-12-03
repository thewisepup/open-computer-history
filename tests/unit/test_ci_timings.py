from __future__ import annotations

from scripts.script_import import import_script

ci_timings = import_script("ci-timings")


def _job(
    name: str, start: str | None, end: str | None, conclusion: str = "success"
) -> dict[str, object]:
    step = {"name": "pytest", "started_at": start, "completed_at": end, "conclusion": conclusion}
    return {
        "name": name,
        "started_at": start,
        "completed_at": end,
        "conclusion": conclusion,
        "steps": [step],
    }


def test_each_run_adds_a_sample_and_a_skipped_job_counts_as_a_skip() -> None:
    runs = [
        [
            _job("data", "2026-12-03T10:00:00Z", "2026-12-03T10:04:00Z"),
            _job("lint", None, None, "skipped"),
        ],
        [
            _job("data", "2026-12-03T11:00:00Z", "2026-12-03T11:02:00Z"),
            _job("lint", "2026-12-03T11:00:00Z", "2026-12-03T11:00:30Z"),
        ],
    ]

    jobs, steps = ci_timings.summarize(runs)

    assert jobs["data"].seconds == [240.0, 120.0]
    assert (jobs["lint"].seconds, jobs["lint"].skipped) == ([30.0], 1)
    assert steps["data | pytest"].seconds == [240.0, 120.0]
    assert jobs["data"].row("data").split()[1:6] == ["2", "0", "3.0", "4.0", "4.0"]
