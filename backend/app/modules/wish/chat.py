"""D-57: the guide in the Wish Engine's guided chat. The chat's steps (wish, why, questions, moves) reuse the existing
wish routes; this file answers what the student types. The model only judges scope and phrases an answer; the server
decides what is shown: an out-of-scope question gets the fixed OUT_OF_SCOPE reply, and a model failure gets UNAVAILABLE.
Every question and reply is stored in wish.chat_messages."""
import logging

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from ... import db, policies
from ...config import config
from ...llm.chain import run_chain
from ...llm.errors import LlmUnavailable
from ...llm.run import LlmTask
from .prompts.chat_v1 import (CHAT_TEMPERATURE, CHAT_VERSION, COACH_VERSION, NO_FREE_TEXT, OUT_OF_SCOPE, UNAVAILABLE,
                              build_chat_prompt, build_coach_prompt, chat_json_schema, coach_json_schema, parse_chat,
                              parse_coach)
from .tables import chat_messages, moves, selected_moves, wishes

log = logging.getLogger("impact.wish.chat")
MAX_MESSAGE = 500
HISTORY_IN_PROMPT = 6
HISTORY_SHOWN = 50
# Questions per student per rolling day, counted from what is stored, so a restart doesn't reset it (the in-memory
# limits in platform/rate_limit.py also apply). It also bounds how many messages a student can store.
DAILY_QUESTIONS = 60


class ChatError(ValueError):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def _public(r) -> dict:
    return {"id": str(r.id), "role": r.role, "stage": r.stage, "body": r.body, "inScope": r.in_scope,
            "action": r.action, "createdAt": r.created_at}


async def _own_wish(c, user_id: str, wish_id: str | None):
    if not wish_id:
        return None
    return (await c.execute(select(wishes).where(wishes.c.id == wish_id, wishes.c.user_id == user_id))).first()


async def history(user_id: str, wish_id: str | None) -> list[dict]:
    async with db.read() as c:
        q = select(chat_messages).where(chat_messages.c.user_id == user_id)
        q = q.where(chat_messages.c.wish_id == wish_id) if wish_id else q.where(chat_messages.c.wish_id.is_(None))
        # A question and its reply are saved in one transaction, so they share created_at; newest first, the reply
        # ("guide") sorts before its question ("student"), and reversing puts the question first.
        rows = (await c.execute(q.order_by(chat_messages.c.created_at.desc(), chat_messages.c.role.asc())
                                .limit(HISTORY_SHOWN))).all()
    return [_public(r) for r in reversed(rows)]


async def _context(c, user_id: str, w, stage: str, wish_text: str | None) -> dict:
    """What the guide knows: the wish, the student's answers, and the moves on screen (the latest options for the
    open step, then the moves already picked)."""
    ctx: dict = {"stage": stage, "wishText": (w.text if w else None) or wish_text}
    if not w:
        return ctx
    ctx.update(why=w.why, followUps=w.follow_ups or [])
    picked = (await c.execute(select(selected_moves).where(selected_moves.c.wish_id == w.id,
                                                           selected_moves.c.status != "abandoned")
                              .order_by(selected_moves.c.step))).all()
    shown = (await c.execute(select(moves).where(moves.c.wish_id == w.id, moves.c.step == len(picked) + 1)
                             .order_by(moves.c.reroll_index.desc(), moves.c.position).limit(3))).all()
    ctx["moves"] = [r.payload for r in shown] + [s.contract["move"] for s in picked]
    return ctx


def _merge_on_screen(ctx: dict, on_screen: dict | None) -> dict:
    """The intake saves the student's "why" and answers only when they move on, so the browser sends what is on
    screen. It only adds to what the guide knows about this student's own wish; saved values come first."""
    if not on_screen:
        return ctx
    if not ctx.get("why") and on_screen.get("why"):
        ctx["why"] = on_screen["why"]
    if not ctx.get("followUps") and on_screen.get("followUps"):
        ctx["followUps"] = on_screen["followUps"]
    if on_screen.get("question"):
        ctx["onScreen"] = {"question": on_screen["question"], "answers": on_screen.get("answers") or []}
    return ctx


async def ask(user_id: str, wish_id: str | None, stage: str, message: str, wish_text: str | None = None,
              on_screen: dict | None = None) -> dict:
    """Answer one free-text question. Returns the stored student and guide messages."""
    rule = policies.wish_chat()
    message = " ".join(message.split())
    if not message:
        raise ChatError("Type a question first.")
    if len(message) > MAX_MESSAGE:
        raise ChatError(f"Keep questions under {MAX_MESSAGE} characters.")
    since = datetime.now(timezone.utc) - timedelta(days=1)
    async with db.read() as c:
        asked = (await c.execute(select(func.count()).select_from(chat_messages).where(
            chat_messages.c.user_id == user_id, chat_messages.c.role == "student",
            chat_messages.c.created_at > since))).scalar()
        if asked >= DAILY_QUESTIONS:
            raise ChatError(f"You've asked {DAILY_QUESTIONS} questions today. Try again tomorrow; everything else "
                            "still works.", 429)
        w = await _own_wish(c, user_id, wish_id)
        if wish_id and not w:
            wish_id = None  # not saved yet (or not theirs): answer without it, store without it
        ctx = _merge_on_screen(await _context(c, user_id, w, stage, wish_text), on_screen)
    past = (await history(user_id, wish_id))[-HISTORY_IN_PROMPT:]
    ctx["history"] = [{"role": m["role"], "body": m["body"]} for m in past]

    meta: dict = {"provider": None, "model": None, "prompt_version": CHAT_VERSION}
    if not rule.free_text():
        in_scope, reply, action = None, NO_FREE_TEXT, None
    else:
        try:
            r = await run_chain(LlmTask(schema=chat_json_schema, temperature=CHAT_TEMPERATURE,
                                        build=lambda h: build_chat_prompt(ctx, message, h), parse=parse_chat),
                                budget_ms=config.questions_budget_ms)
            in_scope, action = r.value["inScope"], r.value["action"]
            reply = r.value["reply"] if in_scope else OUT_OF_SCOPE
            meta.update(provider=r.backend.provider, model=r.backend.model)
        except LlmUnavailable as e:
            log.error("chat failed: %s", e)
            in_scope, reply, action = None, UNAVAILABLE, None
    async with db.tx() as c:
        rows = []
        for role, body, scope, act in (("student", message, in_scope, None), ("guide", reply, in_scope, action)):
            rows.append((await c.execute(chat_messages.insert().values(
                user_id=user_id, wish_id=wish_id, role=role, stage=stage, body=body, in_scope=scope, action=act,
                **(meta if role == "guide" else {})).returning(chat_messages))).first())
    return {"messages": [_public(r) for r in rows]}


async def coach(user_id: str, selected_move_id: str | None, wish_id: str | None, summary: str, files: int,
                links: int) -> dict:
    """Check an evidence write-up: only what is missing and questions to answer, never text to paste (D-57)."""
    if not policies.wish_chat().free_text():
        raise ChatError("Write-up checks are switched off.", 403)
    summary = summary.strip()
    if len(summary) < 10:
        raise ChatError("Write a sentence or two first, then check it.")
    async with db.read() as c:
        move = None
        if selected_move_id:
            s = (await c.execute(select(selected_moves).where(selected_moves.c.id == selected_move_id,
                                                              selected_moves.c.user_id == user_id))).first()
            if not s:
                raise ChatError("Move not found.", 404)
            move, wish_id = s.contract["move"], str(s.wish_id)
        w = await _own_wish(c, user_id, wish_id)
        if not w:
            raise ChatError("Wish not found.", 404)
    ctx = {"wishText": w.text, "move": move, "files": files, "links": links}
    try:
        r = await run_chain(LlmTask(schema=coach_json_schema, temperature=CHAT_TEMPERATURE,
                                    build=lambda h: build_coach_prompt(ctx, summary, h), parse=parse_coach),
                            budget_ms=config.questions_budget_ms)
    except LlmUnavailable as e:
        log.error("coach failed: %s", e)
        raise ChatError("The check isn't available right now. You can still submit.", 503) from None
    return {**r.value, "promptVersion": COACH_VERSION}
