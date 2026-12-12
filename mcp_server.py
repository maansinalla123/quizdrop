"""MCP tools: the plug between the teacher's Claude and QuizDrop.

Claude writes the questions and analyses results. QuizDrop only stores, serves and grades.
"""
from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, Field

from . import db

DEMO_WORKSPACE = os.environ.get("DEMO_WORKSPACE_KEY", "demo")
WORKSPACE_HEADER = "x-quizdrop-workspace"

mcp = MCPServer(
    name="QuizDrop",
    instructions=(
        "QuizDrop turns quizzes you write into live, shareable tests. Students open the student link on "
        "their phones, take the test with a timer, and QuizDrop grades it and keeps the results. "
        "When a teacher asks for a quiz or test: write good multiple-choice questions yourself, then call "
        "create_quiz. Give every question a short topic so results can be grouped. After creating, share "
        "the teacher link (to review, edit and publish) and the student link. When asked how a class did, "
        "call get_results and explain weak topics and common mistakes in plain words."
    ),
)


class Question(BaseModel):
    text: str = Field(description="The question shown to students.")
    options: list[str] = Field(description="2 to 6 answer options, without letters like 'A)'.")
    correct_index: int = Field(description="0-based index of the correct option in `options` (0 = first).")
    explanation: str = Field(default="", description="Short explanation shown to students after they submit.")
    topic: str = Field(default="", description="Short sub-topic, e.g. 'Newton's 2nd law'. Used for results by topic.")


def _workspace(ctx: Context) -> str:
    headers = ctx.headers or {}
    return headers.get(WORKSPACE_HEADER) or DEMO_WORKSPACE


def _base_url(ctx: Context) -> str:
    env = os.environ.get("PUBLIC_URL")
    if env:
        return env.rstrip("/")
    headers = ctx.headers or {}
    host = headers.get("x-forwarded-host") or headers.get("host") or "localhost:8000"
    proto = headers.get("x-forwarded-proto") or ("http" if host.startswith(("localhost", "127.")) else "https")
    return f"{proto}://{host}"


def _links(ctx: Context, quiz_id: str) -> dict[str, str]:
    base = _base_url(ctx)
    ws = _workspace(ctx)
    return {
        "teacher_link": f"{base}/w/{ws}/quiz/{quiz_id}",
        "student_link": f"{base}/q/{quiz_id}",
        "dashboard_link": f"{base}/w/{ws}",
    }


def _summary(ctx: Context, quiz: dict[str, Any]) -> dict[str, Any]:
    return {
        "quiz_id": quiz["id"],
        "title": quiz["title"],
        "question_count": len(quiz["questions"]),
        "time_limit_minutes": quiz["time_limit_minutes"],
        "published": quiz["published"],
        **_links(ctx, quiz["id"]),
    }


@mcp.tool()
def create_quiz(
    title: str,
    questions: list[Question],
    ctx: Context,
    time_limit_minutes: int = 15,
    description: str = "",
    publish: bool = False,
) -> dict[str, Any]:
    """Save a multiple-choice quiz in QuizDrop and get a shareable student link.

    Write all the questions yourself first. By default the quiz is saved as a draft so the teacher can
    review and edit it at the teacher link, then press Publish. Set publish=true only if the teacher
    explicitly says to make it live straight away.
    """
    try:
        quiz = db.create_quiz(
            _workspace(ctx), title, [q.model_dump() for q in questions],
            time_limit_minutes=time_limit_minutes, description=description, published=publish,
        )
    except db.Invalid as e:
        return {"error": str(e)}
    out = _summary(ctx, quiz)
    out["next_step"] = (
        "Live now: share the student link." if quiz["published"]
        else "Saved as a draft. Open the teacher link to review, edit and press Publish, then share the student link."
    )
    return out


@mcp.tool()
def list_quizzes(ctx: Context) -> dict[str, Any]:
    """List this teacher's quizzes with question counts, number of attempts and average score."""
    items = db.list_quizzes(_workspace(ctx))
    for it in items:
        it.update(_links(ctx, it["id"]))
    return {"quizzes": items, "dashboard_link": f"{_base_url(ctx)}/w/{_workspace(ctx)}"}


@mcp.tool()
def get_quiz(quiz_id: str, ctx: Context) -> dict[str, Any]:
    """Get a quiz with all its questions and answer keys, including any edits the teacher made in QuizDrop."""
    try:
        quiz = db.get_quiz(quiz_id, _workspace(ctx))
    except db.NotFound as e:
        return {"error": str(e)}
    out = _summary(ctx, quiz)
    out["description"] = quiz["description"]
    out["attempt_count"] = quiz["attempt_count"]
    out["questions"] = quiz["questions"]
    return out


@mcp.tool()
def add_questions(quiz_id: str, questions: list[Question], ctx: Context) -> dict[str, Any]:
    """Append more questions to the end of an existing quiz."""
    try:
        quiz = db.add_questions(quiz_id, _workspace(ctx), [q.model_dump() for q in questions])
    except (db.NotFound, db.Invalid) as e:
        return {"error": str(e)}
    return _summary(ctx, quiz)


@mcp.tool()
def set_published(quiz_id: str, published: bool, ctx: Context) -> dict[str, Any]:
    """Open (publish) or close a quiz for students."""
    try:
        quiz = db.update_quiz(quiz_id, _workspace(ctx), {"published": published})
    except (db.NotFound, db.Invalid) as e:
        return {"error": str(e)}
    return _summary(ctx, quiz)


@mcp.tool()
def get_results(quiz_id: str, ctx: Context) -> dict[str, Any]:
    """Get class results for a quiz: every student's score, the percent correct for each question,
    the most common wrong answer, and percent correct by topic. Use this to explain how the class did."""
    try:
        res = db.results(quiz_id, _workspace(ctx))
    except db.NotFound as e:
        return {"error": str(e)}
    res.update(_links(ctx, quiz_id))
    return res
