"""Evidence drafts (D-56): the evidence form autosaves to the server, so nothing is lost when a student leaves the page
(pilot feedback). One draft per selected move, or per wish for past work. Files are uploaded as soon as they are
chosen; their text is extracted then, and their storage path is kept when the evidence is submitted. Drafts left for
DRAFT_TTL_DAYS are deleted with their files."""
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, select, update
from sqlalchemy.dialects.postgresql import insert

from ... import db, policies
from ...platform import storage
from ...platform.textextract import extract_text, sniff
from .tables import evidence_drafts, evidence_items

log = logging.getLogger("impact.growth.drafts")
MAX_FILE = 10 * 1024 * 1024
MAX_TOTAL = 25 * 1024 * 1024
MAX_LINK = 2000
DRAFT_TTL_DAYS = 30


class DraftError(ValueError):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def _service():
    from . import service
    return service


async def _check_target(user_id: str, selected_move_id: str | None, wish_id: str | None) -> tuple[str | None, str | None]:
    """The draft's key: (selected move, None) for a move, (None, wish) for past work. Both must be the user's."""
    from ..wish import api as wish_api

    if bool(selected_move_id) == bool(wish_id):
        raise DraftError("Send selectedMoveId for a move, or wishId for past work.")
    if selected_move_id:
        sm = await wish_api.get_selected_move(selected_move_id)
        if not sm or sm.userId != user_id:
            raise DraftError("Move not found.", 404)
        return selected_move_id, None
    if not await wish_api.get_wish_summary(user_id, wish_id):
        raise DraftError("Wish not found.", 404)
    return None, wish_id


def _where(user_id: str, selected_move_id: str | None, wish_id: str | None):
    if selected_move_id:
        return and_(evidence_drafts.c.user_id == user_id, evidence_drafts.c.selected_move_id == selected_move_id)
    return and_(evidence_drafts.c.user_id == user_id, evidence_drafts.c.selected_move_id.is_(None),
                evidence_drafts.c.wish_id == wish_id)


def public_file(f: dict) -> dict:
    return {"id": f["id"], "name": f["name"], "size": f["size"], "mime": f["mime"]}


def _public(r) -> dict:
    return {"summary": r.summary, "links": list(r.links or []), "files": [public_file(f) for f in r.files or []],
            "updatedAt": r.updated_at}


EMPTY = {"summary": "", "links": [], "files": [], "updatedAt": None}


async def get(user_id: str, selected_move_id: str | None, wish_id: str | None) -> dict:
    sm, w = await _check_target(user_id, selected_move_id, wish_id)
    async with db.read() as c:
        r = (await c.execute(select(evidence_drafts).where(_where(user_id, sm, w)))).first()
    return _public(r) if r else dict(EMPTY)


async def raw(user_id: str, selected_move_id: str | None, wish_id: str | None):
    """The draft row (with file paths and extracted text) for submitting, or None."""
    async with db.read() as c:
        return (await c.execute(select(evidence_drafts).where(_where(user_id, selected_move_id, wish_id)))).first()


def clean_links(links: list[str]) -> list[str]:
    out = []
    for u in links:
        u = (u or "").strip()
        if not u:
            continue
        if not u.startswith(("https://", "http://")) or len(u) > MAX_LINK:
            raise DraftError("Each link must start with https:// (up to 2,000 characters).")
        if u not in out:
            out.append(u)
    if len(out) > policies.get("EVIDENCE_MAX_LINKS"):
        raise DraftError(f"Add at most {policies.get('EVIDENCE_MAX_LINKS')} links.")
    return out


async def save(user_id: str, selected_move_id: str | None, wish_id: str | None, summary: str, links: list[str]) -> dict:
    sm, w = await _check_target(user_id, selected_move_id, wish_id)
    if len(summary) > 4000:
        raise DraftError("Keep the write-up under 4,000 characters.")
    # A half-typed link is fine in a draft: keep what was typed, check it only on submit.
    links = [(u or "").strip()[:MAX_LINK] for u in links][:10]
    async with db.tx() as c:
        r = (await c.execute(select(evidence_drafts.c.id).where(_where(user_id, sm, w)))).first()
        if r:
            await c.execute(update(evidence_drafts).where(evidence_drafts.c.id == r.id).values(
                summary=summary, links=links, updated_at=datetime.now(timezone.utc)))
        else:
            await c.execute(insert(evidence_drafts).values(user_id=user_id, selected_move_id=sm, wish_id=w,
                                                           summary=summary, links=links))
    return await get(user_id, sm, w)


def check_file(name: str, data: bytes) -> tuple[str, str]:
    """(mime, extension) or DraftError. The same checks as a submitted file."""
    allowed = _service().ALLOWED_FILES
    if len(data) > MAX_FILE:
        raise DraftError(f"{name} is larger than 10 MB.", 413)
    mime = sniff(data)
    if mime not in allowed:
        raise DraftError(f"{name}: upload a PDF, Word, PowerPoint, Excel, text, PNG or JPEG file.")
    return mime, allowed[mime]


async def store_file(user_id: str, name: str, data: bytes) -> dict:
    """Check, read and upload one file. Returns {id, name, mime, size, path, text}."""
    mime, ext = check_file(name, data)
    fid = str(uuid.uuid4())
    path = f"{user_id}/files/{fid}.{ext}"
    try:
        await storage.upload("evidence", path, data, mime)
    except storage.StorageError:
        log.exception("evidence file upload failed")
        raise DraftError("Couldn't upload that file. Try again.", 502) from None
    return {"id": fid, "name": (name or "file")[:200], "mime": mime, "size": len(data), "path": path,
            "text": extract_text(data, mime)}


async def add_file(user_id: str, selected_move_id: str | None, wish_id: str | None, name: str, data: bytes) -> dict:
    sm, w = await _check_target(user_id, selected_move_id, wish_id)
    r = await raw(user_id, sm, w)
    files = list(r.files or []) if r else []
    if len(files) >= policies.get("EVIDENCE_MAX_FILES"):
        raise DraftError(f"Add at most {policies.get('EVIDENCE_MAX_FILES')} files.")
    if sum(f["size"] for f in files) + len(data) > MAX_TOTAL:
        raise DraftError("Files can add up to 25 MB in all.", 413)
    f = await store_file(user_id, name, data)
    async with db.tx() as c:
        if r:
            await c.execute(update(evidence_drafts).where(evidence_drafts.c.id == r.id).values(
                files=[*files, f], updated_at=datetime.now(timezone.utc)))
        else:
            await c.execute(insert(evidence_drafts).values(user_id=user_id, selected_move_id=sm, wish_id=w, files=[f]))
    return public_file(f)


async def _referenced(paths: list[str]) -> set[str]:
    if not paths:
        return set()
    async with db.read() as c:
        return set((await c.execute(select(evidence_items.c.storage_path)
                                    .where(evidence_items.c.storage_path.in_(paths)))).scalars())


async def _delete_unreferenced(paths: list[str]) -> None:
    keep = await _referenced(paths)
    for p in paths:
        if p not in keep:
            try:
                await storage.delete("evidence", p)
            except storage.StorageError:
                log.warning("couldn't delete draft file %s", p)


async def remove_file(user_id: str, selected_move_id: str | None, wish_id: str | None, file_id: str) -> None:
    sm, w = await _check_target(user_id, selected_move_id, wish_id)
    r = await raw(user_id, sm, w)
    files = list(r.files or []) if r else []
    gone = [f for f in files if f["id"] == file_id]
    if not gone:
        raise DraftError("File not found.", 404)
    async with db.tx() as c:
        await c.execute(update(evidence_drafts).where(evidence_drafts.c.id == r.id).values(
            files=[f for f in files if f["id"] != file_id], updated_at=datetime.now(timezone.utc)))
    await _delete_unreferenced([f["path"] for f in gone])


async def discard(c, user_id: str, selected_move_id: str | None, wish_id: str | None) -> None:
    """Inside the submitting transaction: the draft is done (its files now belong to the evidence)."""
    await c.execute(evidence_drafts.delete().where(_where(user_id, selected_move_id, wish_id)))


async def cleanup() -> None:
    """Periodic: drafts untouched for DRAFT_TTL_DAYS go, with any of their files no evidence uses."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=DRAFT_TTL_DAYS)
    async with db.read() as c:
        rows = (await c.execute(select(evidence_drafts.c.id, evidence_drafts.c.files)
                                .where(evidence_drafts.c.updated_at < cutoff))).all()
    for r in rows:
        async with db.tx() as c:
            await c.execute(evidence_drafts.delete().where(evidence_drafts.c.id == r.id))
        await _delete_unreferenced([f["path"] for f in r.files or []])
