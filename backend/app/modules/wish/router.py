"""Wish routes (docs/API.md, Module 2). From the Wish Engine's routes/student.py, keyed by the signed-in user."""
import re
from typing import Annotated

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, conlist

from ...llm.errors import LlmUnavailable
from ...platform.auth import CurrentUser, User
from ...platform.http import UUID_RE, err, ok, parse, read_json
from ...platform.rate_limit import limited, rules
from ...platform.security import client_ip
from . import chat, service
from .engine.wishes import wishes as starter_wishes
from .vocab import Archetype, Domain, Focus

router = APIRouter(prefix="/api/v1")
Uuid = Field(pattern=UUID_RE)


class Prior(BaseModel):
    chips: conlist(Annotated[str, Field(max_length=40)], max_length=10)
    text: str | None = Field(default=None, max_length=1000)


class FollowUp(BaseModel):
    question: str = Field(max_length=200)
    answer: str = Field(max_length=80)
    note: str | None = Field(default=None, max_length=200)


class WishBody(BaseModel):
    id: str = Uuid
    text: str | None = Field(default=None, min_length=1, max_length=500)
    fromChip: bool | None = None
    type: str | None = Field(default=None, pattern=r"^(open_ended|fixed)$")
    focus: conlist(Focus, max_length=10) | None = None
    domains: conlist(Domain, max_length=10) | None = None
    guessedType: str | None = Field(default=None, pattern=r"^(open_ended|fixed)$")
    guessedFocus: conlist(Focus, max_length=10) | None = None
    guessedDomains: conlist(Domain, max_length=10) | None = None
    archetype: Archetype | None = None
    why: str | None = Field(default=None, max_length=1000)
    priorAttempts: Prior | None = None
    followUps: conlist(FollowUp, max_length=5) | None = None


def _e(e: Exception):
    return err(str(e), getattr(e, "status", 400))


@router.get("/chips")
async def chips():
    return ok(chips=starter_wishes)


@router.get("/wishes")
async def list_wishes(user: CurrentUser = User):
    return ok(wishes=_j(await service.list_wishes(user.id)))


@router.get("/wishes/{wish_id}")
async def get_wish(wish_id: str, user: CurrentUser = User):
    try:
        return ok(wish=_j(await service.get_wish(user.id, wish_id)))
    except service.WishError as e:
        return _e(e)


@router.post("/wishes")
async def upsert(req: Request, user: CurrentUser = User):
    if rl := limited((rules.write_ip, client_ip(req))):
        return rl
    p = parse(WishBody, await read_json(req, 8192))
    if isinstance(p, JSONResponse):
        return p
    try:
        await service.upsert_wish(user.id, p.id, p.model_dump(exclude_unset=True, exclude={"id"}))
    except service.WishError as e:
        return _e(e)
    return ok()


class StatusBody(BaseModel):
    status: str = Field(pattern=r"^(active|completed|abandoned)$")


@router.post("/wishes/{wish_id}/status")
async def wish_status(wish_id: str, req: Request, user: CurrentUser = User):
    p = parse(StatusBody, await read_json(req, 1024))
    if isinstance(p, JSONResponse):
        return p
    await service.set_wish_status(user.id, wish_id, p.status)
    return ok()


class ClassifyBody(BaseModel):
    wishText: str = Field(min_length=1, max_length=500)


@router.post("/classify")
async def classify(req: Request, user: CurrentUser = User):
    if rl := limited((rules.model_ip, client_ip(req)), (rules.model_user, user.id), (rules.model_all, "all")):
        return rl
    p = parse(ClassifyBody, await read_json(req, 4096))
    if isinstance(p, JSONResponse):
        return p
    return ok(**await service.classify(p.wishText))


class QuestionsBody(BaseModel):
    wishText: str = Field(min_length=1, max_length=500)
    type: str = Field(pattern=r"^(open_ended|fixed)$")
    focus: conlist(Focus, max_length=10)
    domains: conlist(Domain, max_length=10)
    why: str | None = Field(default=None, max_length=1000)
    prior: Prior = Field(default_factory=lambda: Prior(chips=[]))


@router.post("/questions")
async def questions(req: Request, user: CurrentUser = User):
    if rl := limited((rules.model_ip, client_ip(req)), (rules.model_user, user.id), (rules.model_all, "all")):
        return rl
    p = parse(QuestionsBody, await read_json(req, 8192))
    if isinstance(p, JSONResponse):
        return p
    return ok(**await service.questions(p.model_dump()))


class RejectReason(BaseModel):
    chip: str | None = Field(default=None, max_length=60)
    text: str | None = Field(default=None, max_length=500)


class OptionsBody(BaseModel):
    step: int = Field(ge=1, le=5)
    rerollIndex: int = Field(default=0, ge=0, le=50)
    rejectedMoveIds: conlist(str, max_length=10) = Field(default_factory=list)
    rejectReason: RejectReason | None = None


@router.post("/wishes/{wish_id}/options")
async def options(wish_id: str, req: Request, user: CurrentUser = User):
    if rl := limited((rules.model_ip, client_ip(req)), (rules.model_user, user.id), (rules.model_all, "all")):
        return rl
    p = parse(OptionsBody, await read_json(req, 8192))
    if isinstance(p, JSONResponse):
        return p
    try:
        r = await service.options(user.id, wish_id, p.step, p.rerollIndex, p.rejectedMoveIds,
                                  p.rejectReason.model_dump() if p.rejectReason else None)
    except service.WishError as e:
        return _e(e)
    except LlmUnavailable as e:
        return JSONResponse({"ok": False, "reason": e.reason, "error": "Couldn't load options."}, status_code=503)
    return ok(**r)


class SelectBody(BaseModel):
    moveId: str = Uuid
    msSinceShown: int | None = Field(default=None, ge=0)
    shownMoveIds: conlist(str, max_length=30) = Field(default_factory=list)
    rejectedBefore: conlist(dict, max_length=10) = Field(default_factory=list)
    tried: conlist(str, max_length=20) = Field(default_factory=list)


@router.post("/wishes/{wish_id}/select")
async def select(wish_id: str, req: Request, user: CurrentUser = User):
    p = parse(SelectBody, await read_json(req, 16_384))
    if isinstance(p, JSONResponse):
        return p
    try:
        sm = await service.select_move(user.id, wish_id, p.moveId, p.model_dump(exclude={"moveId"}))
    except service.WishError as e:
        return _e(e)
    return ok(selectedMove=sm.model_dump(mode="json"))


@router.get("/selected-moves")
async def selected(status: str | None = None, user: CurrentUser = User):
    return ok(selectedMoves=_j(await service.list_selected(user.id, status)))


@router.get("/selected-moves/{sm_id}")
async def get_selected(sm_id: str, user: CurrentUser = User):
    from ..social import api as social_api

    sm = await service.get_selected_move(sm_id)
    if not sm or (sm.userId != user.id and not await social_api.is_accepted_buddy(user.id, sm_id)):
        return err("not found", 404)
    return ok(selectedMove=sm.model_dump(mode="json"), role="owner" if sm.userId == user.id else "buddy")


@router.post("/selected-moves/{sm_id}/abandon")
async def abandon(sm_id: str, user: CurrentUser = User):
    try:
        await service.abandon(user.id, sm_id)
    except service.WishError as e:
        return _e(e)
    return ok()


@router.get("/integrations/selected-move/{sm_id}")
async def integration(sm_id: str, user: CurrentUser = User):
    sm = await service.get_selected_move(sm_id)
    if not sm or sm.userId != user.id:
        return err("not found", 404)
    return sm.model_dump(mode="json")


# ---- guided chat (D-57) -----------------------------------------------------------------------------------------
class OnScreen(BaseModel):
    """What the student sees but hasn't saved yet (the intake saves its answers at the end)."""
    why: str | None = Field(default=None, max_length=1000)
    question: str | None = Field(default=None, max_length=200)
    answers: conlist(Annotated[str, Field(max_length=60)], max_length=5) = Field(default_factory=list)
    followUps: conlist(FollowUp, max_length=5) = Field(default_factory=list)


class ChatBody(BaseModel):
    wishId: str | None = Field(default=None, pattern=UUID_RE)
    stage: str = Field(pattern=r"^(wish|why|questions|moves|evidence)$")
    message: str = Field(min_length=1, max_length=chat.MAX_MESSAGE)
    wishText: str | None = Field(default=None, max_length=500)
    onScreen: OnScreen | None = None


def _chat_limited(req: Request, user_id: str):
    """Per student: 6 a minute and 60 a day (questions and write-up checks together); then per address and overall."""
    return limited((rules.chat_user, user_id), (rules.chat_user_day, user_id), (rules.chat_ip, client_ip(req)),
                   (rules.chat_all, "all"), (rules.chat_all_day, "all"))


@router.get("/chat")
async def chat_history(wishId: str | None = None, user: CurrentUser = User):
    if wishId and not re.fullmatch(UUID_RE, wishId):
        return err("Malformed id.")
    return ok(messages=_j(await chat.history(user.id, wishId)))


@router.post("/chat")
async def chat_ask(req: Request, user: CurrentUser = User):
    if rl := _chat_limited(req, user.id):
        return rl
    p = parse(ChatBody, await read_json(req, 4096))
    if isinstance(p, JSONResponse):
        return p
    try:
        return ok(**_j(await chat.ask(user.id, p.wishId, p.stage, p.message, p.wishText,
                                          p.onScreen.model_dump() if p.onScreen else None)))
    except chat.ChatError as e:
        return _e(e)


class CoachBody(BaseModel):
    selectedMoveId: str | None = Field(default=None, pattern=UUID_RE)
    wishId: str | None = Field(default=None, pattern=UUID_RE)
    summary: str = Field(min_length=1, max_length=4000)
    files: int = Field(default=0, ge=0, le=10)
    links: int = Field(default=0, ge=0, le=10)


@router.post("/chat/evidence-check")
async def chat_coach(req: Request, user: CurrentUser = User):
    if rl := _chat_limited(req, user.id):
        return rl
    p = parse(CoachBody, await read_json(req, 16_384))
    if isinstance(p, JSONResponse):
        return p
    if bool(p.selectedMoveId) == bool(p.wishId):
        return err("Send selectedMoveId for a move, or wishId for past work.")
    try:
        return ok(check=await chat.coach(user.id, p.selectedMoveId, p.wishId, p.summary, p.files, p.links))
    except chat.ChatError as e:
        return _e(e)


def _j(x):
    from fastapi.encoders import jsonable_encoder

    return jsonable_encoder(x)
