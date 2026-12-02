from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from computer_history.cli.formatting import plural
from computer_history.host import HostError
from computer_history.logs import fields
from computer_history.stable import (
    GuardFailed,
    Unmet,
    check_agent_install,
    stable_layout,
    version_name,
)

log = logging.getLogger(__name__)


def cmd_check_agent_install(args: argparse.Namespace) -> int:
    try:
        verdict = check_agent_install(args.host, stable_layout(), _checkout(args.code))
    except GuardFailed as exc:
        log.info("agent install not checked", extra=fields(error=str(exc), forced=args.force))
        if args.force:
            print(f"Agent install allowed by --force: the guard could not run ({exc})")
            return 0
        print(f"Agent install refused: the guard could not run ({exc})", file=sys.stderr)
        return 1
    log.info(
        "agent install checked",
        extra=fields(
            commit=verdict.head,
            unmet=[unmet.condition.name for unmet in verdict.unmet],
            forced=args.force,
        ),
    )
    head = version_name(verdict.head)
    if not verdict.unmet:
        print(f"Agent install allowed: every condition holds for HEAD {head}")
        return 0
    count = f"{len(verdict.unmet)} unmet {plural('condition', len(verdict.unmet))}"
    if args.force:
        print(f"Agent install allowed by --force, skipping {count} for HEAD {head}:")
        for unmet in verdict.unmet:
            print(_line(unmet))
        return 0
    print(
        f"Agent install refused: {count} for HEAD {head} (pass --force to install anyway)",
        file=sys.stderr,
    )
    for unmet in verdict.unmet:
        print(_line(unmet), file=sys.stderr)
    return 1


def cmd_install_agent(args: argparse.Namespace) -> int:
    fixed = stable_layout().capture_agent_app
    if args.app.resolve() == fixed.resolve():
        print(
            f"install-agent failed: {args.app} is the installed app; pass a build", file=sys.stderr
        )
        return 1
    try:
        app = args.app.absolute()
        args.host.install_agent(app, fixed, script_from=app, request_screen_recording=False)
    except HostError as exc:
        print(f"install-agent failed: {exc}", file=sys.stderr)
        return 1
    print(f"Running from {fixed}")
    return 0


def _checkout(code: Path) -> Path:
    return code.parent


def _line(unmet: Unmet) -> str:
    return f"  {unmet.condition.value}: {unmet.reason}; {unmet.fix}"
