"""QuizDrop web app + MCP endpoint in one process (flat layout: run with `uvicorn main:app`).

  /                         landing page (get your own connector URL)
  /w/<workspace>            teacher dashboard
  /w/<workspace>/quiz/<id>  edit a quiz, publish it, see results
  /q/<id>                   student test page
  /mcp                      MCP endpoint (demo workspace)
  /w/<workspace>/mcp        MCP endpoint for one teacher's workspace
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from starlette.routing import Mount

import db
from mcp_server import DEMO_WORKSPACE, WORKSPACE_HEADER, mcp

STATIC = Path(__file__).resolve().parent  # all files sit flat in the repo root
STATIC_FILES = {"style.css", "common.js"}

# ------------------------------------------------------------------ setup

db.init_db()
db.ensure_workspace(DEMO_WORKSPACE, "Demo classroom")
if not db.list_quizzes(DEMO_WORKSPACE):
    db.create_quiz(
        DEMO_WORKSPACE,
        "Sample: Newton's Laws of Motion (Class 9)",
        [
            {"text": "Which law says an object stays at rest or in uniform motion unless acted on by a net force?",
             "options": ["Newton's first law", "Newton's second law", "Newton's third law", "Law of gravitation"],
             "correct_index": 0, "explanation": "The first law is the law of inertia.", "topic": "First law"},
            {"text": "A 2 kg ball accelerates at 3 m/s². What net force acts on it?",
             "options": ["1.5 N", "5 N", "6 N", "9 N"], "correct_index": 2,
             "explanation": "F = m × a = 2 × 3 = 6 N.", "topic": "Second law"},
            {"text": "When you push a wall, the wall pushes back on you. This is an example of:",
             "options": ["Inertia", "Action and reaction", "Friction", "Momentum loss"], "correct_index": 1,
             "explanation": "Newton's third law: every action has an equal and opposite reaction.", "topic": "Third law"},
        ],
        time_limit_minutes=5,
        description="A sample quiz. Ask Claude to make a real one!",
        published=True,
    )

# ------------------------------------------------------------------ web app

web = FastAPI(title="QuizDrop", docs_url=None, redoc_url=None)


@web.get("/static/{name}", include_in_schema=False)
def static_file(name: str):
    # only serve the two shared front-end files, never the Python source
    if name not in STATIC_FILES:
        raise HTTPException(404, "Not found")
    return FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})


def _page(name: str) -> FileResponse:
    return FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})


@web.get("/", include_in_schema=False)
def landing():
    return _page("index.html")


@web.get("/w/{key}", include_in_schema=False)
def dashboard_page(key: str):
    return _page("dashboard.html")


@web.get("/w/{key}/quiz/{quiz_id}", include_in_schema=False)
def edit_page(key: str, quiz_id: str):
    return _page("edit.html")


@web.get("/q/{quiz_id}", include_in_schema=False)
def take_page(quiz_id: str):
    return _page("take.html")


@web.get("/health")
def health():
    return {"ok": True}


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except db.NotFound as e:
        raise HTTPException(404, str(e))
    except db.Invalid as e:
        raise HTTPException(400, str(e))


@web.post("/api/workspaces")
def api_create_workspace(payload: dict[str, Any] = Body(...)):
    ws = db.create_workspace(str(payload.get("name") or ""))
    return {"key": ws["key"], "name": ws["name"]}


@web.get("/api/w/{key}")
def api_workspace(key: str):
    ws = _guard(db.get_workspace, key)
    return {"key": ws["key"], "name": ws["name"], "is_demo": key == DEMO_WORKSPACE, "quizzes": db.list_quizzes(key)}


@web.post("/api/w/{key}/quiz")
def api_new_quiz(key: str, payload: dict[str, Any] = Body(default={})):
    _guard(db.get_workspace, key)
    quiz = _guard(
        db.create_quiz, key, str(payload.get("title") or "Untitled quiz"),
        [{"text": "New question", "options": ["Option 1", "Option 2", "Option 3", "Option 4"], "correct_index": 0}],
    )
    return {"id": quiz["id"]}


@web.get("/api/w/{key}/quiz/{quiz_id}")
def api_get_quiz(key: str, quiz_id: str):
    return _guard(db.get_quiz, quiz_id, key)


@web.put("/api/w/{key}/quiz/{quiz_id}")
def api_update_quiz(key: str, quiz_id: str, payload: dict[str, Any] = Body(...)):
    allowed = {k: payload[k] for k in ("title", "description", "time_limit_minutes", "published", "questions") if k in payload}
    return _guard(db.update_quiz, quiz_id, key, allowed)


@web.delete("/api/w/{key}/quiz/{quiz_id}")
def api_delete_quiz(key: str, quiz_id: str):
    _guard(db.delete_quiz, quiz_id, key)
    return {"ok": True}


@web.get("/api/w/{key}/quiz/{quiz_id}/results")
def api_results(key: str, quiz_id: str):
    return _guard(db.results, quiz_id, key)


@web.get("/api/q/{quiz_id}")
def api_public_quiz(quiz_id: str):
    return _guard(db.public_quiz, quiz_id)


@web.post("/api/q/{quiz_id}/submit")
def api_submit(quiz_id: str, payload: dict[str, Any] = Body(...)):
    answers = payload.get("answers") or {}
    if not isinstance(answers, dict):
        raise HTTPException(400, "answers must be an object")
    return _guard(db.submit_attempt, quiz_id, str(payload.get("name") or ""), answers, payload.get("seconds_taken"))


@web.exception_handler(HTTPException)
async def _http_error(request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


# ------------------------------------------------------------------ combine MCP + web

# host="0.0.0.0" turns off localhost-only Host checks so it works behind Render/Railway.
mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")
mcp_app.router.routes.append(Mount("/", app=web))

_WS_MCP = re.compile(r"^/w/([A-Za-z0-9_\-]{1,40})/mcp/?$")


class WorkspaceRouter:
    """Maps /w/<key>/mcp to /mcp and passes the workspace key to the tools as a header."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path", "")
            m = _WS_MCP.match(path)
            headers = [(k, v) for k, v in scope.get("headers", []) if k.decode().lower() != WORKSPACE_HEADER]
            if m:
                key = m.group(1)
                try:
                    db.get_workspace(key)
                except db.NotFound:
                    resp = JSONResponse({"error": "Unknown QuizDrop workspace. Get your link at the home page."}, 404)
                    await resp(scope, receive, send)
                    return
                headers.append((WORKSPACE_HEADER.encode(), key.encode()))
                scope = dict(scope, path="/mcp", raw_path=b"/mcp")
            elif path in ("/mcp", "/mcp/"):
                scope = dict(scope, path="/mcp", raw_path=b"/mcp")
            scope = dict(scope, headers=headers)
        await self.app(scope, receive, send)


app = WorkspaceRouter(mcp_app)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
