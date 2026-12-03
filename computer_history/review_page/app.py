from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from computer_history.model_eval.review import (
    Action,
    Field,
    Key,
    KeyRefused,
    Moment,
    Queue,
    ReviewSession,
    SessionChanged,
    apply_key,
    write_real_windows,
    write_session,
)
from computer_history.review_page.page import index_page, item_fragment, queue_page

REVIEW_HOST = "127.0.0.1"
ALLOWED_HOSTS = ("127.0.0.1", "localhost")
MAX_COUNTED_SECONDS = 120.0
JSON_TYPE = "application/json"
SCRIPT = Path(__file__).with_name("review.js")


class KeyBody(BaseModel):
    action: Action
    field: Field | None = None
    delta: int = 0
    value: str | None = None
    number: int = 0


def review_app(
    sessions: Mapping[Queue, ReviewSession],
    missing: Mapping[Queue, str],
    *,
    sitting: str,
    clock: Callable[[], datetime],
    timer: Callable[[], float],
) -> FastAPI:
    """The labelling page's routes over the opened queues, for requests to the loopback host."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(ALLOWED_HOSTS))
    shown: dict[Queue, tuple[int | None, float]] = {}
    one_key_at_a_time = threading.Lock()

    def opened(name: str) -> ReviewSession:
        for queue, session in sessions.items():
            if queue.value == name:
                return session
        raise HTTPException(404, f"no {name} queue")

    def fragment(session: ReviewSession) -> str:
        index = session.current()
        if shown.get(session.queue, (None, 0.0))[0] != index:
            shown[session.queue] = (index, timer())
        return item_fragment(session)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return index_page(sessions, missing)

    @app.get("/review.js")
    def script() -> Response:
        return Response(SCRIPT.read_text(encoding="utf-8"), media_type="text/javascript")

    @app.get("/{name}", response_class=HTMLResponse)
    def page(name: str) -> str:
        session = opened(name)
        fragment(session)
        return queue_page(session)

    @app.post("/{name}/key")
    def key(name: str, body: KeyBody, request: Request) -> JSONResponse:
        if request.headers.get("content-type", "").split(";")[0].strip() != JSON_TYPE:
            raise HTTPException(415, "send keys as JSON")
        session = opened(name)
        with one_key_at_a_time:
            now = timer()
            since = shown[session.queue][1] if session.queue in shown else now
            moment = Moment(clock(), min(now - since, MAX_COUNTED_SECONDS), sitting)
            pressed = Key(body.action, body.field, body.delta, body.value, body.number)
            try:
                apply_key(session, pressed, moment)
                write_session(session)
            except KeyRefused as refused:
                return JSONResponse({"error": str(refused)}, status_code=409)
            except SessionChanged as changed:
                return JSONResponse({"error": changed.message}, status_code=409)
            if session.queue is Queue.LABEL:
                write_real_windows(session)
            return JSONResponse({"html": fragment(session)})

    return app


def serve(app: FastAPI, port: int) -> None:
    """Serve the page on the loopback address until interrupted."""
    uvicorn.run(app, host=REVIEW_HOST, port=port, log_config=None, access_log=False)
