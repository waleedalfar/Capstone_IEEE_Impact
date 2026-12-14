"""D-56 (pilot feedback): evidence drafts saved on the server, several files and links in one submission, a new version
replacing evidence until it is validated, withdrawing, and reviewers following the new version."""
from app.platform import jobs
from app.policies import loader
from tests.integration.test_mike_buddy import invite, setup_three

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def form(sm_id, summary="Built the test rig and logged three runs; deflection matched the model within 5%.", **extra):
    return {"selectedMoveId": sm_id, "summary": summary, **extra}


async def test_draft_survives_and_becomes_the_evidence(api, users):
    a, _, c, sm_id = await setup_three(api, users)
    q = f"?selectedMoveId={sm_id}"
    assert (await api.get(f"/api/v1/evidence-drafts{q}", headers=a["h"])).json()["draft"]["summary"] == ""
    assert (await api.get(f"/api/v1/evidence-drafts{q}", headers=c["h"])).status_code == 404       # not their move

    # Text and a half-typed link autosave; files upload straight away and keep their text.
    r = await api.put("/api/v1/evidence-drafts", json={"selectedMoveId": sm_id, "summary": "Half done", "links": ["https://gi"]},
                      headers=a["h"])
    assert r.status_code == 200, r.text
    up = await api.post("/api/v1/evidence-drafts/files", data={"selectedMoveId": sm_id},
                        files={"file": ("runs.txt", b"Run 1: 40 N, 3.1 mm. Run 2: 40 N, 3.0 mm.", "text/plain")}, headers=a["h"])
    assert up.status_code == 200, up.text
    photo = (await api.post("/api/v1/evidence-drafts/files", data={"selectedMoveId": sm_id},
                            files={"file": ("rig.png", PNG, "image/png")}, headers=a["h"])).json()["file"]
    bad = await api.post("/api/v1/evidence-drafts/files", data={"selectedMoveId": sm_id},
                         files={"file": ("x.exe", b"MZ\x00\x00binary", "application/octet-stream")}, headers=a["h"])
    assert bad.status_code == 400

    # Coming back later: the draft is still there; a removed file is gone from it.
    d = (await api.get(f"/api/v1/evidence-drafts{q}", headers=a["h"])).json()["draft"]
    assert d["summary"] == "Half done" and d["links"] == ["https://gi"] and [f["name"] for f in d["files"]] == ["runs.txt", "rig.png"]
    assert (await api.delete(f"/api/v1/evidence-drafts/files/{photo['id']}{q}", headers=a["h"])).status_code == 200
    assert [f["name"] for f in (await api.get(f"/api/v1/evidence-drafts{q}", headers=a["h"])).json()["draft"]["files"]] == ["runs.txt"]

    # Submit: a bad link is refused; then the draft's file, a new upload and two links make one submission.
    assert (await api.post("/api/v1/evidence", data=form(sm_id, links=["not a link"], fromDraft="true"), headers=a["h"])).status_code == 400
    r = await api.post("/api/v1/evidence", data=form(sm_id, links=["https://github.com/x/rig", "https://youtu.be/abc"], fromDraft="true"),
                       files=[("files", ("rig.png", PNG, "image/png"))], headers=a["h"])
    assert r.status_code == 202, r.text
    ev = r.json()["evidence"]
    assert [(i["kind"], i["fileName"] or i["url"]) for i in ev["items"]] == [
        ("file", "runs.txt"), ("file", "rig.png"), ("link", "https://github.com/x/rig"), ("link", "https://youtu.be/abc")]
    assert ev["artifactType"] == "file" and ev["fileName"] == "runs.txt" and ev["artifactUrl"] == "https://github.com/x/rig"
    assert (await api.get(f"/api/v1/evidence-drafts{q}", headers=a["h"])).json()["draft"]["files"] == []   # draft used up

    # The rubric read the text file, and each file can be opened.
    from app.modules.growth import service
    text = await service.rubric_text(ev["id"])
    assert "Run 2: 40 N" in text and "https://youtu.be/abc" in text and "rig.png" in text
    url = await api.get(f"/api/v1/evidence/{ev['id']}/items/{ev['items'][0]['id']}/file-url", headers=a["h"])
    assert url.status_code == 200 and url.json()["url"]
    assert (await api.get(f"/api/v1/evidence/{ev['id']}/items/{ev['items'][0]['id']}/file-url", headers=c["h"])).status_code == 404
    await jobs.drain()


async def test_limits(api, users):
    a, _, _, sm_id = await setup_three(api, users)
    with loader.override(EVIDENCE_MAX_FILES=2, EVIDENCE_MAX_LINKS=1):
        files = [("files", (f"n{i}.txt", b"notes %d" % i, "text/plain")) for i in range(3)]
        assert (await api.post("/api/v1/evidence", data=form(sm_id), files=files, headers=a["h"])).status_code == 400
        two_links = form(sm_id, links=["https://a.example", "https://b.example"])
        assert (await api.post("/api/v1/evidence", data=two_links, headers=a["h"])).status_code == 400
    big = b"a" * (10 * 1024 * 1024 + 1)
    assert (await api.post("/api/v1/evidence", data=form(sm_id), files=[("files", ("big.txt", big, "text/plain"))],
                           headers=a["h"])).status_code == 413


async def test_new_version_until_validated_and_reviewer_follows(api, users):
    a, b, _, sm_id = await setup_three(api, users)
    assert (await invite(api, a, sm_id, b["handle"])).status_code == 201
    iid = (await api.get("/api/v1/invitations?box=received", headers=b["h"])).json()["invitations"][0]["id"]
    await api.post(f"/api/v1/invitations/{iid}/accept", headers=b["h"])

    v1 = (await api.post("/api/v1/evidence", data=form(sm_id), files=[("files", ("plan.txt", b"Test plan v1", "text/plain"))],
                         headers=a["h"])).json()["evidence"]
    await jobs.drain()
    v1 = (await api.get(f"/api/v1/evidence/{v1['id']}", headers=a["h"])).json()["evidence"]
    assert v1["status"] == "awaiting_review" and v1["pendingPoints"] is not None

    # A new version keeps the earlier file, adds a link; the earlier one is withdrawn and its pending points go.
    keep = v1["items"][0]["id"]
    r = await api.post("/api/v1/evidence", data=form(sm_id, summary="Second run with the fixed clamp; error now 2%.",
                                                     revisionOf=v1["id"], keepItemIds=[keep], links=["https://example.com/run2"]),
                       headers=a["h"])
    assert r.status_code == 202, r.text
    v2 = r.json()["evidence"]
    assert v2["revisionOf"] == v1["id"] and [i["fileName"] or i["url"] for i in v2["items"]] == ["plan.txt", "https://example.com/run2"]
    old = (await api.get(f"/api/v1/evidence/{v1['id']}", headers=a["h"])).json()["evidence"]
    assert old["status"] == "withdrawn" and old["replacedBy"] == v2["id"]
    # Only the newest version can be replaced.
    again = await api.post("/api/v1/evidence", data=form(sm_id, revisionOf=v1["id"]), headers=a["h"])
    assert again.status_code == 409
    await jobs.drain()
    g = (await api.get("/api/v1/growth", headers=a["h"])).json()["growth"]
    v2s = (await api.get(f"/api/v1/evidence/{v2['id']}", headers=a["h"])).json()["evidence"]
    assert g["totals"]["pending"] == v2s["pendingPoints"]                    # the withdrawn version's pending points are gone

    # The reviewer is told, and reviews the new version.
    kinds = [i["kind"] for i in (await api.get("/api/v1/feed", headers=b["h"])).json()["items"]]
    assert "evidence_revised" in kinds
    queue = (await api.get("/api/v1/reviews/queue", headers=b["h"])).json()["queue"]
    assert queue[0]["evidence"]["id"] == v2["id"] and queue[0]["needsFeedback"]
    fb = await api.post(f"/api/v1/invitations/{iid}/feedback", json={"evidenceId": v2["id"], "rating": 5, "confirms": True,
                                                                     "body": "Clear and checked."}, headers=b["h"])
    assert fb.status_code == 200, fb.text
    await jobs.drain()
    # Validated evidence is final: no new version, no withdrawing.
    assert (await api.post("/api/v1/evidence", data=form(sm_id, revisionOf=v2["id"]), headers=a["h"])).status_code == 409
    assert (await api.post(f"/api/v1/evidence/{v2['id']}/withdraw", headers=a["h"])).status_code == 409


async def test_needs_work_only_rule(api, users):
    a, _, _, sm_id = await setup_three(api, users)
    v1 = (await api.post("/api/v1/evidence", data=form(sm_id), headers=a["h"])).json()["evidence"]
    await jobs.drain()
    with loader.override(RESUBMIT_UNTIL="needs_work"):
        r = await api.post("/api/v1/evidence", data=form(sm_id, revisionOf=v1["id"]), headers=a["h"])
        assert r.status_code == 409


async def test_withdraw_reopens_the_move(api, users):
    a, _, _, sm_id = await setup_three(api, users)
    v1 = (await api.post("/api/v1/evidence", data=form(sm_id), headers=a["h"])).json()["evidence"]
    await jobs.drain()
    r = await api.post(f"/api/v1/evidence/{v1['id']}/withdraw", headers=a["h"])
    assert r.status_code == 200, r.text
    assert r.json()["evidence"]["status"] == "withdrawn"
    sm = (await api.get(f"/api/v1/selected-moves/{sm_id}", headers=a["h"])).json()["selectedMove"]
    assert sm["status"] == "active"
    assert (await api.get("/api/v1/growth", headers=a["h"])).json()["growth"]["totals"]["pending"] == 0
    assert (await api.post(f"/api/v1/evidence/{v1['id']}/withdraw", headers=a["h"])).status_code == 409
    # New evidence can be submitted for the reopened move.
    assert (await api.post("/api/v1/evidence", data=form(sm_id), headers=a["h"])).status_code == 202
    await jobs.drain()
