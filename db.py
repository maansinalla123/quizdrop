"""Database layer for QuizDrop.

Works with SQLite locally and Postgres in production (set DATABASE_URL).
No AI anywhere in here: just storing, editing and grading.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Integer, MetaData, String, Table, Text,
    create_engine, delete, func, insert, select, update,
)


def _db_url() -> str:
    url = os.environ.get("DATABASE_URL", "sqlite:///./quizdrop.db")
    # Render / Neon / Heroku style URLs
    if url.startswith("postgres://"):
        url = "postgresql+psycopg2://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


_url = _db_url()
engine = create_engine(
    _url,
    pool_pre_ping=True,
    connect_args={"check_same_thread": False} if _url.startswith("sqlite") else {},
)
metadata = MetaData()

workspaces = Table(
    "workspaces", metadata,
    Column("key", String(40), primary_key=True),
    Column("name", String(200), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

quizzes = Table(
    "quizzes", metadata,
    Column("id", String(20), primary_key=True),
    Column("workspace_key", String(40), ForeignKey("workspaces.key"), nullable=False, index=True),
    Column("title", String(300), nullable=False),
    Column("description", Text, nullable=False, default=""),
    Column("time_limit_minutes", Integer, nullable=False, default=15),
    Column("published", Boolean, nullable=False, default=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

questions = Table(
    "questions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("quiz_id", String(20), ForeignKey("quizzes.id"), nullable=False, index=True),
    Column("position", Integer, nullable=False),
    Column("text", Text, nullable=False),
    Column("options", Text, nullable=False),  # JSON list of strings
    Column("correct_index", Integer, nullable=False),
    Column("explanation", Text, nullable=False, default=""),
    Column("topic", String(200), nullable=False, default=""),
)

attempts = Table(
    "attempts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("quiz_id", String(20), ForeignKey("quizzes.id"), nullable=False, index=True),
    Column("student_name", String(200), nullable=False),
    Column("answers", Text, nullable=False),  # JSON {question_id: {"chosen": int|None, "correct": bool}}
    Column("score", Integer, nullable=False),
    Column("total", Integer, nullable=False),
    Column("seconds_taken", Integer, nullable=True),
    Column("submitted_at", DateTime(timezone=True), nullable=False),
)


def now() -> datetime:
    return datetime.now(timezone.utc)


def init_db() -> None:
    metadata.create_all(engine)


class NotFound(Exception):
    pass


class Invalid(Exception):
    pass


# ---------------------------------------------------------------- validation

def clean_questions(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Check and normalise a list of question dicts. Raises Invalid with a readable message."""
    if not isinstance(raw, list) or not raw:
        raise Invalid("A quiz needs at least one question.")
    if len(raw) > 200:
        raise Invalid("A quiz can have at most 200 questions.")
    out = []
    for i, q in enumerate(raw, start=1):
        text = str(q.get("text") or q.get("question") or "").strip()
        options = [str(o).strip() for o in (q.get("options") or []) if str(o).strip()]
        if not text:
            raise Invalid(f"Question {i} has no text.")
        if not 2 <= len(options) <= 6:
            raise Invalid(f"Question {i} needs between 2 and 6 non-empty options.")
        try:
            correct = int(q.get("correct_index", q.get("correct_option_index")))
        except (TypeError, ValueError):
            raise Invalid(f"Question {i} is missing correct_index.")
        if not 0 <= correct < len(options):
            raise Invalid(f"Question {i}: correct_index must be between 0 and {len(options) - 1}.")
        item = {
            "text": text,
            "options": options,
            "correct_index": correct,
            "explanation": str(q.get("explanation") or "").strip(),
            "topic": str(q.get("topic") or "").strip()[:200],
        }
        if q.get("id") is not None:
            item["id"] = int(q["id"])
        out.append(item)
    return out


# ---------------------------------------------------------------- workspaces

def create_workspace(name: str, key: str | None = None) -> dict[str, Any]:
    name = (name or "").strip()[:200] or "My classroom"
    key = key or secrets.token_urlsafe(12).replace("-", "x").replace("_", "y")
    with engine.begin() as c:
        c.execute(insert(workspaces).values(key=key, name=name, created_at=now()))
    return {"key": key, "name": name}


def get_workspace(key: str) -> dict[str, Any]:
    with engine.connect() as c:
        row = c.execute(select(workspaces).where(workspaces.c.key == key)).mappings().first()
    if not row:
        raise NotFound("Workspace not found.")
    return dict(row)


def ensure_workspace(key: str, name: str) -> None:
    try:
        get_workspace(key)
    except NotFound:
        create_workspace(name, key=key)


# ---------------------------------------------------------------- quizzes

def _question_rows(c, quiz_id: str) -> list[dict[str, Any]]:
    rows = c.execute(
        select(questions).where(questions.c.quiz_id == quiz_id).order_by(questions.c.position, questions.c.id)
    ).mappings().all()
    return [
        {
            "id": r["id"],
            "text": r["text"],
            "options": json.loads(r["options"]),
            "correct_index": r["correct_index"],
            "explanation": r["explanation"],
            "topic": r["topic"],
        }
        for r in rows
    ]


def _quiz_row(c, quiz_id: str, workspace_key: str | None = None) -> dict[str, Any]:
    q = select(quizzes).where(quizzes.c.id == quiz_id)
    if workspace_key is not None:
        q = q.where(quizzes.c.workspace_key == workspace_key)
    row = c.execute(q).mappings().first()
    if not row:
        raise NotFound(f"Quiz '{quiz_id}' not found.")
    return dict(row)


def create_quiz(workspace_key: str, title: str, qs: list[dict[str, Any]], time_limit_minutes: int = 15,
                description: str = "", published: bool = False) -> dict[str, Any]:
    title = (title or "").strip()[:300]
    if not title:
        raise Invalid("The quiz needs a title.")
    qs = clean_questions(qs)
    tl = max(1, min(int(time_limit_minutes or 15), 300))
    quiz_id = secrets.token_urlsafe(6).replace("-", "x").replace("_", "y")
    t = now()
    with engine.begin() as c:
        c.execute(insert(quizzes).values(
            id=quiz_id, workspace_key=workspace_key, title=title, description=(description or "").strip(),
            time_limit_minutes=tl, published=bool(published), created_at=t, updated_at=t,
        ))
        for pos, q in enumerate(qs):
            c.execute(insert(questions).values(
                quiz_id=quiz_id, position=pos, text=q["text"], options=json.dumps(q["options"]),
                correct_index=q["correct_index"], explanation=q["explanation"], topic=q["topic"],
            ))
    return get_quiz(quiz_id, workspace_key)


def get_quiz(quiz_id: str, workspace_key: str | None = None) -> dict[str, Any]:
    with engine.connect() as c:
        quiz = _quiz_row(c, quiz_id, workspace_key)
        quiz["questions"] = _question_rows(c, quiz_id)
        n = c.execute(select(func.count()).select_from(attempts).where(attempts.c.quiz_id == quiz_id)).scalar()
    quiz["attempt_count"] = int(n or 0)
    return quiz


def list_quizzes(workspace_key: str) -> list[dict[str, Any]]:
    with engine.connect() as c:
        rows = c.execute(
            select(quizzes).where(quizzes.c.workspace_key == workspace_key).order_by(quizzes.c.created_at.desc())
        ).mappings().all()
        out = []
        for r in rows:
            nq = c.execute(select(func.count()).select_from(questions).where(questions.c.quiz_id == r["id"])).scalar()
            stats = c.execute(
                select(func.count(), func.avg(attempts.c.score * 100.0 / attempts.c.total))
                .where(attempts.c.quiz_id == r["id"])
            ).first()
            out.append({
                "id": r["id"], "title": r["title"], "published": r["published"],
                "time_limit_minutes": r["time_limit_minutes"], "question_count": int(nq or 0),
                "attempt_count": int(stats[0] or 0),
                "average_percent": round(float(stats[1]), 1) if stats[1] is not None else None,
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            })
    return out


def update_quiz(quiz_id: str, workspace_key: str, data: dict[str, Any]) -> dict[str, Any]:
    """Update quiz fields. If 'questions' is given, it is the full new list (ids keep existing questions)."""
    with engine.begin() as c:
        _quiz_row(c, quiz_id, workspace_key)
        vals: dict[str, Any] = {"updated_at": now()}
        if "title" in data:
            title = str(data["title"] or "").strip()[:300]
            if not title:
                raise Invalid("The quiz needs a title.")
            vals["title"] = title
        if "description" in data:
            vals["description"] = str(data["description"] or "").strip()
        if "time_limit_minutes" in data:
            vals["time_limit_minutes"] = max(1, min(int(data["time_limit_minutes"] or 15), 300))
        if "published" in data:
            vals["published"] = bool(data["published"])
        c.execute(update(quizzes).where(quizzes.c.id == quiz_id).values(**vals))

        if "questions" in data:
            qs = clean_questions(data["questions"])
            existing = {r["id"] for r in _question_rows(c, quiz_id)}
            keep = set()
            for pos, q in enumerate(qs):
                fields = dict(
                    position=pos, text=q["text"], options=json.dumps(q["options"]),
                    correct_index=q["correct_index"], explanation=q["explanation"], topic=q["topic"],
                )
                if q.get("id") in existing:
                    c.execute(update(questions).where(questions.c.id == q["id"]).values(**fields))
                    keep.add(q["id"])
                else:
                    c.execute(insert(questions).values(quiz_id=quiz_id, **fields))
            gone = existing - keep
            if gone:
                c.execute(delete(questions).where(questions.c.id.in_(gone)))
    return get_quiz(quiz_id, workspace_key)


def add_questions(quiz_id: str, workspace_key: str, new_qs: list[dict[str, Any]]) -> dict[str, Any]:
    new_qs = clean_questions(new_qs)
    with engine.begin() as c:
        _quiz_row(c, quiz_id, workspace_key)
        start = len(_question_rows(c, quiz_id))
        for i, q in enumerate(new_qs):
            c.execute(insert(questions).values(
                quiz_id=quiz_id, position=start + i, text=q["text"], options=json.dumps(q["options"]),
                correct_index=q["correct_index"], explanation=q["explanation"], topic=q["topic"],
            ))
        c.execute(update(quizzes).where(quizzes.c.id == quiz_id).values(updated_at=now()))
    return get_quiz(quiz_id, workspace_key)


def delete_quiz(quiz_id: str, workspace_key: str) -> None:
    with engine.begin() as c:
        _quiz_row(c, quiz_id, workspace_key)
        c.execute(delete(attempts).where(attempts.c.quiz_id == quiz_id))
        c.execute(delete(questions).where(questions.c.quiz_id == quiz_id))
        c.execute(delete(quizzes).where(quizzes.c.id == quiz_id))


# ---------------------------------------------------------------- taking a quiz

def public_quiz(quiz_id: str) -> dict[str, Any]:
    """What a student sees: no answers, no explanations."""
    quiz = get_quiz(quiz_id)
    return {
        "id": quiz["id"], "title": quiz["title"], "description": quiz["description"],
        "time_limit_minutes": quiz["time_limit_minutes"], "published": quiz["published"],
        "questions": [{"id": q["id"], "text": q["text"], "options": q["options"]} for q in quiz["questions"]]
        if quiz["published"] else [],
    }


def submit_attempt(quiz_id: str, student_name: str, answers: dict[str, Any], seconds_taken: int | None) -> dict[str, Any]:
    """Grade by comparing each chosen option with the answer key. Plain code, no AI."""
    name = (student_name or "").strip()[:200]
    if not name:
        raise Invalid("Please enter your name.")
    quiz = get_quiz(quiz_id)
    if not quiz["published"]:
        raise Invalid("This quiz is not open yet.")
    graded: dict[str, Any] = {}
    review = []
    score = 0
    for q in quiz["questions"]:
        raw = answers.get(str(q["id"]))
        chosen = int(raw) if raw is not None and str(raw).lstrip("-").isdigit() else None
        if chosen is not None and not 0 <= chosen < len(q["options"]):
            chosen = None
        ok = chosen == q["correct_index"]
        score += ok
        graded[str(q["id"])] = {"chosen": chosen, "correct": ok}
        review.append({
            "id": q["id"], "text": q["text"], "options": q["options"], "chosen": chosen,
            "correct_index": q["correct_index"], "is_correct": ok, "explanation": q["explanation"],
        })
    total = len(quiz["questions"])
    with engine.begin() as c:
        c.execute(insert(attempts).values(
            quiz_id=quiz_id, student_name=name, answers=json.dumps(graded), score=score, total=total,
            seconds_taken=int(seconds_taken) if seconds_taken is not None else None, submitted_at=now(),
        ))
    return {"score": score, "total": total, "percent": round(100 * score / total, 1) if total else 0, "review": review}


# ---------------------------------------------------------------- results

def results(quiz_id: str, workspace_key: str) -> dict[str, Any]:
    quiz = get_quiz(quiz_id, workspace_key)
    with engine.connect() as c:
        rows = c.execute(
            select(attempts).where(attempts.c.quiz_id == quiz_id).order_by(attempts.c.score.desc(), attempts.c.submitted_at)
        ).mappings().all()
    students = []
    per_q: dict[int, dict[str, Any]] = {
        q["id"]: {"answered": 0, "correct": 0, "choices": [0] * len(q["options"])} for q in quiz["questions"]
    }
    for r in rows:
        ans = json.loads(r["answers"])
        students.append({
            "name": r["student_name"], "score": r["score"], "total": r["total"],
            "percent": round(100 * r["score"] / r["total"], 1) if r["total"] else 0,
            "seconds_taken": r["seconds_taken"], "submitted_at": r["submitted_at"].isoformat(),
        })
        for qid, a in ans.items():
            s = per_q.get(int(qid))
            if s is None:
                continue  # question deleted after this attempt
            s["answered"] += 1
            s["correct"] += bool(a.get("correct"))
            ch = a.get("chosen")
            if ch is not None and 0 <= ch < len(s["choices"]):
                s["choices"][ch] += 1

    question_stats = []
    topics: dict[str, list[int]] = {}
    for i, q in enumerate(quiz["questions"], start=1):
        s = per_q[q["id"]]
        pct = round(100 * s["correct"] / s["answered"], 1) if s["answered"] else None
        wrong = [(n, idx) for idx, n in enumerate(s["choices"]) if idx != q["correct_index"] and n]
        common_wrong = q["options"][max(wrong)[1]] if wrong else None
        question_stats.append({
            "number": i, "id": q["id"], "text": q["text"], "topic": q["topic"],
            "correct_answer": q["options"][q["correct_index"]], "answered": s["answered"],
            "percent_correct": pct, "most_common_wrong_answer": common_wrong, "choice_counts": s["choices"],
        })
        if q["topic"]:
            t = topics.setdefault(q["topic"], [0, 0])
            t[0] += s["correct"]
            t[1] += s["answered"]

    avg = (
        round(100 * sum(r["score"] / r["total"] for r in rows if r["total"]) / len(rows), 1) if rows else None
    )
    return {
        "quiz_id": quiz["id"], "title": quiz["title"], "attempt_count": len(students),
        "average_percent": avg,
        "highest_percent": max((s["percent"] for s in students), default=None),
        "lowest_percent": min((s["percent"] for s in students), default=None),
        "students": students,
        "questions": question_stats,
        "topics": [
            {"topic": k, "percent_correct": round(100 * v[0] / v[1], 1) if v[1] else None, "answers": v[1]}
            for k, v in sorted(topics.items())
        ],
    }
