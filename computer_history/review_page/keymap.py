from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Command(Enum):
    ACCEPT = "accept"
    ACCEPT_RUN = "accept-run"
    FOCUS_UP = "focus-up"
    FOCUS_DOWN = "focus-down"
    STEP_BACK = "step-back"
    STEP_FORWARD = "step-forward"
    SEARCH = "search"
    PREVIOUS = "previous"
    UNDO = "undo"
    UNSURE = "unsure"
    MARK_1 = "mark-1"
    MARK_2 = "mark-2"
    MARK_3 = "mark-3"
    MARK_4 = "mark-4"
    NOTE = "note"
    PROGRESS = "progress"
    PAUSE = "pause"


@dataclass(frozen=True)
class Binding:
    """A key (as the browser names it), whether Shift is held, the command it runs and the
    help line shown for it."""

    key: str
    shift: bool
    command: Command
    help: str


KEYMAP = (
    Binding(" ", False, Command.ACCEPT, "accept what is shown and go to the next window"),
    Binding(" ", True, Command.ACCEPT_RUN, "accept the whole run of same-looking windows"),
    Binding("w", False, Command.FOCUS_UP, "focus the field above"),
    Binding("s", False, Command.FOCUS_DOWN, "focus the field below"),
    Binding("a", False, Command.STEP_BACK, "step the focused field to the previous value"),
    Binding("d", False, Command.STEP_FORWARD, "step the focused field to the next value"),
    Binding("e", False, Command.SEARCH, "search projects, or type a new one"),
    Binding("q", False, Command.PREVIOUS, "take the previous window's value for the field"),
    Binding("r", False, Command.UNDO, "undo"),
    Binding("f", False, Command.UNSURE, "flag this window unsure"),
    Binding("1", False, Command.MARK_1, "audit: ok / compare: pick answer 1"),
    Binding("2", False, Command.MARK_2, "audit: wrong label / compare: pick answer 2"),
    Binding("3", False, Command.MARK_3, "audit: unrealistic / compare: pick answer 3"),
    Binding("4", False, Command.MARK_4, "audit: gives it away"),
    Binding("t", False, Command.NOTE, "write a note"),
    Binding("Tab", False, Command.PROGRESS, "hold to show progress"),
    Binding("Escape", False, Command.PAUSE, "pause and switch queue"),
)


def keymap_document() -> list[dict[str, object]]:
    """The keymap as the page's script reads it."""
    return [
        {"key": b.key, "shift": b.shift, "command": b.command.value, "help": b.help} for b in KEYMAP
    ]
