"""docs/agents/public-interface.json: every MCP tool and REST route an outside caller can use."""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO / "docs" / "agents" / "public-interface.json"
HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
NOT_PARAMETERS = ("self", "cls")

Interface = dict[str, list[dict[str, object]]]


def tool_name(call: ast.Call | None, function: str) -> str:
    if call is None:
        return function
    named = [k.value for k in call.keywords if k.arg == "name"]
    for value in [*named, *call.args[:1]]:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
    return function


def parameters(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """The arguments a caller passes; a framework-injected `Context` is not one."""
    found = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    return [
        arg.arg
        for arg in found
        if arg.arg not in NOT_PARAMETERS
        and not (arg.annotation and ast.unparse(arg.annotation).endswith("Context"))
    ]


def route_path(call: ast.Call | None) -> str | None:
    if call is None or not call.args:
        return None
    first = call.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value if first.value.startswith("/") else None
    return None


def extract(sources: Iterable[str]) -> Interface:
    """The MCP tools (`@x.tool`) and REST routes (`@x.get("/path")`) the sources declare."""
    tools: list[dict[str, object]] = []
    routes: list[dict[str, object]] = []
    for source in sources:
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for decorator in node.decorator_list:
                call = decorator if isinstance(decorator, ast.Call) else None
                target = call.func if call else decorator
                if not isinstance(target, ast.Attribute):
                    continue
                if target.attr == "tool":
                    name = tool_name(call, node.name)
                    tools.append({"name": name, "parameters": parameters(node)})
                elif target.attr in HTTP_METHODS and (path := route_path(call)):
                    routes.append({"method": target.attr.upper(), "path": path})
    return {
        "mcp_tools": sorted(tools, key=lambda tool: str(tool["name"])),
        "rest_routes": sorted(routes, key=lambda route: (str(route["path"]), str(route["method"]))),
    }


def repo_sources() -> list[str]:
    files = [*REPO.glob("*.py"), *(REPO / "computer_history").rglob("*.py")]
    return [path.read_text(encoding="utf-8") for path in sorted(files)]


def test_the_snapshot_matches_the_tools_and_routes_the_code_declares() -> None:
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    assert extract(repo_sources()) == snapshot, (
        f"MCP tools or REST routes changed. Update {SNAPSHOT.relative_to(REPO)} to match;"
        " changing it makes the pull request a one-way door (docs/agents/merge-risk.md,"
        " trigger 7), since an outside caller may depend on what was there."
    )


POC_SHAPED = """
@server.tool(annotations=readonly)
def get_usage(start: str, end: str, ctx: Context) -> dict:
    ...

@mcp.tool(name="list_projects")
async def projects(status: str | None = None, *, limit: int = 20) -> list:
    ...

@mcp.tool
def get_timeline(day: str) -> list:
    ...

def create_app():
    @app.middleware("http")
    async def log(request, call_next): ...

    @app.get("/health", summary="Check backend")
    def health(): ...

    @router.post("/exports")
    def export(body: dict): ...

    @cache.get(key)
    def cached(): ...
"""


def test_the_extractor_finds_tools_and_routes_in_the_proof_of_concept_shape() -> None:
    assert extract([POC_SHAPED]) == {
        "mcp_tools": [
            {"name": "get_timeline", "parameters": ["day"]},
            {"name": "get_usage", "parameters": ["start", "end"]},
            {"name": "list_projects", "parameters": ["status", "limit"]},
        ],
        "rest_routes": [
            {"method": "POST", "path": "/exports"},
            {"method": "GET", "path": "/health"},
        ],
    }
