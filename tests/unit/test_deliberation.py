# -*- coding: utf-8 -*-
"""tests/unit/test_deliberation.py — 议事大厅（多模型合议/打分）引擎与路由契约（v1.0.801）。

覆盖四层：
  A. 纯函数：parse_review_json 宽容解析（围栏/垃圾包裹/dict 形态/钳位/剔除）、
     band_of 档位、best_index 并列取先、aggregate_scores 自评 0.5 加权精确值。
  B. 事件流契约（mock stream_llm_events）：run_hall 两阶段顺序与计数、评审席
     解析失败剔除不计均值、纯分析失败路径、<2 模型错误；run_audit 单份回答
     index=1 契约与失败剔除。
  C. 路由层：/api/chat/hall 与 /api/chat/hall/audit 的参数校验 400；
     hall.model_ids 配置 round-trip（保序去重剔无效、DEFAULT_CONFIG 防抹段）。
  D. 持久化：_hall_run_to_sse 的 SSE 帧形状 + hall blocks 落库 +
     _clamp_blocks 白名单后 name/text/n 字段存活（前端重放依赖）。

安全边界锁：mock 断言分析/评审调用一律 tools=None（大厅只分析、不碰桌面）。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from services import deliberation as D  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_run_trace(tmp_path, monkeypatch):
    """v1.0.801：本文件的 SSE/路由用例会触碰 run_trace 内存缓冲，必须与
    同进程其他用例（尤其 test_run_trace 的「空 runs 目录」假设）隔离：
      · 本文件运行期间把 workspace_root 指向 tmp，任何 flush 都不落真实工作区；
      · teardown 清空 run_trace 全局 _buffers——hall 路由 400 前若 record 过
        chat_start（或将来真流式用例产生事件），残留行会被后续任何
        flush_all/list_runs 冲进别家 tmp 目录，造成跨文件假失败。
    """
    from core import paths, run_trace as RT
    monkeypatch.setattr(paths, "workspace_root", lambda: str(tmp_path))
    yield
    with RT._write_lock:
        RT._buffers.clear()


# ─────────────────────────────────────────────────────────────
# A. 纯函数
# ─────────────────────────────────────────────────────────────

class TestParseReviewJson:
    def test_plain_json(self):
        raw = json.dumps({"scores": [{"index": 1, "score": 8, "issues": ["缺依据"],
                                      "verdict": "基本可用"}]})
        out = D.parse_review_json(raw)
        assert out == {1: {"score": 8.0, "issues": ["缺依据"], "verdict": "基本可用"}}

    def test_fenced_json(self):
        raw = '```json\n{"scores":[{"index":1,"score":7}]}\n```'
        assert D.parse_review_json(raw) == {1: {"score": 7.0, "issues": [], "verdict": ""}}

    def test_garbage_around_json(self):
        raw = ('好的，以下是评分结果：\n{"scores":[{"index":1,"score":9},'
               '{"index":2,"score":6.5}]}\n希望对你有帮助！')
        out = D.parse_review_json(raw)
        assert out is not None
        assert out[1]["score"] == 9.0 and out[2]["score"] == 6.5

    def test_scores_as_dict(self):
        raw = json.dumps({"scores": {"1": {"score": 8}, "2": {"score": 7}}})
        out = D.parse_review_json(raw)
        assert out[1]["score"] == 8.0 and out[2]["score"] == 7.0

    def test_top_level_numeric_keys(self):
        # 有的模型把打分直接铺在顶层：{"1": {...}}
        raw = json.dumps({"1": {"score": 8}, "2": {"score": 5}})
        out = D.parse_review_json(raw)
        assert out is not None and out[2]["score"] == 5.0

    def test_short_keys_i_s_v(self):
        raw = json.dumps({"scores": [{"i": 1, "s": 8, "v": "行"}]})
        out = D.parse_review_json(raw)
        assert out == {1: {"score": 8.0, "issues": [], "verdict": "行"}}

    @pytest.mark.parametrize("raw", ["不是 JSON", "", None, 123, "[]",
                                     '{"scores": "不是列表"}'])
    def test_garbage_returns_none(self, raw):
        assert D.parse_review_json(raw) is None

    def test_score_clamped_to_range(self):
        raw = json.dumps({"scores": [{"index": 1, "score": 12},
                                  {"index": 2, "score": -5}]})
        out = D.parse_review_json(raw)
        assert out[1]["score"] == 10.0 and out[2]["score"] == 0.0

    def test_bad_score_entry_dropped_not_zero(self):
        # 解析不出分数的条目**剔除**（不当 0 分算——一个抽风模型不该拖垮全场）
        raw = json.dumps({"scores": [{"index": 1, "score": "abc"},
                                  {"index": 2, "score": 6}]})
        out = D.parse_review_json(raw)
        assert 1 not in out and out[2]["score"] == 6.0

    def test_all_entries_bad_returns_none(self):
        raw = json.dumps({"scores": [{"index": 1, "score": "abc"}]})
        assert D.parse_review_json(raw) is None

    def test_issues_string_wrapped_and_capped(self):
        raw = json.dumps({"scores": [{"index": 1, "score": 5,
                                      "issues": "一个字符串问题",
                                      "verdict": "x" * 500}]})
        out = D.parse_review_json(raw)
        assert out[1]["issues"] == ["一个字符串问题"]
        assert len(out[1]["verdict"]) == 300

    def test_issues_list_capped_at_10(self):
        issues = ["i%d" % i for i in range(15)]
        raw = json.dumps({"scores": [{"index": 1, "score": 5, "issues": issues}]})
        out = D.parse_review_json(raw)
        assert out[1]["issues"] == issues[:10]


class TestBandAndBest:
    @pytest.mark.parametrize("final,band", [
        (8.0, "high"), (9.5, "high"), (7.99, "ok"), (6.0, "ok"),
        (5.99, "low"), (0.0, "low"), (None, "no_score"),
    ])
    def test_band_thresholds(self, final, band):
        assert D.band_of(final) == band

    def test_best_index_highest(self):
        agg = {1: {"final": 6.0}, 2: {"final": 8.5}, 3: {"final": 7.0}}
        assert D.best_index(agg) == 2

    def test_best_index_tie_goes_to_first(self):
        agg = {1: {"final": 8.0}, 2: {"final": 8.0}}
        assert D.best_index(agg) == 1

    def test_best_index_none_when_no_score(self):
        assert D.best_index({1: {"final": None}, 2: {"final": None}}) is None


class TestAggregate:
    def test_self_weight_half_exact_math(self):
        # 回答 A：自评(A 给 A) 8 分 × 0.5 + 他评(B 给 A) 4 分 × 1.0 → (4+4)/1.5 = 5.33
        # 回答 B：他评(A 给 B) 9 分 × 1.0 + 自评(B 给 B) 6 分 × 0.5 → (9+3)/1.5 = 8.0
        answers = [{"model_id": "A", "name": "A", "ok": True, "text": "a"},
                   {"model_id": "B", "name": "B", "ok": True, "text": "b"}]
        reviews = {
            "A": {1: {"score": 8.0}, 2: {"score": 9.0}},
            "B": {1: {"score": 4.0}, 2: {"score": 6.0}},
        }
        agg = D.aggregate_scores(answers, reviews)
        assert agg[1]["final"] == 5.33 and agg[1]["band"] == "low"
        assert agg[2]["final"] == 8.0 and agg[2]["band"] == "high"
        # 权重明细：自评席 0.5、他评席 1.0
        w = {v["reviewer"]: v["weight"] for v in agg[1]["votes"]}
        assert w == {"A": 0.5, "B": 1.0}
        assert agg[1]["n_votes"] == 2

    def test_no_votes_gives_no_score_not_zero(self):
        answers = [{"model_id": "A", "ok": True, "text": "a"}]
        agg = D.aggregate_scores(answers, {})
        assert agg[1] == {"final": None, "band": "no_score", "n_votes": 0, "votes": []}

    def test_reviewer_partial_coverage(self):
        # 评审席只覆盖 index 1：回答 2 拿不到票 → no_score（不是 0 分）
        answers = [{"model_id": "A", "ok": True, "text": "a"},
                   {"model_id": "B", "ok": True, "text": "b"}]
        agg = D.aggregate_scores(answers, {"A": {1: {"score": 9.0}}})
        assert agg[1]["final"] == 9.0
        assert agg[2]["final"] is None and agg[2]["band"] == "no_score"

    def test_failed_reviewer_absent_from_reviews(self):
        # 失败评审席在 run_* 层已被剔除——aggregate 只对到场的票做均值
        answers = [{"model_id": "A", "ok": True, "text": "a"},
                   {"model_id": "B", "ok": True, "text": "b"}]
        agg = D.aggregate_scores(answers, {"B": {1: {"score": 5.0}, 2: {"score": 7.0}}})
        assert agg[1]["final"] == 5.0 and agg[1]["n_votes"] == 1
        assert agg[2]["final"] == 7.0


class TestHallModels:
    def _cfg(self):
        return {"models": [
            {"id": "A", "name": "甲", "model": "m-a", "enabled": True, "is_default": True},
            {"id": "B", "name": "乙", "model": "m-b", "enabled": True},
            {"id": "C", "name": "丙", "model": "m-c", "enabled": False},
        ]}

    def test_order_dedup_drop_invalid(self):
        out = D.hall_models(self._cfg(), ["B", "A", "B", "C", "X"])
        assert [m["id"] for m in out] == ["B", "A"]   # C 禁用 / X 不存在 → 剔除

    def test_empty(self):
        assert D.hall_models(self._cfg(), []) == []
        assert D.hall_models(self._cfg(), None) == []


# ─────────────────────────────────────────────────────────────
# B. 事件流契约（mock stream_llm_events）
# ─────────────────────────────────────────────────────────────

def _cfg_two():
    return {"models": [
        {"id": "A", "name": "甲", "model": "m-a", "enabled": True, "is_default": True},
        {"id": "B", "name": "乙", "model": "m-b", "enabled": True},
    ]}


def _install_mock(monkeypatch, answers, reviews, answer_fail=()):
    """按 model id 分派假流：分析调用出答案全文，评审调用出打分 JSON。
    answer_fail 里的模型分析调用改为吐 error 事件（非瞬态码，不触发自动重试）。"""
    import llm_client

    def fake_stream(model, messages, tools=None, poll_abort=None, **kw):
        assert tools is None, "大厅分析/评审调用必须 tools=None（不碰桌面）"
        mid = model.get("id") or model.get("model")
        sys_msg = messages[0].get("content") if messages else ""
        if isinstance(sys_msg, str) and "独立顾问" in sys_msg:
            if mid in answer_fail:
                yield ("error", "boom", "server_error")
                return
            yield ("token", answers[mid])
            yield ("done",)
        else:
            yield ("token", reviews[mid])
            yield ("done",)

    monkeypatch.setattr(llm_client, "stream_llm_events", fake_stream)


class TestRunHall:
    def test_full_contract_and_weighted_best(self, monkeypatch):
        _install_mock(monkeypatch,
                      answers={"A": "答 A", "B": "答 B"},
                      reviews={"A": json.dumps({"scores": [{"index": 1, "score": 8},
                                                          {"index": 2, "score": 9}]}),
                               "B": json.dumps({"scores": [{"index": 1, "score": 4},
                                                          {"index": 2, "score": 6}]})})
        evs = list(D.run_hall(_cfg_two(), ["A", "B"], "1+1 等于几？"))
        types = [e["type"] for e in evs]
        assert evs[0]["type"] == "hall_start"
        assert [m["model"] for m in evs[0]["models"]] == ["A", "B"]
        assert types[-1] == "hall_done"
        # 阶段一（2 start + 2 done）必须先于阶段二（review_start）
        first_review = types.index("hall_review_start")
        last_answer = max(i for i, t in enumerate(types)
                          if t in ("hall_answer_start", "hall_answer_done"))
        assert last_answer < first_review
        assert types.count("hall_answer_start") == 2
        assert types.count("hall_answer_done") == 2
        assert types.count("hall_review_start") == 2
        assert types.count("hall_score") == 2
        assert "hall_review_error" not in types
        # 聚合：A=(0.5·8+1·4)/1.5=5.33 low；B=(1·9+0.5·6)/1.5=8.0 high → best=2
        # （活事件流里 index 是 int 键；经 SSE 的 JSON 序列化后前端才拿到字符串键）
        agg_ev = evs[types.index("hall_aggregate")]
        agg = agg_ev["aggregate"]
        assert agg[1]["final"] == 5.33 and agg[1]["band"] == "low"
        assert agg[2]["final"] == 8.0 and agg[2]["band"] == "high"
        assert agg_ev["best"] == 2
        assert [a["model"] for a in agg_ev["answers"]] == ["A", "B"]

    def test_review_parse_failure_dropped_not_zero(self, monkeypatch):
        _install_mock(monkeypatch,
                      answers={"A": "答 A", "B": "答 B"},
                      reviews={"A": json.dumps({"scores": [{"index": 1, "score": 8},
                                                          {"index": 2, "score": 9}]}),
                               "B": "我没法输出 JSON"})
        evs = list(D.run_hall(_cfg_two(), ["A", "B"], "q"))
        types = [e["type"] for e in evs]
        err = [e for e in evs if e["type"] == "hall_review_error"]
        assert len(err) == 1 and err[0]["model"] == "B"
        # 只剩 A 的票：A=8.0（自评 0.5 权重但无他评）high；B=9.0 high → best=2
        agg = [e for e in evs if e["type"] == "hall_aggregate"][0]["aggregate"]
        assert agg[1]["final"] == 8.0 and agg[1]["n_votes"] == 1
        assert agg[2]["final"] == 9.0

    def test_answer_failure_path(self, monkeypatch):
        _install_mock(monkeypatch,
                      answers={"A": "答 A", "B": "答 B"},
                      reviews={"A": json.dumps({"scores": [{"index": 1, "score": 8},
                                                          {"index": 2, "score": 9}]}),
                               "B": json.dumps({"scores": [{"index": 1, "score": 7},
                                                          {"index": 2, "score": 6}]})},
                      answer_fail=("B",))
        evs = list(D.run_hall(_cfg_two(), ["A", "B"], "q"))
        types = [e["type"] for e in evs]
        assert types.count("hall_answer_done") == 1
        err = [e for e in evs if e["type"] == "hall_answer_error"][0]
        assert err["model"] == "B" and "boom" in err["error"]
        # B 无有效回答但评审照跑；answers 里 B 标 ok=False
        agg_ev = [e for e in evs if e["type"] == "hall_aggregate"][0]
        by = {a["model"]: a for a in agg_ev["answers"]}
        assert by["A"]["ok"] is True and by["B"]["ok"] is False
        # 评审席对失败回答仍按序打分（A 给 B 9、B 给 B 6 自评 0.5）→ B=(9+3)/1.5=8.0
        assert agg_ev["aggregate"][2]["final"] == 8.0

    def test_less_than_two_models_is_error(self):
        evs = list(D.run_hall({"models": [{"id": "A", "enabled": True}]},
                              ["A", "B"], "q"))
        assert len(evs) == 1
        assert evs[0]["type"] == "error" and "至少 2" in evs[0]["text"]

    def test_model_ids_dedup_and_order(self, monkeypatch):
        _install_mock(monkeypatch,
                      answers={"A": "答 A", "B": "答 B"},
                      reviews={"A": json.dumps({"scores": [{"index": 1, "score": 8},
                                                          {"index": 2, "score": 9}]}),
                               "B": json.dumps({"scores": [{"index": 1, "score": 7},
                                                          {"index": 2, "score": 6}]})})
        evs = list(D.run_hall(_cfg_two(), ["B", "A", "B", "X"], "q"))
        assert [m["model"] for m in evs[0]["models"]] == ["B", "A"]

    def test_abort_before_review_phase(self, monkeypatch):
        _install_mock(monkeypatch,
                      answers={"A": "答 A", "B": "答 B"},
                      reviews={})
        # 注意：mock 流**不消费** poll_abort（真实 stream_llm_events 内部才消费），
        # 所以边界检查是 poll 的首次调用——从第一次起就报中止。
        evs = list(D.run_hall(_cfg_two(), ["A", "B"], "q", poll_abort=lambda: True))
        types = [e["type"] for e in evs]
        assert types[-1] == "hall_done"
        assert any(e.get("aborted") for e in evs if e["type"] == "hall_done")
        assert "hall_review_start" not in types


class TestRunAudit:
    def test_contract_and_aggregate(self, monkeypatch):
        _install_mock(monkeypatch,
                      answers={},
                      reviews={"A": json.dumps({"scores": [{"index": 1, "score": 9,
                                                            "issues": ["略浅"],
                                                            "verdict": "可用"}]}),
                               "B": json.dumps({"scores": [{"index": 1, "score": 7}]}), })
        evs = list(D.run_audit(_cfg_two(), ["A", "B"], "问题", "某条回答"))
        types = [e["type"] for e in evs]
        assert evs[0]["type"] == "audit_start"
        assert types[-1] == "audit_done"
        assert types.count("audit_review_start") == 2
        scores = {e["model"]: e for e in evs if e["type"] == "audit_score"}
        assert set(scores) == {"A", "B"}
        assert scores["A"]["score"] == 9.0 and scores["A"]["verdict"] == "可用"
        assert scores["B"]["score"] == 7.0
        # 待审回答 model_id="__answer__" ≠ 任一评审 → 全是 1.0 权重（键为 int）
        agg = [e for e in evs if e["type"] == "audit_aggregate"][0]["aggregate"]
        assert agg[1]["final"] == 8.0 and agg[1]["band"] == "high"
        assert agg[1]["n_votes"] == 2

    def test_failure_dropped(self, monkeypatch):
        _install_mock(monkeypatch,
                      answers={},
                      reviews={"A": json.dumps({"scores": [{"index": 1, "score": 9}]}),
                               "B": "垃圾输出"})
        evs = list(D.run_audit(_cfg_two(), ["A", "B"], "q", "ans"))
        err = [e for e in evs if e["type"] == "audit_review_error"]
        assert len(err) == 1 and err[0]["model"] == "B"
        agg = [e for e in evs if e["type"] == "audit_aggregate"][0]["aggregate"]
        assert agg[1]["final"] == 9.0 and agg[1]["n_votes"] == 1

    def test_index1_not_covered_is_error(self, monkeypatch):
        _install_mock(monkeypatch,
                      answers={},
                      reviews={"A": json.dumps({"scores": [{"index": 2, "score": 5}]}),
                               "B": json.dumps({"scores": [{"index": 1, "score": 7}]}), })
        evs = list(D.run_audit(_cfg_two(), ["A", "B"], "q", "ans"))
        err = {e["model"]: e for e in evs if e["type"] == "audit_review_error"}
        assert set(err) == {"A"} and "index=1" in err["A"]["error"]
        agg = [e for e in evs if e["type"] == "audit_aggregate"][0]["aggregate"]
        assert agg[1]["final"] == 7.0

    def test_less_than_two_models_is_error(self):
        evs = list(D.run_audit({"models": [{"id": "A", "enabled": True}]},
                               ["A"], "q", "ans"))
        assert len(evs) == 1 and evs[0]["type"] == "error"


# ─────────────────────────────────────────────────────────────
# C. 路由层
# ─────────────────────────────────────────────────────────────

class TestRoutes:
    def test_hall_requires_user_text(self, app_client):
        c, _cfg = app_client
        r = c.post("/api/chat/hall", json={"pane_id": "scratch"})
        assert r.status_code == 400
        assert "user_text" in r.get_json()["error"]

    def test_audit_requires_answer_text(self, app_client):
        c, _cfg = app_client
        r = c.post("/api/chat/hall/audit", json={"question": "q"})
        assert r.status_code == 400
        assert "answer_text" in r.get_json()["error"]

    def test_hall_model_ids_roundtrip(self, app_client):
        c, _cfg = app_client
        r = c.post("/api/models", json=[
            {"id": "A", "name": "甲", "base_url": "http://127.0.0.1:9901/v1",
             "api_key": "k", "model": "m-a", "enabled": True, "is_default": True},
            {"id": "B", "name": "乙", "base_url": "http://127.0.0.1:9902/v1",
             "api_key": "k", "model": "m-b", "enabled": True},
        ])
        assert r.status_code == 200 and len(r.get_json()) == 2
        # 保序去重剔无效：B 在前、A 重复一次、X 不存在 → ["B","A"]
        r = c.post("/api/config", json={"hall_model_ids": ["B", "A", "A", "X"]})
        assert r.status_code == 200
        got = c.get("/api/config").get_json()
        assert got["hall"]["model_ids"] == ["B", "A"]
        # 状态摘要同步
        st = c.get("/api/status").get_json()
        assert st["hall_models_count"] == 2

    def test_hall_section_survives_plain_save(self, app_client):
        # DEFAULT_CONFIG 合并防抹段：不带 hall 键的普通保存不得抹掉已有 hall 段
        c, _cfg = app_client
        c.post("/api/models", json=[
            {"id": "A", "name": "甲", "base_url": "http://127.0.0.1:9901/v1",
             "api_key": "k", "model": "m-a", "enabled": True, "is_default": True},
            {"id": "B", "name": "乙", "base_url": "http://127.0.0.1:9902/v1",
             "api_key": "k", "model": "m-b", "enabled": True},
        ])
        assert c.post("/api/config", json={"hall_model_ids": ["A", "B"]}).status_code == 200
        r = c.post("/api/config", json={"user_rules": "随便改点别的"})
        assert r.status_code == 200
        got = c.get("/api/config").get_json()
        assert got["hall"]["model_ids"] == ["A", "B"]

    def test_hall_model_ids_must_be_list(self, app_client):
        c, _cfg = app_client
        r = c.post("/api/config", json={"hall_model_ids": "不是列表"})
        assert r.status_code == 400


# ─────────────────────────────────────────────────────────────
# D. 持久化：SSE 帧 + blocks 落库 + 白名单存活
# ─────────────────────────────────────────────────────────────

class TestSseAndBlocks:
    def _events(self):
        return [
            {"type": "hall_answer_done", "model": "A", "name": "甲", "text": "答 A"},
            {"type": "hall_answer_done", "model": "B", "name": "乙", "text": "答 B"},
            {"type": "hall_answer_error", "model": "X", "name": "丙", "error": "生成失败"},
            {"type": "hall_aggregate",
             "aggregate": {"1": {"final": 8.0, "band": "high", "n_votes": 2, "votes": []},
                           "2": {"final": 6.0, "band": "ok", "n_votes": 2, "votes": []}},
             "best": 1,
             "answers": [{"model": "A", "name": "甲", "ok": True},
                         {"model": "B", "name": "乙", "ok": True}]},
            {"type": "hall_done"},
        ]

    def test_sse_frames_and_blocks_persisted(self, monkeypatch):
        import routes.chat as rc
        from services import conversations as convs

        captured = []
        monkeypatch.setattr(
            convs, "append_message",
            lambda cid, role, content, blocks=None, display=None:
            captured.append((cid, role, content, blocks)))

        frames = list(rc._hall_run_to_sse(iter(self._events()),
                                          conv_id="c1", user_text="问 A"))
        # 每个事件恰好一帧 SSE
        assert len(frames) == 5
        for f in frames:
            assert f.startswith("data: ") and f.endswith("\n\n")
            json.loads(f[6:-2])   # 帧体必须是合法 JSON
        # 落库：user 一条 + agent 一条（agent 带 blocks）
        assert [(cid, role) for cid, role, _c, _b in captured] == [("c1", "user"), ("c1", "agent")]
        assert captured[0][2] == "问 A"
        agent_blocks = captured[1][3]
        assert captured[1][2].startswith("🏛 议事大厅：")
        assert [b["k"] for b in agent_blocks] == \
            ["hall_answer", "hall_answer", "hall_ans_err", "hall_agg", "hall_best"]
        assert agent_blocks[0] == {"k": "hall_answer", "name": "甲", "text": "答 A"}
        assert agent_blocks[-1] == {"k": "hall_best", "n": 1}
        # 聚合 JSON 完整可还原
        agg = json.loads([b for b in agent_blocks if b["k"] == "hall_agg"][0]["text"])
        assert agg["1"]["final"] == 8.0

    def test_clamp_preserves_hall_block_fields(self):
        # 落库走 _clamp_blocks 白名单——前端重放依赖 name/text/n 存活
        from services import conversations as convs
        blocks = [
            {"k": "hall_answer", "name": "甲", "text": "答 A"},
            {"k": "hall_agg", "text": json.dumps({"1": {"final": 8.0}})},
            {"k": "hall_best", "n": 2},
            {"k": "hall_ans_err", "name": "丙", "text": "生成失败"},
        ]
        out = convs._clamp_blocks(blocks)
        assert [b["k"] for b in out] == \
            ["hall_answer", "hall_agg", "hall_best", "hall_ans_err"]
        assert out[0]["name"] == "甲" and out[0]["text"] == "答 A"
        assert out[2]["n"] == 2
        # 白名单外字段照丢（防把大段 HTML 塞进 block）
        assert "evil" not in json.dumps(out, ensure_ascii=False)

    def test_no_conv_no_persist(self, monkeypatch):
        import routes.chat as rc
        from services import conversations as convs
        captured = []
        monkeypatch.setattr(
            convs, "append_message",
            lambda cid, role, content, blocks=None, display=None:
            captured.append((cid, role)))
        frames = list(rc._hall_run_to_sse(iter(self._events()),
                                          conv_id="", user_text=""))
        assert len(frames) == 5 and captured == []
