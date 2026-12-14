"""Growth routes (docs/API.md, Module 3)."""
import re

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, conlist

from ...platform.auth import CurrentUser, User
from ...platform.http import UUID_RE, err, ok, parse, read_json
from ...platform.rate_limit import limited, rules
from ...platform.security import client_ip
from . import catalog, drafts, service

router = APIRouter(prefix="/api/v1")


@router.get("/catalog")
async def get_catalog():
    return ok(**catalog.public())


@router.get("/growth")
async def get_growth(user: CurrentUser = User):
    return ok(growth=(await service.growth_state(user.id)).model_dump(mode="json"))


@router.get("/integrations/growth-state")
async def integration(user: CurrentUser = User):
    return (await service.growth_state(user.id)).model_dump(mode="json")


@router.post("/evidence")
async def submit(req: Request, selectedMoveId: str | None = Form(None), wishId: str | None = Form(None),
                 summary: str = Form(...), links: list[str] = Form(default=[]), files: list[UploadFile] = File(default=[]),
                 fromDraft: bool = Form(False), keepItemIds: list[str] = Form(default=[]),
                 revisionOf: str | None = Form(None), skillId: str | None = Form(None),
                 activityType: str | None = Form(None), difficulty: str | None = Form(None),
                 artifactType: str | None = Form(None), url: str | None = Form(None), file: UploadFile | None = File(None),
                 user: CurrentUser = User):
    """D-56: a write-up plus files and links. `artifactType`, `url` and `file` are the older one-artifact form, still
    accepted (the artifact type is now worked out from what is attached)."""
    if rl := limited((rules.evidence_ip, client_ip(req)), (rules.evidence_user, user.id), (rules.evidence_all, "all")):
        return rl
    # Evidence is for one selected move, or (no move) past work toward one wish.
    if bool(selectedMoveId) == bool(wishId):
        return err("Send selectedMoveId for a move, or wishId for past work toward a wish.")
    if any(v and not re.fullmatch(UUID_RE, v) for v in (selectedMoveId, wishId, revisionOf, *keepItemIds)):
        return err("Malformed id.")
    uploads = [u for u in [*files, file] if u is not None and u.filename]
    if len(uploads) > 10:
        return err("Too many files.")
    got = [(u.filename, await u.read(drafts.MAX_FILE + 1)) for u in uploads]
    try:
        ev = await service.submit(user.id, selectedMoveId, summary, links=[*links, *([url] if url else [])], files=got,
                                  user_tags={"skillId": skillId, "activityType": activityType, "difficulty": difficulty},
                                  revision_of=revisionOf, wish_id=wishId, from_draft=fromDraft, keep_item_ids=keepItemIds)
    except service.GrowthError as e:
        return err(str(e), e.status)
    return JSONResponse(ok(evidence=_json(ev)), status_code=202)


@router.post("/evidence/{evidence_id}/withdraw")
async def withdraw(evidence_id: str, user: CurrentUser = User):
    if not re.fullmatch(UUID_RE, evidence_id):
        return err("Malformed id.")
    try:
        return ok(evidence=_json(await service.withdraw(user.id, evidence_id)))
    except service.GrowthError as e:
        return err(str(e), e.status)


# ---- drafts (D-56) ----------------------------------------------------------------------------------------------
def _target(selected_move_id: str | None, wish_id: str | None) -> JSONResponse | None:
    if any(v and not re.fullmatch(UUID_RE, v) for v in (selected_move_id, wish_id)):
        return err("Malformed id.")
    return None


@router.get("/evidence-drafts")
async def get_draft(selectedMoveId: str | None = None, wishId: str | None = None, user: CurrentUser = User):
    if bad := _target(selectedMoveId, wishId):
        return bad
    try:
        return ok(draft=_json(await drafts.get(user.id, selectedMoveId, wishId)))
    except drafts.DraftError as e:
        return err(str(e), e.status)


class DraftBody(BaseModel):
    selectedMoveId: str | None = Field(default=None, pattern=UUID_RE)
    wishId: str | None = Field(default=None, pattern=UUID_RE)
    summary: str = Field(default="", max_length=4000)
    links: conlist(str, max_length=10) = Field(default_factory=list)


@router.put("/evidence-drafts")
async def save_draft(req: Request, user: CurrentUser = User):
    if rl := limited((rules.draft_user, user.id), (rules.write_ip, client_ip(req))):
        return rl
    p = parse(DraftBody, await read_json(req, 32_768))
    if isinstance(p, JSONResponse):
        return p
    try:
        return ok(draft=_json(await drafts.save(user.id, p.selectedMoveId, p.wishId, p.summary, p.links)))
    except drafts.DraftError as e:
        return err(str(e), e.status)


@router.post("/evidence-drafts/files")
async def add_draft_file(req: Request, selectedMoveId: str | None = Form(None), wishId: str | None = Form(None),
                         file: UploadFile = File(...), user: CurrentUser = User):
    if rl := limited((rules.evidence_ip, client_ip(req)), (rules.evidence_user, user.id), (rules.evidence_all, "all")):
        return rl
    if bad := _target(selectedMoveId, wishId):
        return bad
    data = await file.read(drafts.MAX_FILE + 1)
    try:
        return ok(file=await drafts.add_file(user.id, selectedMoveId, wishId, file.filename or "file", data))
    except drafts.DraftError as e:
        return err(str(e), e.status)


@router.delete("/evidence-drafts/files/{file_id}")
async def remove_draft_file(file_id: str, selectedMoveId: str | None = None, wishId: str | None = None,
                            user: CurrentUser = User):
    if bad := _target(selectedMoveId, wishId) or _target(file_id, None):
        return bad
    try:
        await drafts.remove_file(user.id, selectedMoveId, wishId, file_id)
    except drafts.DraftError as e:
        return err(str(e), e.status)
    return ok()


@router.get("/evidence")
async def list_evidence(selectedMoveId: str | None = None, wishId: str | None = None, pastWork: bool = False,
                        user: CurrentUser = User):
    if any(v and not re.fullmatch(UUID_RE, v) for v in (selectedMoveId, wishId)):
        return err("Malformed id.")
    return ok(evidence=[_json(e) for e in await service.list_evidence(user.id, selectedMoveId, wishId, pastWork)])


@router.get("/evidence/{evidence_id}")
async def get_evidence(evidence_id: str, user: CurrentUser = User):
    from ..social import api as social_api

    own = await service.get_evidence(user.id, evidence_id)
    if own:
        return ok(evidence=_json(own), role="owner")
    owner = await service.owner_of(evidence_id)
    if owner and await social_api.can_view_evidence(user.id, evidence_id, owner[1]):
        return ok(evidence=_json(await service.get_evidence(user.id, evidence_id, viewer_is_buddy=True)), role="buddy")
    return err("not found", 404)


@router.post("/evidence/{evidence_id}/add-to-profile")
async def add_to_profile(evidence_id: str, user: CurrentUser = User):
    """D-45: feature validated evidence on the profile as a verified contribution."""
    try:
        await service.add_to_profile(user.id, evidence_id)
    except service.GrowthError as e:
        return err(str(e), e.status)
    return ok()


@router.post("/evidence/{evidence_id}/retry-scoring")
async def retry(evidence_id: str, user: CurrentUser = User):
    try:
        return ok(evidence=_json(await service.retry_scoring(user.id, evidence_id)))
    except service.GrowthError as e:
        return err(str(e), e.status)


@router.get("/evidence/{evidence_id}/file-url")
async def file_url(evidence_id: str, user: CurrentUser = User):
    from ..social import api as social_api

    owner = await service.owner_of(evidence_id)
    if not owner:
        return err("not found", 404)
    if owner[0] != user.id and not await social_api.can_view_evidence(user.id, evidence_id, owner[1]):
        return err("not found", 404)
    url = await service.file_url(evidence_id)
    return ok(url=url) if url else err("no file", 404)


@router.get("/evidence/{evidence_id}/items/{item_id}/file-url")
async def item_file_url(evidence_id: str, item_id: str, user: CurrentUser = User):
    from ..social import api as social_api

    if not (re.fullmatch(UUID_RE, evidence_id) and re.fullmatch(UUID_RE, item_id)):
        return err("Malformed id.")
    owner = await service.owner_of(evidence_id)
    if not owner:
        return err("not found", 404)
    if owner[0] != user.id and not await social_api.can_view_evidence(user.id, evidence_id, owner[1]):
        return err("not found", 404)
    url = await service.item_file_url(evidence_id, item_id)
    return ok(url=url) if url else err("no file", 404)


@router.get("/score-events")
async def score_events(user: CurrentUser = User):
    return ok(events=[_json(e) for e in await service.ledger(user.id)])


def _json(d: dict) -> dict:
    from fastapi.encoders import jsonable_encoder

    return jsonable_encoder(d)
