"""Module 3: Activity, Evidence & Growth (owner Christina Phan). docs/modules/growth.md, docs/SCORING.md.
Evidence belongs to a SelectedMove from Module 2, whose skill, activity type and difficulty it takes (D-11), or is
past work logged against a wish: the user picks its skill and tags, and it never moves a move's status, so it can't
open the wish's next step. The rubric scores first; ValidationStrategy (D-13) decides whether that is pending, final, or nothing until a
buddy reviews. Points are an append-only ledger with the rules version and policy snapshot on every row."""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert

from ... import db, policies
from ...contracts import DomainEvent, GrowthState, Outcome, SocialEvidence
from ...llm.errors import LlmUnavailable
from ...platform import bus, jobs, storage
from ...platform.textextract import DOCX, MAX_TEXT, PDF, PPTX, TXT, XLSX
from . import catalog, drafts, rubric, scoring
from .tables import endorsements, evidence, evidence_items, score_events, unlocks

log = logging.getLogger("impact.growth")
MAX_FILE = 10 * 1024 * 1024
ALLOWED_FILES = {PDF: "pdf", DOCX: "docx", PPTX: "pptx", XLSX: "xlsx", TXT: "txt", "image/png": "png", "image/jpeg": "jpg"}


class GrowthError(ValueError):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def _wish():
    from ..wish import api
    return api


def _social():
    from ..social import api
    return api


def _profile():
    from ..profile import api
    return api


def _ev_dict(r) -> dict:
    return {k: (float(v) if k in ("ai_score", "ai_confidence", "final_quality") and v is not None else v)
            for k, v in r._mapping.items()} | {"id": str(r.id), "selected_move_id": _sid(r.selected_move_id),
                                               "wish_id": _sid(r.wish_id)}


def _sid(v) -> str | None:
    return str(v) if v else None


async def _context(e: dict):
    """(selected move or None, title the rubric and contributions use, career id, wish id) for one evidence row."""
    if e["selected_move_id"]:
        sm = await _wish().get_selected_move(e["selected_move_id"])
        if sm:
            return sm, sm.move.title, sm.move.careerId, sm.wishId
    user_id = str(e["user_id"])
    w = await _wish().get_wish_summary(user_id, e.get("wish_id"))
    career = (await _profile().get_professional_state(user_id)).targetCareerId
    return None, f"Past work toward: {w['text']}" if w else "Past work", career, e.get("wish_id")


# ---- reading ----------------------------------------------------------------------------------------------------
async def _load(user_id: str):
    async with db.read() as c:
        ledger = [dict(r._mapping) | {"evidence_id": str(r.evidence_id) if r.evidence_id else None}
                  for r in (await c.execute(select(score_events).where(score_events.c.user_id == user_id))).all()]
        evs = [_ev_dict(r) for r in (await c.execute(select(evidence).where(evidence.c.user_id == user_id)
                                                      .order_by(evidence.c.created_at.desc()))).all()]
        ends = (await c.execute(select(endorsements.c.skill_id, endorsements.c.tier).where(endorsements.c.user_id == user_id))).all()
        unl = {r.opportunity_id: r.unlocked_at for r in (await c.execute(select(unlocks).where(unlocks.c.user_id == user_id))).all()}
    return ledger, evs, ends, unl


async def _inputs(user_id: str) -> scoring.GrowthInputs:
    state = await _profile().get_professional_state(user_id)
    ledger, evs, ends, unl = await _load(user_id)
    reviews = await _social().counting_reviews([e["id"] for e in evs])
    senior = {eid: any(t in policies.scoring_rules().senior_reviewer_tiers for t, _, _, _ in rs) for eid, rs in reviews.items()}
    taxonomy = policies.get("SKILL_MODEL") == "taxonomy"
    career = catalog.career(state.targetCareerId) if taxonomy else None
    # Profile skills are tracked when freeform, or when the career isn't listed (D-55).
    from .api import own_skills
    use_own = not taxonomy or (career is None and policies.get("CAREER_OTHER"))
    outcomes = []
    for e in [e for e in evs if e["status"] in ("validated", "needs_work", "awaiting_review")][:5]:
        pts = sum(float(r["points"]) for r in ledger if r["evidence_id"] == e["id"] and r["kind"] == "validated")
        rv = reviews.get(e["id"]) or []
        outcomes.append(Outcome(evidenceId=e["id"], selectedMoveId=e["selected_move_id"], skillId=e["skill_id"],
                                status=e["status"], aiScore=e["ai_score"], finalQuality=e["final_quality"],
                                points=pts if e["status"] == "validated" else None,
                                feedbackSummary=(e["ai_feedback"] or "")[:240] or None,
                                buddyComment=(rv[0][3] or None) if rv else None, peerConfirmed=e["peer_confirmed"]).model_dump())
    return scoring.GrowthInputs(
        user_id=user_id, career=career,
        freeform_skills=own_skills(state.skills) if use_own else [], ledger=ledger, evidence=evs, senior_by_evidence=senior,
        endorsed_skills={s for s, t in ends if t == "Verified"}, unlocked=unl, opportunities=catalog.opportunities(),
        outcomes=outcomes,
    )


async def growth_state(user_id: str) -> GrowthState:
    inp = await _inputs(user_id)
    body = scoring.compute(inp, policies.scoring_rules(), provisional_counts=policies.get("PROVISIONAL_COUNTS"),
                           verified_requires=policies.get("VERIFIED_REQUIRES"), unlock_match=policies.unlock_match())
    return GrowthState(userId=user_id, catalogVersion=catalog.version(), **body)


async def list_evidence(user_id: str, selected_move_id: str | None = None, wish_id: str | None = None,
                        past_work_only: bool = False) -> list[dict]:
    q = select(evidence).where(evidence.c.user_id == user_id)
    if selected_move_id:
        q = q.where(evidence.c.selected_move_id == selected_move_id)
    if wish_id:
        q = q.where(evidence.c.wish_id == wish_id)
    if past_work_only:
        q = q.where(evidence.c.selected_move_id.is_(None))
    async with db.read() as c:
        rows = (await c.execute(q.order_by(evidence.c.created_at.desc()))).all()
        ids = [r.id for r in rows]
        pts = {}
        if ids:
            for eid, kind, total in (await c.execute(select(score_events.c.evidence_id, score_events.c.kind, func.sum(score_events.c.points))
                                                     .where(score_events.c.evidence_id.in_(ids), score_events.c.kind.in_(("provisional", "validated")))
                                                     .group_by(score_events.c.evidence_id, score_events.c.kind))).all():
                pts[(str(eid), kind)] = float(total)
    items = await _items([str(r.id) for r in rows])
    newer = await _replaced_by([str(r.id) for r in rows])
    out = []
    for r in rows:
        e = _ev_dict(r)
        pe = public_evidence(e, pts.get((e["id"], "validated")) if e["status"] == "validated" else None)
        pe["pendingPoints"] = pts.get((e["id"], "provisional")) if e["status"] == "awaiting_review" else None
        pe["items"] = items.get(e["id"], [])
        pe["replacedBy"] = newer.get(e["id"])
        out.append(pe)
    validated = [e["id"] for e in out if e["status"] == "validated"]
    on = await _profile().evidence_on_profile(user_id, validated) if validated else set()
    for e in out:
        e["onProfile"] = e["id"] in on
    return out


async def add_to_profile(user_id: str, evidence_id: str) -> None:
    """D-45 suggest: the owner accepts the offer to feature validated evidence as a verified contribution."""
    if policies.get("CONTRIBUTION_FROM_EVIDENCE") == "off":
        raise GrowthError("Adding evidence to your profile is switched off.", 409)
    async with db.read() as c:
        r = (await c.execute(select(evidence.c.user_id, evidence.c.status, evidence.c.summary, evidence.c.selected_move_id)
                             .where(evidence.c.id == evidence_id))).first()
    if not r or str(r.user_id) != user_id:
        raise GrowthError("not found", 404)
    if r.status != "validated":
        raise GrowthError("Only validated evidence can be added to your profile.", 409)
    sm = await _wish().get_selected_move(str(r.selected_move_id)) if r.selected_move_id else None
    await _profile().add_verified_contribution(user_id, evidence_id, sm.move.title if sm else "Validated work", r.summary[:1000])


def public_evidence(e: dict, points: float | None = None) -> dict:
    return {
        "id": e["id"], "selectedMoveId": e["selected_move_id"], "wishId": e.get("wish_id"), "revisionOf": str(e["revision_of"]) if e.get("revision_of") else None,
        "skillId": e["skill_id"], "activityType": e["activity_type"], "difficulty": e["difficulty"],
        "difficultyFinal": e["difficulty_final"], "artifactType": e["artifact_type"], "artifactUrl": e["artifact_url"],
        "fileName": e["file_name"], "hasFile": bool(e["storage_path"]), "summary": e["summary"], "status": e["status"],
        "aiScore": e["ai_score"], "aiConfidence": e["ai_confidence"], "aiFeedback": e["ai_feedback"],
        "aiCriteria": {k: v for k, v in (e["ai_criteria"] or {}).items() if k in rubric.CRITERIA},
        "finalQuality": e["final_quality"], "peerConfirmed": e["peer_confirmed"], "rulesVersion": e["rules_version"],
        "createdAt": e["created_at"], "finalizedAt": e["finalized_at"], "points": points,
    }


async def get_evidence(user_id: str, evidence_id: str, viewer_is_buddy: bool = False) -> dict | None:
    async with db.read() as c:
        r = (await c.execute(select(evidence).where(evidence.c.id == evidence_id))).first()
        if not r:
            return None
        pts = (await c.execute(select(func.coalesce(func.sum(score_events.c.points), 0)).where(
            score_events.c.evidence_id == evidence_id, score_events.c.kind == "validated"))).scalar()
        pend = (await c.execute(select(func.coalesce(func.sum(score_events.c.points), 0)).where(
            score_events.c.evidence_id == evidence_id, score_events.c.kind == "provisional"))).scalar()
    e = _ev_dict(r)
    if str(r.user_id) != user_id and not viewer_is_buddy:
        return None
    out = public_evidence(e, float(pts) if e["status"] == "validated" else None)
    out["pendingPoints"] = float(pend) if e["status"] == "awaiting_review" else None
    out["ownerId"] = str(r.user_id)
    out["items"] = (await _items([evidence_id])).get(evidence_id, [])
    out["replacedBy"] = (await _replaced_by([evidence_id])).get(evidence_id)
    return out


async def _items(evidence_ids: list[str]) -> dict[str, list[dict]]:
    """D-56: each evidence's files and links, in order (no storage paths or extracted text)."""
    if not evidence_ids:
        return {}
    async with db.read() as c:
        rows = (await c.execute(select(evidence_items).where(evidence_items.c.evidence_id.in_(evidence_ids))
                                .order_by(evidence_items.c.position))).all()
    out: dict[str, list[dict]] = {}
    for i in rows:
        out.setdefault(str(i.evidence_id), []).append(
            {"id": str(i.id), "kind": i.kind, "url": i.url, "fileName": i.file_name, "size": i.file_size})
    return out


async def _replaced_by(evidence_ids: list[str]) -> dict[str, str]:
    """D-56: the newer version that replaced each evidence, if any."""
    if not evidence_ids:
        return {}
    async with db.read() as c:
        rows = (await c.execute(select(evidence.c.id, evidence.c.revision_of).where(
            evidence.c.revision_of.in_(evidence_ids)))).all()
    return {str(r.revision_of): str(r.id) for r in rows}


async def owner_of(evidence_id: str) -> tuple[str, str | None] | None:
    """(owner user id, selected move id or None for past-work evidence)."""
    async with db.read() as c:
        r = (await c.execute(select(evidence.c.user_id, evidence.c.selected_move_id).where(evidence.c.id == evidence_id))).first()
    return (str(r.user_id), _sid(r.selected_move_id)) if r else None


async def item_file_url(evidence_id: str, item_id: str) -> str | None:
    """A short signed URL for one file of an evidence submission (the caller checks access to the evidence)."""
    async with db.read() as c:
        path = (await c.execute(select(evidence_items.c.storage_path).where(
            evidence_items.c.id == item_id, evidence_items.c.evidence_id == evidence_id))).scalar()
    return await storage.signed_url("evidence", path) if path else None


async def file_url(evidence_id: str) -> str | None:
    async with db.read() as c:
        path = (await c.execute(select(evidence.c.storage_path).where(evidence.c.id == evidence_id))).scalar()
    return await storage.signed_url("evidence", path) if path else None


async def ledger(user_id: str) -> list[dict]:
    async with db.read() as c:
        rows = (await c.execute(select(score_events).where(score_events.c.user_id == user_id)
                                .order_by(score_events.c.created_at.desc()).limit(200))).all()
    return [{"id": str(r.id), "kind": r.kind, "points": float(r.points), "skillId": r.skill_id, "reason": r.reason_code,
             "evidenceId": str(r.evidence_id) if r.evidence_id else None, "rulesVersion": r.rules_version,
             "createdAt": r.created_at} for r in rows]


# ---- submitting -------------------------------------------------------------------------------------------------
async def submit(user_id: str, selected_move_id: str | None, summary: str, *, links: list[str] | None = None,
                 files: list[tuple[str, bytes]] | None = None, user_tags: dict | None = None, revision_of: str | None = None,
                 wish_id: str | None = None, from_draft: bool = False, keep_item_ids: list[str] | None = None) -> dict:
    """Evidence for a selected move, or (no move, a wish id) past work toward that wish. D-56: a write-up plus up to
    EVIDENCE_MAX_FILES files and EVIDENCE_MAX_LINKS links: new uploads, the files already in the draft (from_draft),
    and, for a new version (revision_of), the earlier version's items it keeps (keep_item_ids)."""
    sm = None
    if selected_move_id:
        sm = await _wish().get_selected_move(selected_move_id)
        if not sm or sm.userId != user_id:
            raise GrowthError("Move not found.", 404)
        open_statuses = ("active", "needs_work", "evidence_submitted", "awaiting_review") if revision_of \
            else ("active", "needs_work", "evidence_submitted")
        if sm.status not in open_statuses:
            raise GrowthError("This move already has evidence under review or validated.", 409)
        wish_id = sm.wishId
    elif not wish_id:
        raise GrowthError("Choose the move or the wish this evidence is for.")
    elif not await _wish().get_wish_summary(user_id, wish_id):
        raise GrowthError("Wish not found.", 404)
    prev = None
    if revision_of:
        async with db.read() as c:
            prev = (await c.execute(select(evidence).where(evidence.c.id == revision_of))).first()
            newer = (await c.execute(select(evidence.c.id).where(evidence.c.revision_of == revision_of))).first()
        if not prev or str(prev.user_id) != user_id or _sid(prev.selected_move_id) != selected_move_id \
                or (not selected_move_id and _sid(prev.wish_id) != wish_id):
            raise GrowthError("The evidence you're revising wasn't found.", 404)
        if newer:
            raise GrowthError("This evidence already has a newer version.", 409)
        if not policies.resubmit_rule().can_replace(prev.status):
            raise GrowthError("This evidence can't be replaced right now." if prev.status != "validated"
                              else "Validated evidence can't be replaced.", 409)
    if not summary.strip() or len(summary) > 4000:
        raise GrowthError("Add a write-up (up to 4,000 characters).")
    try:
        links = drafts.clean_links(links or [])
    except drafts.DraftError as e:
        raise GrowthError(str(e), e.status) from None

    if sm:
        skill_id, activity, difficulty = sm.move.skillId, sm.move.activityType, sm.move.difficulty
        if policies.get("MOVE_TAGS_SOURCE") == "user" and user_tags:
            skill_id = user_tags.get("skillId") or skill_id
            activity = user_tags.get("activityType") if user_tags.get("activityType") in rubric_types() else activity
            difficulty = user_tags.get("difficulty") if user_tags.get("difficulty") in ("easy", "moderate", "hard") else difficulty
    else:
        # Past work has no move to take tags from, so the user always sets them; the skill must be one they track.
        tags = user_tags or {}
        skill_id = (tags.get("skillId") or "").strip()
        state = await _profile().get_professional_state(user_id)
        from .api import allowed_skills
        allowed = {s["id"] for s in await allowed_skills(user_id, state.targetCareerId, state.skills)}
        if not skill_id or (allowed and skill_id not in allowed):
            raise GrowthError("Choose the skill this work shows.")
        activity = tags.get("activityType") if tags.get("activityType") in rubric_types() else "create"
        difficulty = tags.get("difficulty") if tags.get("difficulty") in ("easy", "moderate", "hard") else "moderate"

    # Files: kept from the earlier version, then the draft's, then new uploads (checked before anything is stored).
    kept = []
    if keep_item_ids:
        if not prev:
            raise GrowthError("Only a new version can keep files from the earlier one.")
        async with db.read() as c:
            kept = [dict(i._mapping) for i in (await c.execute(select(evidence_items).where(
                evidence_items.c.evidence_id == revision_of, evidence_items.c.id.in_(keep_item_ids),
                evidence_items.c.kind == "file"))).all()]
        kept = [{"name": i["file_name"] or "file", "mime": i["file_mime"], "size": i["file_size"] or 0,
                 "path": i["storage_path"], "text": i["extracted_text"] or ""} for i in kept]
    draft = await drafts.raw(user_id, selected_move_id, None if selected_move_id else wish_id) if from_draft else None
    from_draft_files = list(draft.files or []) if draft else []
    files = files or []
    count = len(kept) + len(from_draft_files) + len(files)
    if count > policies.get("EVIDENCE_MAX_FILES"):
        raise GrowthError(f"Add at most {policies.get('EVIDENCE_MAX_FILES')} files.")
    if sum(f["size"] for f in kept + from_draft_files) + sum(len(d) for _, d in files) > drafts.MAX_TOTAL:
        raise GrowthError("Files can add up to 25 MB in all.", 413)
    try:
        for name, data in files:
            drafts.check_file(name, data)
        uploaded = [await drafts.store_file(user_id, name, data) for name, data in files]
    except drafts.DraftError as e:
        raise GrowthError(str(e), e.status) from None
    all_files = kept + from_draft_files + uploaded
    artifact_type = "file" if all_files else "link" if links else "text"
    first = all_files[0] if all_files else None

    if sm:
        await _wish().set_selected_move_status(selected_move_id, "evidence_submitted")
    async with db.tx() as c:
        ev_id = (await c.execute(evidence.insert().values(
            user_id=user_id, selected_move_id=selected_move_id, wish_id=wish_id, revision_of=revision_of, skill_id=skill_id,
            activity_type=activity, difficulty=difficulty, artifact_type=artifact_type,
            artifact_url=links[0] if links else None, storage_path=first["path"] if first else None,
            file_name=first["name"] if first else None, file_mime=first["mime"] if first else None,
            summary=summary.strip(), status="scoring", rules_version=policies.scoring_rules().version,
        ).returning(evidence.c.id))).scalar_one()
        ev_id = str(ev_id)
        rows = [{"evidence_id": ev_id, "kind": "file", "position": n, "storage_path": f["path"], "file_name": f["name"],
                 "file_mime": f["mime"], "file_size": f["size"], "extracted_text": f.get("text") or None}
                for n, f in enumerate(all_files)]
        rows += [{"evidence_id": ev_id, "kind": "link", "position": len(all_files) + n, "url": u, "storage_path": None,
                  "file_name": None, "file_mime": None, "file_size": None, "extracted_text": None} for n, u in enumerate(links)]
        for row in rows:
            row.setdefault("url", None)
        if rows:
            await c.execute(evidence_items.insert(), rows)
        if prev:
            # The earlier version is withdrawn: its pending points stop counting (scoring treats it as closed).
            await c.execute(update(evidence).where(evidence.c.id == revision_of).values(status="withdrawn"))
        await drafts.discard(c, user_id, selected_move_id, None if selected_move_id else wish_id)
        bus.publish(DomainEvent(name="EvidenceSubmitted", userId=user_id,
                                refs={"evidenceId": ev_id, "selectedMoveId": selected_move_id, "wishId": wish_id,
                                      "pastWork": sm is None, "revisionOf": revision_of}))
    jobs.enqueue(f"rubric:{ev_id}", lambda: run_scoring(ev_id))
    return (await get_evidence(user_id, ev_id)) or {"id": ev_id}


async def rubric_text(evidence_id: str) -> str:
    """What the rubric reads: the write-up, the links, then each file's text, within MAX_TEXT in all."""
    async with db.read() as c:
        summary = (await c.execute(select(evidence.c.summary).where(evidence.c.id == evidence_id))).scalar() or ""
        items = (await c.execute(select(evidence_items).where(evidence_items.c.evidence_id == evidence_id)
                                 .order_by(evidence_items.c.position))).all()
    parts = [summary.strip()]
    urls = [i.url for i in items if i.kind == "link"]
    if urls:
        parts.append("Links (not opened): " + ", ".join(urls))
    budget = MAX_TEXT
    for i in items:
        if i.kind == "file" and i.extracted_text and budget > 0:
            chunk = i.extracted_text[:budget]
            budget -= len(chunk)
            parts.append(f"Extracted text of {i.file_name or 'a file'}:\n{chunk}")
        elif i.kind == "file":
            parts.append(f"Attached file {i.file_name or ''} ({i.file_mime or 'unknown type'}): no readable text.")
    return "\n\n".join(parts)


async def withdraw(user_id: str, evidence_id: str) -> dict:
    """D-56: the owner takes evidence back before it is validated. Its pending points stop counting, and a move's
    evidence reopens the move ("In progress") so new evidence can be submitted."""
    async with db.read() as c:
        r = (await c.execute(select(evidence).where(evidence.c.id == evidence_id, evidence.c.user_id == user_id))).first()
        newer = (await c.execute(select(evidence.c.id).where(evidence.c.revision_of == evidence_id))).first()
    if not r:
        raise GrowthError("Not found.", 404)
    if r.status == "validated":
        raise GrowthError("Validated evidence can't be withdrawn.", 409)
    if r.status in ("scoring", "withdrawn") or newer:
        raise GrowthError("This evidence can't be withdrawn right now." if r.status == "scoring" else "Already withdrawn.", 409)
    sm_id = _sid(r.selected_move_id)
    if sm_id:
        if not await _wish().is_latest_step(sm_id):
            raise GrowthError("You've already picked a later move for this wish, so this evidence stays.", 409)
        await _wish().set_selected_move_status(sm_id, "active")
    async with db.tx() as c:
        await c.execute(update(evidence).where(evidence.c.id == evidence_id).values(status="withdrawn"))
    return await get_evidence(user_id, evidence_id)


def rubric_types() -> tuple:
    return ("explore", "create", "test", "share", "connect", "enable")


async def retry_scoring(user_id: str, evidence_id: str) -> dict:
    async with db.tx() as c:
        r = (await c.execute(select(evidence).where(evidence.c.id == evidence_id, evidence.c.user_id == user_id))).first()
        if not r:
            raise GrowthError("Not found.", 404)
        if r.status != "ai_error":
            raise GrowthError("Only evidence whose scoring failed can be retried.", 409)
        await c.execute(update(evidence).where(evidence.c.id == evidence_id).values(status="scoring"))
    jobs.enqueue(f"rubric:{evidence_id}", lambda: run_scoring(evidence_id))
    return await get_evidence(user_id, evidence_id)


# ---- scoring and finalising -------------------------------------------------------------------------------------
async def run_scoring(evidence_id: str, text: str | None = None) -> None:
    async with db.read() as c:
        r = (await c.execute(select(evidence).where(evidence.c.id == evidence_id))).first()
    if not r or r.status != "scoring":
        return
    if text is None:
        text = await rubric_text(evidence_id)
    e = _ev_dict(r)
    sm, title, career_id, wish_id = await _context(e)
    skill_name = _skill_name(career_id, e["skill_id"])
    try:
        res = await rubric.score(skill_name, title, e["artifact_type"], e["artifact_url"], text)
    except (LlmUnavailable, Exception) as ex:
        log.warning("rubric failed for %s: %s", evidence_id, ex)
        async with db.tx() as c:
            await c.execute(update(evidence).where(evidence.c.id == evidence_id).values(status="ai_error"))
        return
    out = res.value
    rules = policies.scoring_rules()
    diff_final = scoring.adjust_difficulty(e["difficulty"], out["suggested_difficulty"], policies.get("AI_DIFFICULTY_ADJUST") == "one_level")
    strategy = policies.validation()
    snapshot = policies.snapshot()
    action = strategy.after_rubric()
    if action in ("provisional", "wait") and sm:
        await _wish().set_selected_move_status(e["selected_move_id"], "awaiting_review")
    async with db.tx() as c:
        await c.execute(update(evidence).where(evidence.c.id == evidence_id).values(
            ai_score=out["score"], ai_confidence=out["confidence"], ai_feedback=out["feedback"], ai_criteria=out["criteria"],
            ai_provider=res.backend.provider, ai_model=res.backend.model, rubric_version=rubric.RUBRIC_VERSION,
            difficulty_final=diff_final, status="ai_scored"))
        if sm or not e["revision_of"]:
            # Past work earns effort per submission (still under the weekly cap); a revision of it doesn't earn again.
            await _award_effort(c, e["user_id"], e["selected_move_id"], evidence_id, e["skill_id"], rules, snapshot,
                                reason="move_done" if sm else "past_work")
        provisional = None
        if action == "provisional":
            all_ev = (await _load(str(e["user_id"])))[1]
            n = scoring.recent_count(all_ev, e["skill_id"], e["activity_type"], evidence_id, rules)
            provisional = scoring.points(e["activity_type"], diff_final, out["score"], n, rules, policies.get("DECAY_ENABLED")) \
                if out["score"] >= rules.pass_bar else 0.0
            await c.execute(insert(score_events).values(
                user_id=e["user_id"], kind="provisional", points=provisional, evidence_id=evidence_id,
                selected_move_id=e["selected_move_id"], skill_id=e["skill_id"], reason_code="rubric_pending",
                rules_version=rules.version, policy_snapshot=snapshot).on_conflict_do_nothing())
        if action in ("provisional", "wait"):
            await c.execute(update(evidence).where(evidence.c.id == evidence_id).values(status="awaiting_review"))
        bus.publish(DomainEvent(name="EvidenceScored", userId=str(e["user_id"]), refs={
            "evidenceId": evidence_id, "selectedMoveId": e["selected_move_id"], "aiScore": out["score"],
            "provisional": action == "provisional", "points": provisional, "skillId": e["skill_id"], "skillName": skill_name,
            "wishId": wish_id, "pastWork": sm is None}))
    if action == "final":
        await finalize(evidence_id, reviewer=None, peer_confirmed=None)


async def _award_effort(c, user_id, selected_move_id, evidence_id, skill_id, rules, snapshot, reason="move_done") -> None:
    """Effort points: once per selected move (D-21) or per submission, capped at 20 per ISO week (D-20)."""
    once = policies.effort_rule().once_per_move()
    now = datetime.now(timezone.utc)
    week_start = (now - timedelta(days=now.isoweekday() - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    used = (await c.execute(select(func.coalesce(func.sum(score_events.c.points), 0)).where(
        score_events.c.user_id == user_id, score_events.c.kind == "effort", score_events.c.created_at >= week_start))).scalar()
    allowed = scoring.effort_allowed(rules.effort_points, float(used), rules)
    if not allowed:
        return
    await c.execute(insert(score_events).values(
        user_id=user_id, kind="effort", points=allowed, evidence_id=evidence_id,
        selected_move_id=selected_move_id if once and selected_move_id else None, skill_id=skill_id,
        reason_code=reason, rules_version=rules.version, policy_snapshot=snapshot).on_conflict_do_nothing())


async def finalize(evidence_id: str, reviewer: tuple[str, int] | None, peer_confirmed: bool | None,
                   force_needs_work: bool = False) -> None:
    """Final quality -> validated points or needs work; then tiers, unlocks and events."""
    async with db.read() as c:
        r = (await c.execute(select(evidence).where(evidence.c.id == evidence_id))).first()
    if not r or r.status in ("validated", "needs_work", "withdrawn"):
        return
    e = _ev_dict(r)
    user_id = str(r.user_id)
    rules = policies.scoring_rules()
    before = await growth_state(user_id)
    ai = e["ai_score"] or 0.0
    r_score = scoring.reviewer_score([reviewer], rules) if reviewer else None
    q = scoring.quality(ai, e["ai_confidence"] or 0.0, r_score, rules)
    passed = q >= rules.pass_bar and not force_needs_work
    snapshot = policies.snapshot()
    sm, title, career_id, wish_id = await _context(e)
    skill_name = _skill_name(career_id, e["skill_id"])
    pts = None
    if sm:
        await _wish().set_selected_move_status(e["selected_move_id"], "validated" if passed else "needs_work")
    async with db.tx() as c:
        if passed:
            all_ev = (await _load(user_id))[1]
            n = scoring.recent_count(all_ev, e["skill_id"], e["activity_type"], evidence_id, rules)
            pts = scoring.points(e["activity_type"], e["difficulty_final"] or e["difficulty"], q, n, rules, policies.get("DECAY_ENABLED"))
            await c.execute(insert(score_events).values(
                user_id=user_id, kind="validated", points=pts, evidence_id=evidence_id, selected_move_id=e["selected_move_id"],
                skill_id=e["skill_id"], reason_code="evidence_validated", rules_version=rules.version,
                policy_snapshot=snapshot).on_conflict_do_nothing())
        await c.execute(update(evidence).where(evidence.c.id == evidence_id).values(
            status="validated" if passed else "needs_work", final_quality=round(q, 4), peer_confirmed=peer_confirmed,
            finalized_at=func.now(), rules_version=rules.version))
        refs = {"evidenceId": evidence_id, "selectedMoveId": e["selected_move_id"], "skillId": e["skill_id"],
                "skillName": skill_name, "points": pts, "peerConfirmed": bool(peer_confirmed), "wishId": wish_id,
                "pastWork": sm is None}
        bus.publish(DomainEvent(name="EvidenceValidated" if passed else "EvidenceNeedsWork", userId=user_id, refs=refs))
    if passed:
        await _after_validation(user_id, evidence_id, before, title, e)


async def _after_validation(user_id: str, evidence_id: str, before: GrowthState, title: str, e: dict) -> None:
    after = await growth_state(user_id)
    old = {s.skillId: s.tier for s in before.skills}
    async with db.tx() as c:
        for s in after.skills:
            if scoring.rank(s.tier) > scoring.rank(old.get(s.skillId, "")):
                bus.publish(DomainEvent(name="TierReached", userId=user_id,
                                        refs={"skillId": s.skillId, "skillName": s.name, "tier": s.tier}))
        for u in after.unlocks:
            if u.unlockedAt is None:
                res = await c.execute(insert(unlocks).values(user_id=user_id, opportunity_id=u.opportunityId, tier=u.tier,
                                                             source_evidence_id=evidence_id).on_conflict_do_nothing())
                if res.rowcount:
                    bus.publish(DomainEvent(name="UnlockGranted", userId=user_id, refs={
                        "opportunityId": u.opportunityId, "title": u.title, "description": u.description}))
    if policies.get("CONTRIBUTION_FROM_EVIDENCE") == "auto":
        await _profile().add_verified_contribution(user_id, evidence_id, title, e["summary"][:1000])


async def apply_social_evidence(se: SocialEvidence) -> None:
    """Module 4 hands a buddy review over (SocialEvidence v0.1)."""
    if not se.countsTowardPoints or not policies.validation().review_finalizes():
        return
    async with db.read() as c:
        status = (await c.execute(select(evidence.c.status).where(evidence.c.id == se.evidenceId))).scalar()
    if status != "awaiting_review":
        return
    if se.confirmed is False:
        await finalize(se.evidenceId, reviewer=(se.reviewerTier, se.rating or 1), peer_confirmed=False, force_needs_work=True)
    else:
        await finalize(se.evidenceId, reviewer=(se.reviewerTier, se.rating or 3), peer_confirmed=True)


async def award_reviewer_effort(reviewer_id: str, evidence_id: str) -> None:
    """D-37: reviewing earns effort points only when REVIEWER_EARNS=effort."""
    if policies.get("REVIEWER_EARNS") != "effort":
        return
    rules = policies.scoring_rules()
    async with db.tx() as c:
        await _award_effort(c, reviewer_id, None, None, None, rules, policies.snapshot(), reason="reviewed_peer")


async def timeout_sweep() -> None:
    """D-18: evidence awaiting a buddy for BUDDY_TIMEOUT_DAYS finalises on the rubric alone (not peer-confirmed)."""
    days = policies.get("BUDDY_TIMEOUT_DAYS")
    if not days or not policies.validation().timeout_finalizes():
        return
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    async with db.read() as c:
        ids = [str(i) for i in (await c.execute(select(evidence.c.id).where(and_(
            evidence.c.status == "awaiting_review", evidence.c.created_at < cutoff)))).scalars()]
    for i in ids:
        await finalize(i, reviewer=None, peer_confirmed=False)


async def recover_stuck() -> None:
    """Startup: evidence left in 'scoring' by a restart is scored again."""
    async with db.read() as c:
        rows = (await c.execute(select(evidence.c.id).where(evidence.c.status == "scoring"))).all()
    for r in rows:
        jobs.enqueue(f"rubric:{r.id}", lambda r=r: run_scoring(str(r.id)))


async def endorse(user_id: str, skill_id: str, tier: str, note: str | None) -> None:
    async with db.tx() as c:
        await c.execute(endorsements.insert().values(user_id=user_id, skill_id=skill_id, tier=tier, note=note))


async def is_mentor(user_id: str) -> bool:
    async with db.read() as c:
        return bool((await c.execute(select(endorsements.c.id).where(endorsements.c.user_id == user_id,
                                                                     endorsements.c.tier == "Mentor"))).first())


async def is_validated(user_id: str, evidence_id: str) -> bool:
    async with db.read() as c:
        return bool((await c.execute(select(evidence.c.id).where(evidence.c.id == evidence_id, evidence.c.user_id == user_id,
                                                                 evidence.c.status == "validated"))).first())


def _skill_name(career_id: str | None, skill_id: str) -> str:
    c = catalog.career(career_id)
    if c:
        for s in c["skills"]:
            if s["id"] == skill_id:
                return s["name"]
    return skill_id.replace("_", " ")
