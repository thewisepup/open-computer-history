"""gitleaks' secret rules, read from its vendored config and run through Python's re."""

from __future__ import annotations

import math
import re
import tomllib
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from functools import cache
from importlib import resources
from typing import Any, cast

from computer_history.scrub.markers import Span

CONFIG_NAME = "gitleaks.toml"
GENERIC_RULE = "generic-api-key"

_POSIX_CLASSES = {
    "[:alnum:]": "a-zA-Z0-9",
    "[:alpha:]": "a-zA-Z",
    "[:digit:]": "0-9",
    "[:xdigit:]": "0-9a-fA-F",
    "[:word:]": r"\w",
    "[:upper:]": "A-Z",
    "[:lower:]": "a-z",
    "[:space:]": r"\s",
}
_INLINE_FLAGS = re.compile(r"\(\?([a-z-]+)\)")


class Target(Enum):
    SECRET = "secret"
    MATCH = "match"
    LINE = "line"


@dataclass(frozen=True)
class Allowlist:
    """A rule's exception: regexes against one part of a finding, stopwords against its secret."""

    regexes: tuple[re.Pattern[str], ...]
    target: Target
    stopwords: tuple[str, ...]
    require_all: bool

    def allows(self, secret: str, match: str, line: str) -> bool:
        checks: list[bool] = []
        if self.regexes:
            against = {Target.SECRET: secret, Target.MATCH: match, Target.LINE: line}[self.target]
            checks.append(any(regex.search(against) for regex in self.regexes))
        if self.stopwords:
            checks.append(_has_stopword(secret, self.stopwords))
        if not checks:
            return False
        return all(checks) if self.require_all else any(checks)


@dataclass(frozen=True)
class Rule:
    id: str
    regex: re.Pattern[str]
    keywords: tuple[str, ...]
    entropy: float
    secret_group: int
    allowlists: tuple[Allowlist, ...]


@dataclass(frozen=True)
class RuleSet:
    """Every rule that can fire on text without a file name, and the global allowlist."""

    rules: tuple[Rule, ...]
    allowed: tuple[re.Pattern[str], ...]
    stopwords: tuple[str, ...]
    path_only: tuple[str, ...]

    def spans(self, text: str) -> Iterator[Span]:
        lowered = text.lower()
        for rule in self.rules:
            if rule.keywords and not any(keyword in lowered for keyword in rule.keywords):
                continue
            for found in rule.regex.finditer(text):
                group = rule.secret_group or next(
                    (n for n, value in enumerate(found.groups(), 1) if value), 0
                )
                secret = found.group(group)
                if not secret or self._allowed(rule, text, found, secret):
                    continue
                yield Span(*found.span(group), rule.id)

    def _allowed(self, rule: Rule, text: str, found: re.Match[str], secret: str) -> bool:
        if rule.entropy and shannon_entropy(secret) <= rule.entropy:
            return True
        if any(regex.search(secret) for regex in self.allowed):
            return True
        if _has_stopword(secret, self.stopwords):
            return True
        if not rule.allowlists:
            return False
        line_start = text.rfind("\n", 0, found.start()) + 1
        line_end = text.find("\n", found.end())
        line = text[line_start : len(text) if line_end < 0 else line_end]
        return any(a.allows(secret, found.group(0), line) for a in rule.allowlists)


def shannon_entropy(value: str) -> float:
    size = len(value)
    return -sum(n / size * math.log2(n / size) for n in Counter(value).values())


def go_to_python(pattern: str) -> str:
    """The Go regular expression gitleaks writes, in Python's re syntax.

    Go scopes an inline flag such as (?i) to the rest of its group and across |, which Python
    writes as a (?i:...) group closed before each | and reopened after it.
    """
    for posix, plain in _POSIX_CLASSES.items():
        pattern = pattern.replace(posix, plain)
    pattern = pattern.replace(r"\z", r"\Z")
    pattern = re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", pattern)
    out: list[str] = []
    scopes: list[list[str]] = [[]]
    i, in_class = 0, False
    while i < len(pattern):
        char = pattern[i]
        if char == "\\":
            out.append(pattern[i : i + 2])
            i += 2
            continue
        if in_class:
            in_class = char != "]"
            out.append(char)
        elif char == "[":
            in_class = True
            out.append(char)
            for literal in ("^", "]"):
                if pattern[i + 1 : i + 2] == literal:
                    out.append(literal)
                    i += 1
        elif char == "(":
            flags = _INLINE_FLAGS.match(pattern, i)
            if flags and i > 0:
                out.append(f"(?{flags[1]}:")
                scopes[-1].append(flags[1])
                i = flags.end()
                continue
            scopes.append([])
            out.append(char)
        elif char == ")":
            out.append(")" * len(scopes.pop()) + char)
        elif char == "|" and scopes[-1]:
            reopen = "".join(f"(?{flag}:" for flag in scopes[-1])
            out.append(")" * len(scopes[-1]) + "|" + reopen)
        else:
            out.append(char)
        i += 1
    out.append(")" * len(scopes[0]))
    return "".join(out)


@cache
def rule_set() -> RuleSet:
    """The vendored config's rules, compiled once per process."""
    text = resources.files("computer_history.scrub").joinpath(CONFIG_NAME).read_text("utf-8")
    return parse_rule_set(tomllib.loads(text))


def parse_rule_set(config: Mapping[str, Any]) -> RuleSet:
    """The rule set a gitleaks config describes, leaving out rules that fire only on file names."""
    rules: list[Rule] = []
    path_only: list[str] = []
    for entry in _tables(config.get("rules", [])):
        if "regex" not in entry:
            continue
        if "path" in entry:
            path_only.append(entry["id"])
            continue
        rules.append(
            Rule(
                id=entry["id"],
                regex=re.compile(go_to_python(entry["regex"])),
                keywords=tuple(k.lower() for k in entry.get("keywords", [])),
                entropy=float(entry.get("entropy", 0)),
                secret_group=int(entry.get("secretGroup", 0)),
                allowlists=tuple(_allowlist(a) for a in _tables(entry.get("allowlists", []))),
            )
        )
    allowlist: Mapping[str, Any] = config.get("allowlist", {})
    return RuleSet(
        rules=tuple(rules),
        allowed=tuple(re.compile(go_to_python(r)) for r in allowlist.get("regexes", [])),
        stopwords=tuple(s.lower() for s in allowlist.get("stopwords", [])),
        path_only=tuple(path_only),
    )


def _allowlist(entry: Mapping[str, Any]) -> Allowlist:
    return Allowlist(
        regexes=tuple(re.compile(go_to_python(r)) for r in entry.get("regexes", [])),
        target=Target(entry.get("regexTarget", Target.SECRET.value)),
        stopwords=tuple(s.lower() for s in entry.get("stopwords", [])),
        require_all=entry.get("condition", "OR") == "AND",
    )


def _tables(value: object) -> Sequence[Mapping[str, Any]]:
    return cast(Sequence[Mapping[str, Any]], value)


def _has_stopword(secret: str, stopwords: Sequence[str]) -> bool:
    lowered = secret.lower()
    return any(word in lowered for word in stopwords)
