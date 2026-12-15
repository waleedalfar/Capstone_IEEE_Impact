"""D-57: the guide in the Wish Engine's guided chat answers in scope only, stores what was asked, and checks an
evidence write-up without writing it."""
from app.modules.wish.prompts.chat_v1 import NO_FREE_TEXT, OUT_OF_SCOPE
from app.policies import loader
from tests.integration.test_mike_buddy import setup_three


async def test_guide_answers_in_scope_and_refuses_the_rest(api, users):
    a, b, _, sm_id = await setup_three(api, users)
    wid = (await api.get(f"/api/v1/selected-moves/{sm_id}", headers=a["h"])).json()["selectedMove"]["wishId"]

    r = await api.post("/api/v1/chat", json={"wishId": wid, "stage": "moves", "message": "Why does move 1 fit my wish?"}, headers=a["h"])
    assert r.status_code == 200, r.text
    student, guide = r.json()["messages"]
    assert student["role"] == "student" and guide["role"] == "guide"
    assert guide["inScope"] is True and guide["action"] == "explain_move" and guide["body"]

    # Out of scope: the server's fixed reply, never model text.
    r = await api.post("/api/v1/chat", json={"wishId": wid, "stage": "moves", "message": "What's the weather tomorrow? (off-topic)"},
                       headers=a["h"])
    guide = r.json()["messages"][1]
    assert guide["inScope"] is False and guide["body"] == OUT_OF_SCOPE and guide["action"] == "none"

    # Kept per wish, and only for its owner.
    hist = (await api.get(f"/api/v1/chat?wishId={wid}", headers=a["h"])).json()["messages"]
    assert [m["role"] for m in hist] == ["student", "guide", "student", "guide"]
    assert (await api.get(f"/api/v1/chat?wishId={wid}", headers=b["h"])).json()["messages"] == []
    # Someone else's wish id is ignored: the question is answered without it and stored without it.
    r = await api.post("/api/v1/chat", json={"wishId": wid, "stage": "wish", "message": "Is my wish too broad?"}, headers=b["h"])
    assert r.status_code == 200
    assert len((await api.get(f"/api/v1/chat?wishId={wid}", headers=a["h"])).json()["messages"]) == 4

    # Limits: length, stage.
    assert (await api.post("/api/v1/chat", json={"stage": "moves", "message": "x" * 501}, headers=a["h"])).status_code == 400
    assert (await api.post("/api/v1/chat", json={"stage": "homework", "message": "hi"}, headers=a["h"])).status_code == 400

    with loader.override(CHAT_FREE_TEXT=False):
        r = await api.post("/api/v1/chat", json={"wishId": wid, "stage": "moves", "message": "What does Explore mean?"}, headers=a["h"])
        assert r.json()["messages"][1]["body"] == NO_FREE_TEXT


async def test_write_up_check_only_points_out_gaps(api, users):
    a, b, _, sm_id = await setup_three(api, users)
    body = {"selectedMoveId": sm_id, "summary": "Built the test rig and logged three runs.", "files": 1, "links": 0}
    r = await api.post("/api/v1/chat/evidence-check", json=body, headers=a["h"])
    assert r.status_code == 200, r.text
    check = r.json()["check"]
    assert set(check) == {"missing", "questions", "promptVersion"}
    assert all(q.endswith("?") for q in check["questions"])
    assert (await api.post("/api/v1/chat/evidence-check", json=body, headers=b["h"])).status_code == 404   # not their move
    assert (await api.post("/api/v1/chat/evidence-check", json={**body, "summary": "short"}, headers=a["h"])).status_code == 400
    with loader.override(CHAT_FREE_TEXT=False):
        assert (await api.post("/api/v1/chat/evidence-check", json=body, headers=a["h"])).status_code == 403


async def test_one_student_cannot_spam_the_guide(api, users, monkeypatch):
    from app.config import config
    from app.modules.wish import chat

    a, b, _, sm_id = await setup_three(api, users)
    ask = {"stage": "wish", "message": "Is my wish too broad?"}

    # Per minute (in memory): the 7th question in a minute is refused, and someone else is unaffected.
    monkeypatch.setattr(config, "rate_limit", True)
    codes = [(await api.post("/api/v1/chat", json=ask, headers=a["h"])).status_code for _ in range(7)]
    assert codes == [200] * 6 + [429]
    r = await api.post("/api/v1/chat/evidence-check", json={"selectedMoveId": sm_id, "summary": "Built the rig and ran it."}, headers=a["h"])
    assert r.status_code == 429 and r.json()["retry_after_s"] >= 1      # write-up checks share the budget
    assert (await api.post("/api/v1/chat", json=ask, headers=b["h"])).status_code == 200
    # ...and the guide's budget is separate from move generation's.
    assert (await api.post("/api/v1/classify", json={"wishText": "Pass the FE exam"}, headers=a["h"])).status_code == 200
    monkeypatch.setattr(config, "rate_limit", False)

    # Per day (counted from what is stored, so a restart doesn't reset it).
    monkeypatch.setattr(chat, "DAILY_QUESTIONS", 8)
    assert (await api.post("/api/v1/chat", json=ask, headers=a["h"])).status_code == 200
    assert (await api.post("/api/v1/chat", json=ask, headers=a["h"])).status_code == 200
    r = await api.post("/api/v1/chat", json=ask, headers=a["h"])
    assert r.status_code == 429 and "today" in r.json()["error"]


async def test_guide_sees_what_is_on_screen(api, users, monkeypatch):
    from app.modules.wish import chat

    a, _, _, sm_id = await setup_three(api, users)
    seen = {}
    real = chat.build_chat_prompt

    def spy(ctx, message, hint=None):
        seen["user"] = real(ctx, message, hint)["user"]
        return real(ctx, message, hint)
    monkeypatch.setattr(chat, "build_chat_prompt", spy)
    body = {"stage": "questions", "message": "What do you mean by this one?",
            "onScreen": {"why": "Real experience before I graduate", "question": "How many hours a week can you give this?",
                         "answers": ["Under 2", "2 to 5", "More than 5"],
                         "followUps": [{"question": "Where are you now?", "answer": "Just starting"}]}}
    assert (await api.post("/api/v1/chat", json=body, headers=a["h"])).status_code == 200
    assert "How many hours a week" in seen["user"] and "2 to 5" in seen["user"]
    assert "Just starting" in seen["user"] and "Real experience" in seen["user"]
    too_long = {**body, "onScreen": {"question": "x" * 201}}
    assert (await api.post("/api/v1/chat", json=too_long, headers=a["h"])).status_code == 400
