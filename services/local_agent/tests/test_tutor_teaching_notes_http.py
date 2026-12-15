"""Synthetic, de-identified situations derived from six one-to-one lesson reports."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.mistake_learning_intake import MistakeLearningIntake
from home_study_agent.model_gateway import ModelGateway, ModelResult
from home_study_agent.tutor_blackboard import parse_tutor_blackboard_response
from test_app import client_for


# The observed scope and next check are deliberately narrower than an entire chapter.
LESSONS = [
    ("数学", "圆综合题的计算", "已经能完成证明，接下来的第一行算式还写不出来。", "从证明结论到第一个可计算的线段关系", "指出图中准备先求的线段及依据"),
    ("数学", "圆周角证明", "常规垂径定理计算做过，圆周角证明只跟着例题做过。", "能否独立选择所需角关系", "在新图中标出同弧所对的角"),
    ("数学", "反比例函数面积", "列式和前面的计算一致，末行少减了一项。", "能否自行核对末行的两项", "独立对照上下两行的减数"),
    ("数学", "二次函数图像", "刚听过系数和图像的例题，还没有自己画过图。", "能否独立从系数判断开口", "换一个函数独立判断开口并说明依据"),
    ("化学", "物质构成", "能说明还原性的例子，区分构成物质的微粒时有疑问。", "能否区分原子、分子和离子", "用一种新物质说明组成微粒"),
    ("化学", "铁氧元素个数比", "知道要用质量守恒，质量换成原子个数比这一步还没做。", "能否从元素质量过渡到粒子个数比", "独立列出质量到个数比的换算关系"),
]


class LessonGateway:
    configured = True

    def __init__(self, note, spoken):
        self.note = note
        self.spoken = spoken
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        content = {"blackboard": {"title": self.note["topic"], "segments": [{
            "narration": self.spoken, "blocks": [{"kind": "question", "text": self.spoken}]}]},
            "teaching_note": self.note}
        return ModelResult(content=json.dumps(content, ensure_ascii=False), provider="test", model="lesson", latency_ms=1)


def ask(client, sid, subject, question, action):
    response = client.post(f"/v1/sessions/{sid}/tutor", json={"subject": subject, "question": question,
        "hint_level": 4, "client_action_id": action})
    assert response.status_code == 200, response.text
    return response.json()


def switch(client, session, child, action):
    response = client.post(f"/v1/sessions/{session}/switch-child", json={"target_child_id": child, "client_action_id": action})
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


@pytest.mark.parametrize("subject,topic,observed,uncertainty,check", LESSONS)
def test_lesson_carries_actual_pending_step_across_restart_and_subject_start(tmp_path, subject, topic, observed, uncertainty, check):
    note = dict(topic=topic, observed=observed, uncertainty=uncertainty, move="根据孩子刚才的思路先核对一个步骤", next_check=check)
    gateway = LessonGateway(note, "你会从哪一步开始？")
    with client_for(tmp_path, model_gateway=gateway) as client:
        parent = client.post("/v1/parent/setup", json={"pin": "2468"}).json()["parent_token"]
        assert client.put("/v1/parent/privacy", headers={"X-HSC-Parent": parent},
                          json={"cloud_model_text_allowed": True}).status_code == 200
        initial = client.post("/v1/sessions", json={"child_id": "child-junior-3", "client_action_id": "teaching-notes-start"})
        sid = initial.json()["session_id"]
        question = f"请帮我看看{topic}。{observed}"
        lesson = ask(client, sid, subject, question, "teaching-notes-first")
        assert "teaching_note" in gateway.requests[0].messages[0]["content"]
        assert lesson["answer"] == gateway.spoken
        assert check not in json.dumps(lesson["output_envelope"]["result"], ensure_ascii=False)
        assert ask(client, sid, subject, question, "teaching-notes-first")["turn_id"] == lesson["turn_id"]
        assert len(gateway.requests) == 1
        other = switch(client, sid, "child-primary-4", "teaching-notes-switch-away")

    with client_for(tmp_path, model_gateway=gateway) as client:
        ask(client, other, subject, f"开始上{subject}课", "teaching-notes-other")
        assert check not in str(gateway.requests[-1].messages)
        current = switch(client, other, "child-junior-3", "teaching-notes-switch-back")
        other_subject = "数学" if subject == "化学" else "化学"
        ask(client, current, other_subject, f"开始上{other_subject}课", "teaching-notes-other-subject")
        assert check not in str(gateway.requests[-1].messages)
        ask(client, current, subject, f"开始上{subject}课", "teaching-notes-return")
        messages = gateway.requests[-1].messages
        recalled = json.loads(messages[-1]["content"])["相关教学记录（待核实的历史资料）"]
        if subject == "化学":
            assert recalled[0]["topic"] == topic and recalled[0]["observed"] == observed
            assert topic in recalled[0]["next_check"] and "第一步" in recalled[0]["next_check"]
        else:
            assert recalled == [note]
        assert sid not in messages[-1]["content"]


@pytest.mark.parametrize("malformed", ['{"teaching_note":{"observed":"私下笔记"}}',
                                     '{"blackboard":{},"teaching_note":{"observed":"私下笔记"'])
def test_invalid_presentation_never_speaks_private_teaching_note(malformed):
    answer, board = parse_tutor_blackboard_response(malformed, "数学", 4)
    assert "私下笔记" not in answer and "teaching_note" not in str(board)


@pytest.mark.parametrize('with_help', [False, True])
def test_tutor_notebook_and_next_lesson_share_a_correctable_step(tmp_path, with_help):
    child = "child-junior-3"
    topic = "反比例函数面积"
    initial_words = "我列对了面积关系，最后一行漏减了小三角形。"
    if with_help:
        initial_words = "妈妈帮我列了面积关系，最后一行漏减了小三角形。"
    correction = "这次减了三角形，是把点的纵坐标抄错了。"
    first_note = dict(topic=topic, observed=initial_words, move="核对末行减数",
                      uncertainty="下一次能否独立完成减法", next_check="独立核对面积差的最后一行")
    revised = dict(topic=topic, observed=correction, move="对照原图的纵坐标",
                   uncertainty="新图能否独立读准坐标", next_check="换图独立读出点的纵坐标")
    ordinary_inputs, notebook_inputs, notebook_system = [], [], []

    async def provider(req):
        messages = json.loads(req.content)["messages"]
        system = messages[0]["content"]
        if "逐步讲解核对员" in system:
            payload = {"valid": True}
        elif "中立事实核查员" in system:
            payload = {"claim_status": "no_claim", "facts": "应核对本次所读纵坐标。"}
        elif "teaching_note" in system and "coaching_step" in messages[1]["content"]:
            notebook_inputs.append(json.loads(messages[1]["content"]))
            notebook_system.append(system)
            payload = {"phase": "explain_step", "text": "先沿原图把点移到纵轴，对照算式里抄下的纵坐标。", "teaching_note": revised}
        else:
            ordinary_inputs.append(messages)
            payload = {"blackboard": {"title": topic, "segments": [{"narration": "先看最后一行用了哪两个量。",
                       "blocks": [{"kind": "text", "text": "核对两个量"}]}]}, "teaching_note": first_note}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)},
                                                      "finish_reason": "stop"}]})

    settings = Settings(data_dir=tmp_path, database_path=tmp_path / "shared.db", maintenance_enabled=False,
                        session_token="synthetic-local-acceptance-token", model_api_key="synthetic-primary",
                        tutor_explanation_api_key="synthetic-test-only", tutor_explanation_base_url="https://tutor.invalid/v1")

    def open_client():
        gateway = ModelGateway(settings, transport=httpx.MockTransport(provider))
        return TestClient(create_app(settings, model_gateway=gateway), client=("127.0.0.1", 41200),
                          headers={"X-HSC-Session": settings.session_token})

    with open_client() as client:
        token = client.post("/v1/parent/setup", json={"pin": "2468"}).json()["parent_token"]
        assert client.put("/v1/parent/privacy", headers={"X-HSC-Parent": token},
                          json={"cloud_model_text_allowed": True}).status_code == 200
        sid = client.post("/v1/sessions", json={"child_id": child, "client_action_id": "shared-notebook-start"}).json()["session_id"]
        db = client.app.state.repository.database
        mistake = MistakeLearningIntake(db).create(
            child_id=child, session_id=sid, subject="数学", question=topic + "：用大三角形面积减去小三角形面积。",
            submitted_answer="列出两个三角形面积，抄错纵坐标。", client_action_id="shared-notebook-capture")
        original_turn = ask(client, sid, "数学", topic + "。" + initial_words, "shared-notebook-first")
        response = client.post(f"/v1/mistakes/{mistake['mistake_id']}/learning/coach", json={
            "child_id": child, "session_id": sid, "client_action_id": "shared-notebook-correct", "original_review": True,
            "utterance": correction})
        assert response.status_code == 200 and response.json()["action_status"] == "completed", response.text
        assert notebook_inputs[-1]["teaching_notes"] == [first_note] and notebook_inputs[-1]["utterance"] == correction
        assert ('从本题原答中找到需要帮助的那一步' in notebook_system[-1]) == with_help
        if with_help:
            with db.connect() as c:
                meta = c.execute("SELECT provider_json FROM mistake_learning_action WHERE client_action_id=?",
                                 ('shared-notebook-correct',)).fetchone()
            policy = json.loads(meta[0])['learner_teaching_policy']
            assert policy['action'] == 'scaffold'
            assert policy['basis'] not in notebook_system[-1] + str(notebook_inputs[-1])
        other = switch(client, sid, "child-primary-4", "shared-notebook-switch-away")

    with open_client() as client:
        sid = switch(client, other, child, "shared-notebook-switch-back")
        resumed = ask(client, sid, "数学", "开始上数学课", "shared-notebook-next-class")
        with client.app.state.repository.database.connect() as c:
            saved = c.execute("SELECT note_id FROM lesson_teaching_note WHERE source_kind='mistake' AND child_id=?", (child,)).fetchone()
            first = c.execute("SELECT superseded_by FROM lesson_teaching_note WHERE tutor_turn_id=?",
                              (original_turn["turn_id"],)).fetchone()
        assert saved is not None
        assert first is not None and first["superseded_by"] == saved["note_id"]
        assert resumed["output_envelope"]["consulted_teaching_notes"] == [saved["note_id"]]
        shared = json.loads(ordinary_inputs[-1][-1]["content"])["相关教学记录（待核实的历史资料）"]
        assert shared[0]["topic"] == topic and shared[0]["observed"] == correction
        from home_study_agent.teaching_notes import consulted_sources_current
        with client.app.state.repository.database.connect() as c:
            assert consulted_sources_current(c, child, resumed["output_envelope"])
            c.execute("UPDATE mistake_learning_card SET submitted_answer=? WHERE mistake_id=?", ("更正了原答", mistake["mistake_id"]))
            assert not consulted_sources_current(c, child, resumed["output_envelope"])


def test_tutor_observation_preserves_the_childs_negation():
    from home_study_agent.tutor_blackboard import teaching_note_from_presentation
    note = dict(topic="面积", observed="会计算", uncertainty="列式还待复核", move="核对面积关系", next_check="独立列式")
    content = json.dumps({"teaching_note": note}, ensure_ascii=False)
    assert teaching_note_from_presentation(content, "我还不会计算。", [])["observed"] == "本轮尚无可核对的独立作答。"
    assert teaching_note_from_presentation(content, "会计算，但不懂推导。", [])["observed"] == "会计算"


def test_numbered_observation_persists_the_childs_qualification_and_rejects_recycled_evidence(tmp_path):
    words = "题给了五分钟。我找到了时间，但列式是看着别人写的。为什么要用它除？"
    statement = "我找到了时间，但列式是看着别人写的。"
    note = dict(topic="每分钟的路程", observed="@2", uncertainty="能否独立判断每分钟所求的量",
                move="按一分钟分段解释", next_check="给一段新路程和用时，让孩子先列式并说单位")
    gate = LessonGateway(note, "如果只看其中的一分钟，你想知道哪一个量？")
    with client_for(tmp_path, model_gateway=gate) as client:
        token = client.post("/v1/parent/setup", json={"pin": "2468"}).json()["parent_token"]
        client.put("/v1/parent/privacy", headers={"X-HSC-Parent": token}, json={"cloud_model_text_allowed": True}).raise_for_status()
        sid = client.post("/v1/sessions", json={"child_id": "child-primary-4", "client_action_id": "observation-initial"}).json()["session_id"]
        first = ask(client, sid, "数学", words, "observation-trial")
        assert json.loads(gate.requests[-1][1]["content"].split("observation_quotes=")[1])["@2"] == statement
        other = switch(client, sid, "child-junior-3", "observation-switch-out")
    with client_for(tmp_path, model_gateway=gate) as client:
        sid = switch(client, other, "child-primary-4", "observation-switch-back")
        with client.app.state.repository.database.connect() as c:
            saved = c.execute("SELECT content_json,is_pending FROM lesson_teaching_note WHERE tutor_turn_id=?",
                              (first["turn_id"],)).fetchone()
        assert saved["is_pending"] and json.loads(saved["content_json"]) == {**note, "observed": statement}
        gate.note = {**note, "observed": statement}
        second = ask(client, sid, "数学", "开始上数学课", "observation-next")
        assert second["output_envelope"]["consulted_teaching_notes"]
        with client.app.state.repository.database.connect() as c:
            assert c.execute("SELECT COUNT(*) FROM lesson_teaching_note").fetchone()[0] == 1


def test_observation_references_do_not_reintroduce_redacted_or_stale_text():
    from home_study_agent.teaching_notes import observed_from_turn, observation_quotes
    from home_study_agent.mistake_learning import _source_only_coaching_note
    words = "测试称呼抄好了。我的邮箱是a@example.com。我自己只会证明，还不知道第一步怎么算。你能看一下吗？"
    quotes = observation_quotes(words, ["测试称呼"])
    assert quotes == {"@1": "我自己只会证明，还不知道第一步怎么算。"}
    assert observed_from_turn("@2", words, quotes) is None
    assert observed_from_turn("@1", "完全不同的题目。", quotes) is None
    qualified = "我能找出时间，但为什么用它除呢？"
    assert observed_from_turn("我能找出时间", qualified, observation_quotes(qualified)) == qualified
    old = dict(topic="圆综合计算", observed="我自己能算", uncertainty="第一行列式是否正确",
               move="核对第一行算式", next_check="换一道题独立写第一行")
    source = {"question": "如何求半径？", "title": "圆综合计算", "original_answer": old["observed"]}
    parsed = {"phase": "question", "teaching_note": old}
    assert _source_only_coaching_note(parsed, source, words, graph_material=False, prior_notes=[old]) is None
    assert _source_only_coaching_note(parsed, source, None, graph_material=False)["observed"] == old["observed"]
    parsed["teaching_note"] = {**old, "observed": "@1"}
    assert _source_only_coaching_note(parsed, source, words, graph_material=False, prior_notes=[old],
                                      observation_quotes=quotes)["observed"] == quotes["@1"]
