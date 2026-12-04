from __future__ import annotations

import argparse
import ast
import builtins
import functools
import io
import re
import subprocess
import sys
import tokenize
import unicodedata
from collections.abc import Iterator
from pathlib import Path

import pytest

from computer_history import store
from scripts.script_import import import_script

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "computer_history"
SOURCES = sorted(PACKAGE.rglob("*.py"))
TESTS = sorted((REPO / "tests").rglob("*.py"))
COMMENTED = SOURCES + TESTS

BANNED_MODULE_NAMES = {"utils", "helpers", "misc", "common", "shared", "types", "reads", "writes"}
DOCSTRING_MARKUP = re.compile(
    r"DESIGN\.md|§|\bticket \d+|:(?:func|class|mod|data|meth):|``|^\s*::\s*$", re.M
)
REASONING = re.compile(r";|\bbecause\b|\bso that\b|\bto avoid\b", re.I)
SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
ABBREVIATIONS = re.compile(r"\b(?:e\.g|i\.e|etc|vs)\.")
MAX_DOCSTRING_SENTENCES = 2


def _rel(path: Path) -> str:
    return str(path.relative_to(PACKAGE.parent))


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _layer(path: Path) -> str:
    parts = path.relative_to(PACKAGE).parts
    return parts[0] if len(parts) > 1 else ""


def _ids(paths: list[Path]) -> list[str]:
    return [_rel(p) for p in paths]


def _docstring_nodes(tree: ast.Module):
    yield tree
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield node


def _sentences(text: str) -> int:
    return len(SENTENCE_END.findall(ABBREVIATIONS.sub("", text)))


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_module_name_is_not_a_grab_bag(path: Path) -> None:
    assert path.stem not in BANNED_MODULE_NAMES, (
        f"{_rel(path)}: name the module for what it owns, not {path.stem!r}"
    )


@pytest.mark.parametrize("path", COMMENTED, ids=_ids(COMMENTED))
def test_docstrings_have_no_doc_references_or_markup(path: Path) -> None:
    found = []
    for node in _docstring_nodes(_tree(path)):
        doc = ast.get_docstring(node, clean=False)
        if doc and (match := DOCSTRING_MARKUP.search(doc)):
            found.append(f"line {getattr(node, 'lineno', 1)}: {match.group().strip()!r}")
    assert not found, f"{_rel(path)}: remove docstring references and markup (C4): {found}"


@pytest.mark.parametrize("path", COMMENTED, ids=_ids(COMMENTED))
def test_docstrings_are_at_most_two_sentences(path: Path) -> None:
    long = []
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            doc = ast.get_docstring(node)
            if doc and _sentences(doc) > MAX_DOCSTRING_SENTENCES:
                long.append(f"{node.name} (line {node.lineno})")
    assert not long, f"{_rel(path)}: docstrings over {MAX_DOCSTRING_SENTENCES} sentences: {long}"


@pytest.mark.parametrize("path", COMMENTED, ids=_ids(COMMENTED))
def test_comments_are_single_plain_lines(path: Path) -> None:
    problems = []
    previous_comment_line = None
    source = path.read_text(encoding="utf-8")
    code_lines = {
        tok.start[0]
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type
        not in (
            tokenize.COMMENT,
            tokenize.NL,
            tokenize.NEWLINE,
            tokenize.INDENT,
            tokenize.DEDENT,
            tokenize.ENDMARKER,
        )
    }
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type != tokenize.COMMENT or "noqa" in tok.string or tok.string.startswith("# ---"):
            continue
        line = tok.start[0]
        if REASONING.search(tok.string):
            problems.append(f"line {line}: reasoning-style comment {tok.string!r}")
        if line not in code_lines and previous_comment_line == line - 1:
            problems.append(f"line {line}: multi-line comment block")
        previous_comment_line = line if line not in code_lines else None
    assert not problems, (
        f"{_rel(path)}: make each comment one plain line or delete it (C1): {problems}"
    )


COMMENT_ALLOWLIST = REPO / "tests" / "comment_allowlist.txt"
PRAGMA = re.compile(
    r"#\s*(?:noqa\b|pyright:\s*(?:ignore|basic|standard|strict)\b|type:\s*ignore\b"
    r"|pragma:\s*no\s+(?:cover|branch)\b)"
)
VALUE_ENUMERATION = re.compile(r"""(['"])[^'"]*\1(?:\s*\|\s*(['"])[^'"]*\2)+""")
ENCODING_COOKIE = re.compile(r"#\s*(?:-\*-\s*)?coding[:=]")


def _comments(path: Path) -> list[tuple[int, str]]:
    source = path.read_text(encoding="utf-8")
    return [
        (tok.start[0], tok.string)
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT
    ]


def _allowed_without_listing(line: int, comment: str) -> bool:
    return bool(
        PRAGMA.match(comment)
        or VALUE_ENUMERATION.search(comment)
        or (line == 1 and comment.startswith("#!"))
        or (line <= 2 and ENCODING_COOKIE.match(comment))
    )


def _comment_text(comment: str) -> str:
    return comment.removeprefix("#").strip()


def _allowlist_lines() -> list[str]:
    return COMMENT_ALLOWLIST.read_text(encoding="utf-8").splitlines()


@functools.cache
def _allowlist() -> frozenset[tuple[str, str]]:
    return frozenset(
        (path, text) for path, _, text in (line.partition(": ") for line in _allowlist_lines())
    )


@pytest.mark.parametrize(
    ("line", "comment", "allowed"),
    [
        (1, "#!/usr/bin/env python3", True),
        (2, "#!/usr/bin/env python3", False),
        (2, "# -*- coding: utf-8 -*-", True),
        (3, "# coding: utf-8", False),
        (5, "# noqa: E501", True),
        (5, "# type: ignore[arg-type]", True),
        (5, "# pyright: ignore[reportPrivateUsage]", True),
        (5, "# pragma: no cover", True),
        (5, "# 'aw-window' | 'aw-afk' | \"aw-web\"", True),
        (5, "# 'aw-window'", False),
        (5, "# type: the kind of record", False),
        (5, "# pragma: keep this", False),
        (2, "# the decoding: utf-8", False),
        (5, "# the database is locked", False),
    ],
)
def test_the_comment_check_lets_through_only_pragmas_enumerations_and_file_headers(
    line: int, comment: str, allowed: bool
) -> None:
    assert _allowed_without_listing(line, comment) is allowed


@pytest.mark.parametrize("path", COMMENTED, ids=_ids(COMMENTED))
def test_every_comment_is_a_pragma_an_enumeration_or_allowlisted(path: Path) -> None:
    unlisted = [
        f"{_rel(path)}:{line}: {comment}"
        for line, comment in _comments(path)
        if not _allowed_without_listing(line, comment)
        and (_rel(path), _comment_text(comment)) not in _allowlist()
    ]
    assert not unlisted, (
        f"delete these comments, or list them in {COMMENT_ALLOWLIST.name} (C2):\n"
        + "\n".join(unlisted)
    )


def test_the_comment_allowlist_is_sorted_and_every_entry_still_matches() -> None:
    lines = _allowlist_lines()
    assert lines == sorted(set(lines)), f"{COMMENT_ALLOWLIST.name}: sort it and drop duplicates"
    present = {
        (_rel(path), _comment_text(comment)) for path in COMMENTED for _, comment in _comments(path)
    }
    stale = [f"{path}: {text}" for path, text in sorted(_allowlist() - present)]
    assert not stale, f"{COMMENT_ALLOWLIST.name}: remove entries no comment matches: {stale}"


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_no_private_names_imported_across_modules(path: Path) -> None:
    private = [
        f"line {node.lineno}: {alias.name} from {node.module}"
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("computer_history")
        for alias in node.names
        if alias.name.startswith("_") and not alias.name.startswith("__")
    ]
    assert not private, f"{_rel(path)}: make these public where they live: {private}"


FORBIDDEN_IMPORTS = {
    "host": (
        "computer_history.model_eval",
        "computer_history.classify",
        "computer_history.store",
        "computer_history.sources",
        "computer_history.synthetic",
        "computer_history.stable",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "store": (
        "computer_history.model_eval",
        "computer_history.classify",
        "computer_history.sources",
        "computer_history.synthetic",
        "computer_history.stable",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "sources": (
        "computer_history.model_eval",
        "computer_history.classify",
        "computer_history.synthetic",
        "computer_history.stable",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "synthetic": (
        "computer_history.stable",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "stable": (
        "computer_history.sources",
        "computer_history.synthetic",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "watchdog": (
        "computer_history.synthetic",
        "computer_history.stable",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "status": ("computer_history.synthetic", "computer_history.cli"),
    "scrub": (
        "computer_history.model_eval",
        "computer_history.host",
        "computer_history.logs",
        "computer_history.store",
        "computer_history.sources",
        "computer_history.synthetic",
        "computer_history.stable",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "classify": (
        "computer_history.model_eval",
        "computer_history.synthetic",
        "computer_history.stable",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "model_eval": (
        "computer_history.synthetic",
        "computer_history.stable",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
        "computer_history.review_page",
    ),
    "review_page": (
        "computer_history.store",
        "computer_history.sources",
        "computer_history.synthetic",
        "computer_history.stable",
        "computer_history.watchdog",
        "computer_history.status",
        "computer_history.cli",
    ),
}
OPENERS = (
    "AWClient",
    "LiveHost",
    "OpenRouterClient",
    "connect",
    "connect_immutable",
    "connect_readonly",
    "open_store",
)
SCRATCH_DATABASE_LAYERS = ("synthetic",)
SCRATCH_OPENERS = ("connect", "connect_immutable")


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_layers_only_depend_downward(path: Path) -> None:
    forbidden = FORBIDDEN_IMPORTS.get(_layer(path), ())
    bad = []
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        elif isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        else:
            continue
        bad += [f"line {node.lineno}: {m}" for m in modules if m.startswith(forbidden)]
    assert not bad, f"{_rel(path)}: {_layer(path)}/ must not import upward: {bad}"


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_only_the_store_runs_sql(path: Path) -> None:
    if _layer(path) == "store":
        return
    calls = [
        f"line {node.lineno}: .{node.func.attr}()"
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("execute", "executemany", "executescript")
    ]
    assert not calls, f"{_rel(path)}: SQL belongs in computer_history/store: {calls}"


RAW_PAYLOAD_LAYERS = ("store", "sources")
PAYLOAD_READERS = frozenset(name for name in store.__all__ if "payload" in name.lower())
BEYOND_RAW_PAYLOADS = [path for path in SOURCES if _layer(path) not in RAW_PAYLOAD_LAYERS]


def _payload_reads(tree: ast.Module) -> list[str]:
    """Each read of observations.payload: the payload attribute, or a store reader of it."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "payload":
            found.append((node.lineno, ".payload"))
        elif isinstance(node, ast.alias) and node.name in PAYLOAD_READERS:
            found.append((node.lineno, f"import {node.name}"))
        elif isinstance(node, ast.Attribute) and node.attr in PAYLOAD_READERS:
            found.append((node.lineno, f".{node.attr}"))
    return [f"line {line}: {read}" for line, read in sorted(found)]


def test_the_payload_check_sees_every_form() -> None:
    tree = ast.parse(
        "from computer_history.store import payload_values\n"
        "from computer_history.store import latest_payload_value as newest\n"
        "import computer_history.store as s\n"
        "def f(observation, payload):\n"
        "    s.payload_values()\n    observation.payload\n    return payload\n"
    )
    assert _payload_reads(tree) == [
        "line 1: import payload_values",
        "line 2: import latest_payload_value",
        "line 5: .payload_values",
        "line 6: .payload",
    ]


@pytest.mark.parametrize("path", BEYOND_RAW_PAYLOADS, ids=_ids(BEYOND_RAW_PAYLOADS))
def test_only_the_store_and_the_sources_read_raw_payloads(path: Path) -> None:
    reads = _payload_reads(_tree(path))
    assert not reads, (
        f"{_rel(path)}: only scrubbed signals leave the Mac (A16); read signals, or project what"
        f" you need from observations.payload in computer_history/sources: {reads}"
    )


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_only_the_cli_opens_connections_and_clients(path: Path) -> None:
    if _layer(path) in ("cli", "store"):
        return
    scratch = _layer(path) in SCRATCH_DATABASE_LAYERS
    calls = [
        f"line {node.lineno}: {node.func.id}()"
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in OPENERS
        and not (scratch and node.func.id in SCRATCH_OPENERS and node.args)
    ]
    assert not calls, f"{_rel(path)}: take these as parameters instead: {calls}"


def _constants(path: Path) -> dict[str, str]:
    found = {}
    for node in _tree(path).body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id.isupper() and value is not None:
                found[target.id] = ast.dump(value)
    return found


SAME_BY_CHANCE = {"BROWSER": "each synthetic persona picks its own browser"}


def test_no_two_modules_define_the_same_constant() -> None:
    owners: dict[tuple[str, str], list[str]] = {}
    for path in SOURCES:
        for name, value in _constants(path).items():
            owners.setdefault((name, value), []).append(_rel(path))
    copies = sorted(
        f"{name}: {', '.join(paths)}"
        for (name, _), paths in owners.items()
        if len(paths) > 1 and name not in SAME_BY_CHANCE
    )
    assert not copies, f"define each constant once and import it: {copies}"


def test_the_cli_defines_no_constant_a_lower_layer_also_defines() -> None:
    cli = {
        name: (path, value)
        for path in SOURCES
        if _layer(path) == "cli"
        for name, value in _constants(path).items()
    }
    copies = [
        f"{name}: {_rel(cli[name][0])} and {_rel(path)}"
        for path in SOURCES
        if _layer(path) != "cli"
        for name, value in _constants(path).items()
        if name in cli and cli[name][1] == value
    ]
    assert not copies, f"import these from the lower layer instead of copying them: {copies}"


BRANCH_COMPARES = (ast.Eq, ast.NotEq, ast.In, ast.NotIn)
STREAM_NAME_SUFFIX = "_SOURCE"
STRING_CONSTANTS_COMPARED = {
    "KEPT_STATUS": "screenshot statuses are spool values still waiting for their own Enum",
    "NAME_PUNCTUATION": "a set of characters a project name may hold, checked one at a time",
    "NEW_PROJECT": "a reserved reply word that a free-text project name must not take",
    "NO_PROJECT": "a reserved reply word that a free-text project name must not take",
}


def _module(path: Path) -> str:
    return ".".join(path.relative_to(REPO).with_suffix("").parts).removesuffix(".__init__")


def _is_string(value: ast.expr | None, strings: set[str]) -> bool:
    if isinstance(value, ast.Constant):
        return isinstance(value.value, str)
    if isinstance(value, ast.Name):
        return value.id in strings
    if isinstance(value, ast.Starred):
        return _is_string(value.value, strings)
    if isinstance(value, ast.Tuple):
        return bool(value.elts) and all(_is_string(e, strings) for e in value.elts)
    return False


def _imported_string_constants(trees: dict[str, ast.Module]) -> dict[str, dict[str, str]]:
    """Per module, each local name bound to another module's str constant or tuple of them.

    A name imported through a package that re-exports it counts too.
    """
    strings: dict[str, set[str]] = {module: set() for module in trees}
    imported: dict[str, dict[str, str]] = {module: {} for module in trees}
    changed = True
    while changed:
        changed = False
        for module, tree in trees.items():
            for node in tree.body:
                bound: list[tuple[str, str | None]] = []
                if isinstance(node, ast.Assign | ast.AnnAssign):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if len(targets) == 1 and isinstance(targets[0], ast.Name):
                        if _is_string(node.value, strings[module]):
                            bound.append((targets[0].id, None))
                elif isinstance(node, ast.ImportFrom) and node.module in strings:
                    bound += [
                        (alias.asname or alias.name, alias.name)
                        for alias in node.names
                        if alias.name in strings[node.module]
                    ]
                for name, source in bound:
                    if name not in strings[module]:
                        strings[module].add(name)
                        changed = True
                    if source is not None:
                        imported[module][name] = source
    return imported


def _string_constant_compares(trees: dict[str, ast.Module]) -> list[tuple[str, int, str]]:
    """Each ==, !=, in or not in with an imported str constant, or a literal of them, on its right.

    Stream names are skipped: an open set of keys each adapter owns, not a choice between values.
    """
    found = []
    for module, names in _imported_string_constants(trees).items():
        for node in ast.walk(trees[module]):
            if not isinstance(node, ast.Compare):
                continue
            for op, right in zip(node.ops, node.comparators, strict=True):
                literal = isinstance(right, ast.Tuple | ast.List | ast.Set)
                for operand in right.elts if literal else [right]:
                    if isinstance(op, BRANCH_COMPARES) and isinstance(operand, ast.Name):
                        name = names.get(operand.id)
                        if name is not None and not name.endswith(STREAM_NAME_SUFFIX):
                            found.append((module, node.lineno, name))
    return sorted(found)


def test_the_string_constant_check_follows_imports_and_literals() -> None:
    trees = {
        "pkg.kinds": ast.parse(
            'SLEPT = "slept"\nSILENT = (SLEPT, "paused")\nLIMIT = 3\nWINDOW_SOURCE = "window"\n'
        ),
        "pkg": ast.parse("from pkg.kinds import SILENT, SLEPT\n"),
        "pkg.use": ast.parse(
            "from pkg import SLEPT as ASLEEP\nfrom pkg.kinds import LIMIT, SILENT, WINDOW_SOURCE\n"
            'MINE = "mine"\ndef f(r):\n    r.kind == ASLEEP\n    r.kind not in SILENT\n'
            '    r.kind in (ASLEEP, "woke")\n    r.kind in {ASLEEP}\n    r.kind is ASLEEP\n'
            "    r.n == LIMIT\n    r.kind != MINE\n    ASLEEP == r.kind\n"
            "    r.stream == WINDOW_SOURCE\n"
        ),
    }
    assert _string_constant_compares(trees) == [
        ("pkg.use", 5, "SLEPT"),
        ("pkg.use", 6, "SILENT"),
        ("pkg.use", 7, "SLEPT"),
        ("pkg.use", 8, "SLEPT"),
    ]


def test_no_branch_compares_an_imported_string_constant() -> None:
    trees = {_module(path): _tree(path) for path in SOURCES}
    compared = [
        f"{module}:{line}: {name}"
        for module, line, name in _string_constant_compares(trees)
        if name not in STRING_CONSTANTS_COMPARED
    ]
    assert not compared, (
        "make the value an Enum member and compare members, parsing wire text where it comes in"
        f" (S8, A9), or add the constant to STRING_CONSTANTS_COMPARED with the reason: {compared}"
    )


def test_every_string_constant_exemption_is_still_needed() -> None:
    trees = {_module(path): _tree(path) for path in SOURCES}
    used = {name for _, _, name in _string_constant_compares(trees)}
    assert sorted(set(STRING_CONSTANTS_COMPARED) - used) == []


DIAGRAMMED_PACKAGES = [
    init.parent
    for init in sorted(PACKAGE.rglob("__init__.py"))
    if re.search(r"\b\w+\.py\b", ast.get_docstring(_tree(init)) or "")
]


@pytest.mark.parametrize("package", DIAGRAMMED_PACKAGES, ids=_ids(DIAGRAMMED_PACKAGES))
def test_package_diagram_lists_every_module(package: Path) -> None:
    diagram = ast.get_docstring(_tree(package / "__init__.py")) or ""
    modules = {p.name for p in package.glob("*.py") if p.name != "__init__.py"}
    mentioned = set(re.findall(r"\b(\w+\.py)\b", diagram))
    missing, stale = sorted(modules - mentioned), sorted(mentioned - modules)
    assert not missing, f"{_rel(package)}: diagram is missing {missing}"
    assert not stale, f"{_rel(package)}: diagram names files that do not exist: {stale}"


@pytest.mark.parametrize("path", COMMENTED, ids=_ids(COMMENTED))
def test_invisible_characters_are_written_as_escapes(path: Path) -> None:
    raw = [
        f"line {number}: U+{ord(char):04X}"
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for char in line
        if unicodedata.category(char) in ("Cf", "Mn", "Zl", "Zp")
    ]
    assert not raw, f"{_rel(path)}: write these as \\u escapes: {raw}"


WORKFLOWS = REPO / ".github" / "workflows"
CHECKS_DOC = REPO / "docs" / "agents" / "checks.md"


def _jobs(workflow: Path) -> list[str]:
    text = workflow.read_text(encoding="utf-8")
    jobs = text[text.index("\njobs:\n") :]
    return re.findall(r"^  ([a-z][a-z0-9-]*):$", jobs, re.MULTILINE)


@pytest.mark.parametrize("workflow", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_the_checks_doc_names_every_ci_job(workflow: Path) -> None:
    doc = CHECKS_DOC.read_text(encoding="utf-8")

    assert _jobs(workflow)
    missing = [job for job in _jobs(workflow) if f"`{job}`" not in doc]
    assert missing == [], f"name these {workflow.name} jobs in docs/agents/checks.md: {missing}"


TEMPLATE_EVIDENCE = {
    "Check output",
    "CLI transcript",
    "Screenshots",
    "Fails without the change",
    "Review findings",
}
PR_DOC = REPO / "docs" / "agents" / "pull-requests.md"
PR_TEMPLATE = REPO / ".github" / "pull_request_template.md"
check_pr_body = import_script("check-pr-body")


def test_the_pull_request_template_has_every_section_of_the_shape() -> None:
    shape = check_pr_body.shape(PR_DOC.read_text(encoding="utf-8"))
    named = check_pr_body.named(PR_TEMPLATE.read_text(encoding="utf-8"))

    assert shape
    assert [s for s in shape if s not in named] == [], "add these sections to the PR template"
    assert [n for n in named if n not in shape and n not in TEMPLATE_EVIDENCE] == [], (
        "add these template sections to docs/agents/pull-requests.md"
    )


def test_the_pull_request_template_opens_with_the_decision_box_of_the_shape() -> None:
    doc = PR_DOC.read_text(encoding="utf-8")
    template = PR_TEMPLATE.read_text(encoding="utf-8")
    two_way = check_pr_body.TWO_WAY_LINE.search(doc)
    box = doc[doc.index("## The decision box") : doc.index("## The shape")]
    box_lines = re.search(r"```markdown\n(.*?)```", box, re.DOTALL)

    assert two_way is not None
    assert f"`{two_way.group(1)}`" in template, "copy the doc's two-way line into the PR template"
    assert box_lines is not None
    assert box_lines.group(1) in template, "copy the doc's decision box into the PR template"


TEST_FOLDERS = ("unit", "data", "e2e")


def test_every_test_file_sits_in_a_test_folder() -> None:
    stray = [
        _rel(path)
        for path in TESTS
        if (path.name.startswith("test_") or path.name.endswith("_test.py"))
        and path.relative_to(REPO / "tests").parts[0] not in TEST_FOLDERS
    ]
    assert stray == [], f"move these into one of tests/{{{','.join(TEST_FOLDERS)}}}: {stray}"


HTTP_SERVER = re.compile(r"\b(?:Threading)?HTTPServer\(")
LOOPBACK_SERVER = REPO / "tests" / "aw_http.py"


def test_test_http_servers_bind_without_a_reverse_dns_lookup() -> None:
    bad = [
        _rel(path)
        for path in TESTS
        if path != LOOPBACK_SERVER and HTTP_SERVER.search(path.read_text(encoding="utf-8"))
    ]
    assert bad == [], (
        f"serve with LoopbackHTTPServer from tests/aw_http.py: HTTPServer looks up its"
        f" address with getfqdn, which takes 35s on the macOS CI runner: {bad}"
    )


LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical"}
LOGGING_PACKAGE = PACKAGE / "logs"
UNCONFIGURED = [path for path in SOURCES if not path.is_relative_to(LOGGING_PACKAGE)]


def _is_get_logger(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Attribute) and func.attr == "getLogger") or (
        isinstance(func, ast.Name) and func.id == "getLogger"
    )


def _logger_names(tree: ast.Module) -> set[str]:
    return {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and _is_get_logger(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _log_calls(tree: ast.AST, loggers: set[str]):
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in LOG_METHODS
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in loggers
        ):
            yield node


def test_the_log_checks_see_every_logger_whatever_its_name() -> None:
    tree = ast.parse(
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def f(x):\n    try:\n        g()\n    except E:\n"
        "        logger.error(f'bad {x}')\n        raise\n"
    )
    loggers = _logger_names(tree)
    assert loggers == {"logger"}
    assert [call.lineno for call in _log_calls(tree, loggers)] == [7]


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_log_messages_are_string_literals(path: Path) -> None:
    tree = _tree(path)
    bad = [
        f"line {call.lineno}"
        for call in _log_calls(tree, _logger_names(tree))
        if not call.args
        or not (isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str))
    ]
    assert not bad, f"{_rel(path)}: log a literal message and put the data in extra=: {bad}"


def _untyped_extras(tree: ast.Module) -> list[int]:
    return [
        keyword.value.lineno
        for call in _log_calls(tree, _logger_names(tree))
        for keyword in call.keywords
        if keyword.arg == "extra"
        and not (
            isinstance(keyword.value, ast.Call)
            and isinstance(keyword.value.func, ast.Name)
            and keyword.value.func.id == "fields"
        )
    ]


def test_the_extra_check_flags_a_dict_and_passes_fields() -> None:
    tree = ast.parse(
        "import logging\nlog = logging.getLogger(__name__)\n"
        "log.info('a', extra={'duraton_ms': 1})\nlog.info('b', extra=fields(duration_ms=1))\n"
    )
    assert _untyped_extras(tree) == [3]


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_every_log_extra_is_built_by_fields(path: Path) -> None:
    bad = _untyped_extras(_tree(path))
    assert not bad, f"{_rel(path)}: pass extra=fields(...) so pyright checks the keys: {bad}"


def _hand_written_summaries(tree: ast.Module) -> list[int]:
    return [
        call.lineno
        for call in _log_calls(tree, _logger_names(tree))
        if call.args
        and isinstance(call.args[0], ast.Constant)
        and isinstance(call.args[0].value, str)
        and call.args[0].value.endswith(" finished")
    ]


def test_the_summary_check_flags_a_hand_written_finished_record() -> None:
    tree = ast.parse(
        "import logging\nlog = logging.getLogger(__name__)\n"
        "log.info('backfill finished')\nlog.info('backfill started')\n"
    )
    assert _hand_written_summaries(tree) == [3]


@pytest.mark.parametrize("path", UNCONFIGURED, ids=_ids(UNCONFIGURED))
def test_a_unit_writes_its_summary_through_the_unit_helper(path: Path) -> None:
    bad = _hand_written_summaries(_tree(path))
    assert not bad, f"{_rel(path)}: write a unit's summary with logs.unit(...): lines {bad}"


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_a_handler_that_logs_does_not_reraise(path: Path) -> None:
    tree = _tree(path)
    loggers = _logger_names(tree)
    bad = [
        f"line {handler.lineno}"
        for handler in ast.walk(tree)
        if isinstance(handler, ast.ExceptHandler)
        and any(True for _ in _log_calls(handler, loggers))
        and any(isinstance(node, ast.Raise) for node in ast.walk(handler))
    ]
    assert not bad, f"{_rel(path)}: log the exception where it is handled, or re-raise it: {bad}"


@pytest.mark.parametrize("path", UNCONFIGURED, ids=_ids(UNCONFIGURED))
def test_only_the_logs_package_configures_logging(path: Path) -> None:
    bad = []
    for node in ast.walk(_tree(path)):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        if name in ("addHandler", "basicConfig", "dictConfig", "fileConfig"):
            bad.append(f"line {node.lineno}: {name}()")
        named_by_module = [a for a in node.args if isinstance(a, ast.Name) and a.id == "__name__"]
        if name == "getLogger" and not named_by_module:
            bad.append(f"line {node.lineno}: getLogger() without __name__")
    assert not bad, f"{_rel(path)}: use logging.getLogger(__name__) and leave setup to logs/: {bad}"


UNIT_TESTS = sorted((REPO / "tests" / "unit").rglob("*.py"))
REAL_CLOCK = {
    "datetime.datetime.now",
    "datetime.datetime.utcnow",
    "datetime.datetime.today",
    "datetime.date.today",
    "time.time",
    "time.time_ns",
    "time.monotonic",
    "time.monotonic_ns",
    "time.perf_counter",
    "time.perf_counter_ns",
    "time.sleep",
}
NEEDS_THE_REAL_CLOCK: dict[str, str] = {}


def _imported_names(tree: ast.Module) -> dict[str, str]:
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.partition(".")[0]
                names[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _qualified(func: ast.expr, names: dict[str, str]) -> str | None:
    attrs: list[str] = []
    while isinstance(func, ast.Attribute):
        attrs.append(func.attr)
        func = func.value
    if not isinstance(func, ast.Name) or func.id not in names:
        return None
    return ".".join([names[func.id], *reversed(attrs)])


SEEDED_RANDOM = {"random.Random", "random.seed"}


def _seeded(call: ast.Call) -> bool:
    seeds = [*call.args, *(keyword.value for keyword in call.keywords)]
    unseeded = [s for s in seeds if isinstance(s, ast.Constant) and s.value is None]
    return bool(seeds) and not unseeded


def _real_clock_uses(tree: ast.Module) -> list[tuple[str, int, str]]:
    """Each wall-clock read or real sleep, called or passed on, and each unseeded random call.

    Each comes with its line and the top-level def it is in.
    """
    names = _imported_names(tree)
    found = []
    for statement in tree.body:
        owner = getattr(statement, "name", "<module>")
        for node in ast.walk(statement):
            if isinstance(node, ast.Attribute | ast.Name) and isinstance(node.ctx, ast.Load):
                if (name := _qualified(node, names)) in REAL_CLOCK:
                    found.append((owner, node.lineno, name))
            elif isinstance(node, ast.Call) and (name := _qualified(node.func, names)):
                if name.startswith("random.") and not (name in SEEDED_RANDOM and _seeded(node)):
                    found.append((owner, node.lineno, name))
    return sorted(found, key=lambda use: use[1])


def test_the_clock_check_sees_every_import_form() -> None:
    tree = ast.parse(
        "import time as t\nimport datetime\nfrom datetime import date, datetime as dt\n"
        "from time import sleep\nimport random\n"
        "def f(sleep_fake):\n    t.monotonic()\n    datetime.datetime.now()\n    dt.now(UTC)\n"
        "    date.today()\n    sleep(1)\n    sleep_fake(1)\n    random.Random()\n"
        "    random.Random(7).random()\n    random.choice([1])\n    retry(wait=t.sleep)\n"
        "    random.Random(None)\n    random.Random(x=None)\n    random.seed(1)\n"
        "    random.seed()\n    sleep = sleep_fake\n"
    )
    assert _real_clock_uses(tree) == [
        ("f", 7, "time.monotonic"),
        ("f", 8, "datetime.datetime.now"),
        ("f", 9, "datetime.datetime.now"),
        ("f", 10, "datetime.date.today"),
        ("f", 11, "time.sleep"),
        ("f", 13, "random.Random"),
        ("f", 15, "random.choice"),
        ("f", 16, "time.sleep"),
        ("f", 17, "random.Random"),
        ("f", 18, "random.Random"),
        ("f", 20, "random.seed"),
    ]


@pytest.mark.parametrize("path", UNIT_TESTS, ids=_ids(UNIT_TESTS))
def test_unit_tests_never_read_the_real_clock(path: Path) -> None:
    bad = [
        f"line {line}: {name}() in {owner}"
        for owner, line, name in _real_clock_uses(_tree(path))
        if f"{_rel(path)}::{owner}" not in NEEDS_THE_REAL_CLOCK
    ]
    assert not bad, (
        f"{_rel(path)}: pass a fixed instant, a fake sleep or a seeded Random (A4), or add"
        f" '{_rel(path)}::<test>' to NEEDS_THE_REAL_CLOCK with the reason: {bad}"
    )


def test_every_real_clock_exemption_is_still_needed() -> None:
    used = {
        f"{_rel(path)}::{owner}"
        for path in UNIT_TESTS
        for owner, _, _ in _real_clock_uses(_tree(path))
    }
    assert sorted(set(NEEDS_THE_REAL_CLOCK) - used) == []


ACTIVITYWATCH = sorted((PACKAGE / "sources" / "activitywatch").rglob("*.py"))
WRITE_VERBS = {"POST", "PUT", "PATCH", "DELETE"}


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((keyword.value for keyword in call.keywords if keyword.arg == name), None)


@pytest.mark.parametrize("path", ACTIVITYWATCH, ids=_ids(ACTIVITYWATCH))
def test_activitywatch_is_only_read(path: Path) -> None:
    bad = []
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Constant) and node.value in WRITE_VERBS:
            bad.append(f"{_rel(path)}:{node.lineno}: {node.value}")
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        method = _keyword(node, "method")
        if node.func.id == "Request" and not (
            isinstance(method, ast.Constant) and method.value == "GET"
        ):
            bad.append(f"{_rel(path)}:{node.lineno}: Request() without method='GET'")
        if node.func.id == "urlopen" and (len(node.args) > 1 or _keyword(node, "data")):
            bad.append(f"{_rel(path)}:{node.lineno}: urlopen() with a body")
    assert not bad, f"AGENTS.md 'Read-only toward ActivityWatch': send only GET requests: {bad}"


URL_HOST = re.compile(r"\b[a-z][a-z0-9+.-]*://([^/:?#\s{}]+)", re.IGNORECASE)
ANY_ADDRESS = "0.0.0.0"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
OUTBOUND_HOSTS = {
    ("computer_history/classify/client.py", "openrouter.ai"): "the classifier calls the model",
    ("computer_history/host/live.py", "api.github.com"): "update reads the release gate's checks",
    ("computer_history/host/live.py", "github.com"): "install and update pip-install from it",
}


def _named_hosts(tree: ast.Module) -> set[tuple[int, str]]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            hosts = URL_HOST.findall(node.value) + [ANY_ADDRESS] * (ANY_ADDRESS in node.value)
            found |= {(node.lineno, host) for host in hosts if host not in LOOPBACK_HOSTS}
    return found


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_only_loopback_addresses_are_named(path: Path) -> None:
    hosts = _named_hosts(_tree(path))
    exempt = {host for file, host in OUTBOUND_HOSTS if file == _rel(path)}
    bad = sorted(f"{_rel(path)}:{line}: {host}" for line, host in hosts if host not in exempt)
    assert not bad, (
        "AGENTS.md 'Everything binds to loopback': use 127.0.0.1, or add an outbound call"
        f" to OUTBOUND_HOSTS with the reason: {bad}"
    )
    stale = sorted(exempt - {host for _, host in hosts})
    assert not stale, f"{_rel(path)}: remove these from OUTBOUND_HOSTS: {stale}"


HOST_ADAPTER = PACKAGE / "host"
OUTSIDE_THE_HOST_ADAPTER = [path for path in SOURCES if not path.is_relative_to(HOST_ADAPTER)]
PROCESS_STARTERS = ("subprocess", "os.system", "os.popen", "os.exec", "os.spawn", "os.posix_spawn")


def _process_starts(tree: ast.Module) -> list[tuple[int, str]]:
    names = _imported_names(tree)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            used = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            used = [f"{node.module}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Attribute):
            used = [_qualified(node, names) or ""]
        else:
            continue
        found += [(node.lineno, name) for name in used if name.startswith(PROCESS_STARTERS)]
    return found


@pytest.mark.parametrize("path", OUTSIDE_THE_HOST_ADAPTER, ids=_ids(OUTSIDE_THE_HOST_ADAPTER))
def test_only_the_host_adapter_starts_processes(path: Path) -> None:
    bad = [f"{_rel(path)}:{line}: {name}" for line, name in _process_starts(_tree(path))]
    assert not bad, f"A15: start processes through the Host in computer_history/host: {bad}"


ENVIRONMENT = {"os.environ", "os.getenv"}
READS_THE_ENVIRONMENT = {
    "computer_history/store/paths.py::configured_db_path": "A7's resolver for the database path",
    "computer_history/sources/capture_spool/paths.py::configured_spool_path": "A7's resolver for"
    " the spool folder",
    "computer_history/synthetic/cache.py::cache_root": "A7's resolver for the dataset cache",
    "computer_history/logs/config.py::resolve_log_dir": "A7's resolver for the log folder",
    "computer_history/logs/config.py::resolve_level": "A7's flag-then-variable rule, for the log"
    " level",
    "computer_history/cli/install.py::cmd_install": "install links the command into a folder on"
    " the shell's PATH",
    "computer_history/host/live.py::git_state": "the host runs git with the process environment"
    " minus the variables that would point it at another checkout",
    "computer_history/host/live.py::build_agent": "the host passes the environment on to the"
    " agent's build script with the signing identity added",
    "computer_history/host/live.py::notify": "the host's switch for silencing notifications",
    "computer_history/host/live.py::_from_github": "the host reads the GitHub token for its API"
    " calls",
}


def _environment_reads(tree: ast.Module) -> list[tuple[int, str]]:
    names = _imported_names(tree)
    owners: dict[ast.AST, str] = {}
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            owners |= {node: function.name for node in ast.walk(function)}
    return [
        (node.lineno, owners.get(node, "<module>"))
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute | ast.Name) and _qualified(node, names) in ENVIRONMENT
    ]


@pytest.mark.parametrize("path", SOURCES, ids=_ids(SOURCES))
def test_only_the_resolvers_read_the_environment(path: Path) -> None:
    reads = _environment_reads(_tree(path))
    bad = [
        f"{_rel(path)}:{line}: {owner}"
        for line, owner in reads
        if f"{_rel(path)}::{owner}" not in READS_THE_ENVIRONMENT
    ]
    assert not bad, (
        "A7: call the resolver beside what owns the setting, or add the function to"
        f" READS_THE_ENVIRONMENT with the reason: {bad}"
    )
    exempt = {key for key in READS_THE_ENVIRONMENT if key.startswith(f"{_rel(path)}::")}
    stale = sorted(exempt - {f"{_rel(path)}::{owner}" for _, owner in reads})
    assert not stale, f"remove these from READS_THE_ENVIRONMENT: {stale}"


CLI = PACKAGE / "cli"
CLI_README = CLI / "README.md"


def _subcommands(function: ast.FunctionDef) -> list[tuple[str, int]]:
    return [
        (str(call.args[0].value), call.lineno)
        for call in ast.walk(function)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "add_parser"
        and call.args
        and isinstance(call.args[0], ast.Constant)
    ]


def _cli_commands() -> dict[str, str]:
    """Each command, or each subcommand of one that has them, with the line defining it."""
    trees = {path: _tree(path) for path in sorted(CLI.glob("*.py"))}
    functions = {
        node.name: (path, node)
        for path, tree in trees.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
    }
    commands: dict[str, str] = {}
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "Command"
                and isinstance(node.args[0], ast.Constant)
            ):
                continue
            name = str(node.args[0].value)
            arguments = node.args[3] if len(node.args) > 3 else None
            if isinstance(arguments, ast.Name) and arguments.id in functions:
                owner, function = functions[arguments.id]
                subcommands = {
                    f"{name} {sub}": f"{_rel(owner)}:{line}" for sub, line in _subcommands(function)
                }
                if subcommands:
                    commands.update(subcommands)
                    continue
            commands[name] = f"{_rel(path)}:{node.lineno}"
    return commands


def test_every_command_has_one_readme_section() -> None:
    from computer_history.cli import COMMANDS

    commands = _cli_commands()
    readme = CLI_README.read_text(encoding="utf-8")
    headings = re.findall(r"^## (.+?)(?: — .*)?$", readme, re.MULTILINE)
    named = [name for heading in headings for name in re.split(r", | and ", heading)]

    assert {name.partition(" ")[0] for name in commands} == set(COMMANDS)
    bad = [
        f"{where}: {name!r} has {named.count(name)} sections"
        for name, where in sorted(commands.items())
        if named.count(name) != 1
    ]
    assert not bad, f"H9: give each command one '## <command>' section in {_rel(CLI_README)}: {bad}"


README_SECTION = re.compile(r"^## ([^\n]+?)(?: — [^\n]*)?\n(.*?)(?=^## |\Z)", re.M | re.S)


def _readme_sections() -> dict[str, str]:
    readme = CLI_README.read_text(encoding="utf-8")
    return {
        name: body
        for heading, body in README_SECTION.findall(readme)
        for name in re.split(r", | and ", heading)
    }


def _command_flags(
    parser: argparse.ArgumentParser, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], str]]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                yield from _command_flags(sub, (*path, name))
        elif path and action.help != argparse.SUPPRESS:
            yield from (
                (path, flag)
                for flag in action.option_strings
                if flag.startswith("--") and flag != "--help"
            )


def _mentions(text: str, flag: str) -> bool:
    return re.search(rf"{re.escape(flag)}(?![\w-])", text) is not None


def test_every_flag_is_in_its_commands_readme_section() -> None:
    from computer_history.cli import build_parser

    sections = _readme_sections()
    everywhere = sections["Global flags"]
    bad = []
    for path, flag in _command_flags(build_parser()):
        owner = next(
            (" ".join(path[:n]) for n in range(len(path), 0, -1) if " ".join(path[:n]) in sections),
            "",
        )
        if not (_mentions(sections.get(owner, ""), flag) or _mentions(everywhere, flag)):
            bad.append(f"{' '.join(path)} {flag}")
    assert not bad, f"H9: name each flag in its command's section of {_rel(CLI_README)}: {bad}"


CLI_HANDLERS = [path for path in sorted(CLI.glob("*.py")) if path.name != "app.py"]
CATCHES_A_LIBRARY_ERROR = {
    "computer_history/cli/backup.py::backup_arg::ValueError": "argparse's type hook: it turns"
    " date.fromisoformat's error into the ArgumentTypeError argparse prints",
    "computer_history/cli/timeline.py::date_arg::ValueError": "argparse's type hook: it turns"
    " date.fromisoformat's error into the ArgumentTypeError argparse prints",
    "computer_history/cli/classify.py::window_arg::ValueError": "argparse's type hook: it turns"
    " datetime.fromisoformat's error into the ArgumentTypeError argparse prints",
    "computer_history/cli/key_prompt.py::hidden_key::EOFError": "Ctrl-D at the hidden key prompt"
    " is an empty answer, refused as no key given",
    "computer_history/cli/key_prompt.py::hidden_key::KeyboardInterrupt": "Ctrl-C at the hidden"
    " key prompt stores nothing and fails without a traceback",
    "computer_history/cli/work_types.py::_confirmed::EOFError": "Ctrl-D at the bootstrap"
    " re-label's y/N prompt is a no",
    "computer_history/cli/work_types.py::_confirmed::KeyboardInterrupt": "Ctrl-C at the bootstrap"
    " re-label's y/N prompt is a no; the work types are already stored",
    "computer_history/cli/ingest.py::cmd_ingest::KeyboardInterrupt": "Ctrl-C is how ingest"
    " --watch stops, and it exits 0",
    "computer_history/cli/logs.py::cmd_logs::BrokenPipeError": "whatever reads stdout (head, a"
    " pager) closed it early, and nothing failed",
    "computer_history/cli/profile.py::checkout::OSError": "a .git it cannot read shows as not a"
    " checkout in the profile line",
    "computer_history/cli/profile.py::checkout::ValueError": "a .git file that points nowhere"
    " shows as not a checkout in the profile line",
    "computer_history/cli/update.py::cmd_update::KeyboardInterrupt": "Ctrl-C during update prints"
    " what update left in place and exits with its own code",
}


def _library_exception(caught: ast.expr, names: dict[str, str]) -> str | None:
    if isinstance(caught, ast.Name) and caught.id not in names:
        builtin = getattr(builtins, caught.id, None)
        is_exception = isinstance(builtin, type) and issubclass(builtin, BaseException)
        return caught.id if is_exception else None
    qualified = _qualified(caught, names)
    if qualified and qualified.partition(".")[0] in sys.stdlib_module_names:
        return qualified
    return None


def _library_catches(tree: ast.Module) -> list[tuple[str, int, str]]:
    """Each builtin or standard-library exception type an except clause names, directly or
    through a module-level tuple, with the top-level def it is in and its line.
    """
    names = _imported_names(tree)
    tuples = {
        target.id: node.value.elts
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found = []
    for statement in tree.body:
        owner = getattr(statement, "name", "<module>")
        for handler in ast.walk(statement):
            if not isinstance(handler, ast.ExceptHandler):
                continue
            if handler.type is None:
                found.append((owner, handler.lineno, "BaseException"))
                continue
            pending = [handler.type]
            while pending:
                caught = pending.pop()
                if isinstance(caught, ast.Tuple):
                    pending += caught.elts
                elif isinstance(caught, ast.Name) and caught.id in tuples:
                    pending += tuples[caught.id]
                elif name := _library_exception(caught, names):
                    found.append((owner, handler.lineno, name))
    return sorted(found, key=lambda catch: (catch[1], catch[2]))


def test_the_library_catch_check_sees_every_form() -> None:
    tree = ast.parse(
        "import sqlite3 as db\nimport json\nfrom urllib.error import URLError\n"
        "from computer_history.stable import InstallFailed\n"
        "FAILURES = (OSError, InstallFailed)\n"
        "def f():\n    try: pass\n    except (ValueError, db.Error): pass\n"
        "    except json.JSONDecodeError: pass\n    except URLError: pass\n"
        "    except FAILURES: pass\n    except InstallFailed: pass\n"
        "    except DomainError: pass\n    except: pass\n"
    )
    assert _library_catches(tree) == [
        ("f", 8, "ValueError"),
        ("f", 8, "sqlite3.Error"),
        ("f", 9, "json.JSONDecodeError"),
        ("f", 10, "urllib.error.URLError"),
        ("f", 11, "OSError"),
        ("f", 14, "BaseException"),
    ]


@pytest.mark.parametrize("path", CLI_HANDLERS, ids=_ids(CLI_HANDLERS))
def test_cli_handlers_catch_only_domain_exceptions(path: Path) -> None:
    bad = [
        f"line {line}: {name} in {owner}"
        for owner, line, name in _library_catches(_tree(path))
        if f"{_rel(path)}::{owner}::{name}" not in CATCHES_A_LIBRARY_ERROR
    ]
    assert not bad, (
        f"{_rel(path)}: A12: raise a CommandFailed subclass where the error happens and let"
        f" cli/app.py print it, or add '{_rel(path)}::<def>::<type>' to CATCHES_A_LIBRARY_ERROR"
        f" with the reason: {bad}"
    )


def test_every_library_catch_exemption_is_still_needed() -> None:
    used = {
        f"{_rel(path)}::{owner}::{name}"
        for path in CLI_HANDLERS
        for owner, _, name in _library_catches(_tree(path))
    }
    assert sorted(set(CATCHES_A_LIBRARY_ERROR) - used) == []


PACKAGE_INITS = sorted(PACKAGE.rglob("__init__.py"))


def _used_names(path: Path) -> set[str]:
    """Names this file imports, or reads as an attribute of a module it imports."""
    tree = _tree(path)
    modules = set(_imported_names(tree))
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            used |= {alias.name for alias in node.names}
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
        ):
            used.add(node.attr)
    return used


def _exports(init: Path) -> list[ast.Constant]:
    return [
        element
        for node in _tree(init).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets)
        and isinstance(node.value, ast.List | ast.Tuple)
        for element in node.value.elts
        if isinstance(element, ast.Constant)
    ]


EXPORTING_PACKAGES = [init for init in PACKAGE_INITS if _exports(init)]


@functools.cache
def _used_outside_package_inits() -> frozenset[str]:
    return frozenset(
        name for path in COMMENTED if path not in PACKAGE_INITS for name in _used_names(path)
    )


@pytest.mark.parametrize("init", EXPORTING_PACKAGES, ids=_ids(EXPORTING_PACKAGES))
def test_every_exported_name_is_used_outside_its_module(init: Path) -> None:
    bad = [
        f"{_rel(init)}:{element.lineno}: {element.value}"
        for element in _exports(init)
        if element.value not in _used_outside_package_inits()
    ]
    assert not bad, f"S11: drop these from __all__, nothing outside their module uses them: {bad}"


SWAP_HELPERS = PACKAGE / "store" / "paths.py"
OUTSIDE_THE_SWAP_HELPERS = [path for path in SOURCES if path != SWAP_HELPERS]
SWAPS_BY_HAND = {
    "computer_history/store/backup.py": "database files move with their sidecars under the"
    " SQLite lock that lives there, and the restore crash test in test_backups.py covers them",
}


def _renames(tree: ast.Module) -> list[tuple[int, str]]:
    """Each call that renames over a path: .rename, os.rename, os.replace and Path.replace."""
    names = _imported_names(tree)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        qualified = _qualified(node.func, names)
        if qualified in ("os.rename", "os.replace"):
            found.append((node.lineno, qualified))
        elif isinstance(node.func, ast.Attribute) and (
            node.func.attr == "rename"
            or (node.func.attr == "replace" and len(node.args) == 1 and not node.keywords)
        ):
            found.append((node.lineno, f".{node.func.attr}"))
    return found


def test_the_rename_check_sees_every_form() -> None:
    tree = ast.parse(
        "import os\nfrom os import replace as swap\n"
        "def f(path, other, moment, text):\n    path.rename(other)\n    os.rename(path, other)\n"
        "    os.replace(path, other)\n    swap(path, other)\n    path.replace(other)\n"
        "    text.replace('a', 'b')\n    moment.replace(microsecond=0)\n    os.link(path, other)\n"
    )
    assert _renames(tree) == [
        (4, ".rename"),
        (5, "os.rename"),
        (6, "os.replace"),
        (7, "os.replace"),
        (8, ".replace"),
    ]


@pytest.mark.parametrize("path", OUTSIDE_THE_SWAP_HELPERS, ids=_ids(OUTSIDE_THE_SWAP_HELPERS))
def test_files_and_directories_are_swapped_only_through_the_store_helpers(path: Path) -> None:
    if _rel(path) in SWAPS_BY_HAND:
        return
    bad = [f"{_rel(path)}:{line}: {name}" for line, name in _renames(_tree(path))]
    assert not bad, (
        "A13: write a file with replace_atomically and swap a directory with swap_directory"
        f" (store/paths.py), or add the file to SWAPS_BY_HAND with the reason: {bad}"
    )


def test_every_hand_written_swap_exemption_is_still_needed() -> None:
    used = {_rel(path) for path in OUTSIDE_THE_SWAP_HELPERS if _renames(_tree(path))}
    assert sorted(set(SWAPS_BY_HAND) - used) == []


def test_the_committed_tree_holds_no_real_labelled_windows() -> None:
    from computer_history.model_eval import FILE_KIND, is_real_window_file

    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True
    ).stdout.split(b"\0")
    real = [
        name.decode()
        for name in tracked
        if name
        and (path := REPO / name.decode()).is_file()
        and FILE_KIND.encode() in (content := path.read_bytes())
        and is_real_window_file(content.decode("utf-8", errors="replace"))
    ]

    assert not real, f"real labelled windows belong only in dev's eval folder: {real}"
