# -*- coding: utf-8 -*-
"""deliberation.py — 议事大厅（多模型合议 / 打分）引擎（v1.0.801）

一个模型可能分析错，两个也可能错——议事大厅让 **2 个及以上**模型对同一问题
各出一份**纯分析**回答，再由每个模型当一次「评审席」给所有回答打分，最终加权
聚合出每份回答的准确性（合理性）分数与档位。

两种模式：
  · 全程模式 run_hall：pane 级开关。每问 fan-out N 模型并行纯分析（无工具，绝不跑
    N 个 agent 工具循环——防 N 个模型同时抢桌面操控）→ N 次评审席（一次看完 N 份
    回答出结构化打分 JSON）→ 加权聚合。产出 N 份回答并列 + 评分面板 + 最高分高亮，
    **不做二次合成**（谁也不许替用户拍板，只呈现视角与可信度）。成本 = 2N 次调用。
  · 针对模式 run_audit：对某个既有回答，N 模型各审一次（N 次调用）→ 评分 + 问题清单。

安全边界（关键）：大厅**只分析、不碰桌面**。分析/评审调用一律 tools=None——
不跑工具流、不触 CDP、不执行任何本机操作。它是"多视角顾问团"，不是"多智能体执行团"。

评分协议（宽容解析）：评审模型输出 JSON：
    {"scores": [ {"index": 1, "score": 8, "issues": ["..."], "verdict": "..."} , ... ]}
score 0-10（整数或一位小数），index 是回答在并列列表里的 1 起序号。解析失败/缺失的
评审席**剔除不计均值**（绝不当 0 分算，否则一个抽风的模型会把全场拖下水）。

聚合规则（防自恋偏差）：评审给自己那席的打分权重 0.5，评别人时权重 1.0。
    final = Σ(w_i · s_i) / Σ(w_i)
档位：final ≥ 8 高可信；6 ≤ final < 8 基本可信；final < 6 建议重问。
"""
import json
import re
import queue
import threading
from typing import Optional

from core.logging import log_event

# ---------- 提示词 ----------

ANALYSIS_SYSTEM = (
    "你是一场「议事大厅」合议中的一名独立顾问。下面会给你一段对话上下文和一个问题。\n"
    "请**只凭你自身的推理**给出你的一份独立分析回答：\n"
    "1. 直接、完整地回答用户的问题；\n"
    "2. 给出关键依据或推理链（分点）；\n"
    "3. 若问题有歧义/缺信息，先点明你做了哪些假设；\n"
    "4. 用简体中文，结构清晰（可用小标题/列表）。\n"
    "注意：这是纯分析，不执行任何操作、不联网、不动任何文件/页面。只输出回答本身。"
)

REVIEW_SYSTEM = (
    "你是一场「议事大厅」合议中的评审席。给你同一个问题和 N 份来自不同顾问的回答（按序号 1..N）。\n"
    "请你以**公正、挑剔**的评审身份，对**每一份**回答打分，指出它的问题。\n"
    "打分标准（0-10 分）：\n"
    "  · 准确性：事实/推理是否正确、有没有硬伤；\n"
    "  · 完整性：是否覆盖了问题要点、是否遗漏关键分支；\n"
    "  · 合理性：依据是否站得住、假设是否说明；\n"
    "  · 可用性：用户拿到能否直接采用。\n"
    "对每份回答给出 0-10 的整数或一位小数分，并列出它的具体问题（issues，没有就空数组）与一句话结论（verdict）。\n"
    "**只输出一个 JSON 对象**，不要 markdown 代码块、不要任何解释文字，格式：\n"
    '{"scores":[{"index":1,"score":8,"issues":["..."],"verdict":"..."}, ...]}\n'
    "index 必须覆盖 1 到 N 的每一个序号。"
)


def _clamp_score(v):
    """把任意评审给的分数收进 [0,10]；收不进来返回 None。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return max(0.0, min(10.0, f))


def parse_review_json(raw):
    """宽容解析评审模型输出 → {index:int -> {"score":float, "issues":[str], "verdict":str}} 或 None。

    宽容策略（逐级降级）：
      1) 直接 json.loads；
      2) 剥 ```json … ``` 围栏后 loads；
      3) 用括号配平抓出第一个完整 {...} 块再 loads；
      4) 接受 scores 为 list（[{index,score,issues,verdict}]）或 dict（{"1": {...}}）。
    任何一步失败都返回 None（由调用方剔除该评审席，不当 0 分算）。
    """
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    obj = None
    # 1) 直接
    try:
        obj = json.loads(text)
    except Exception:  # noqa: BLE001
        # 2) 代码块围栏
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        candidate = m.group(1) if m else None
        if candidate is None:
            # 3) 括号配平抓第一个 {...}
            candidate = _first_json_object(text)
        if candidate is not None:
            try:
                obj = json.loads(candidate)
            except Exception:  # noqa: BLE001
                obj = None
    if not isinstance(obj, dict):
        return None
    scores = obj.get("scores")
    if scores is None:
        # 有的模型会把打分直接铺在顶层：{"1": {...}} 或 {"index":...}
        if any(str(k).isdigit() for k in obj.keys()):
            scores = obj
        else:
            return None
    out = {}
    if isinstance(scores, dict):
        items = scores.items()
        for k, v in items:
            idx = _to_index(k, v)
            if idx is None:
                continue
            entry = _norm_score_entry(v)
            if entry is not None:      # 解析不出分数的条目剔除（不当 0 分算）
                out[idx] = entry
    elif isinstance(scores, list):
        for v in scores:
            if isinstance(v, dict):
                idx = _to_index(None, v)
                if idx is None:
                    continue
                entry = _norm_score_entry(v)
                if entry is not None:
                    out[idx] = entry
    return out or None


def _first_json_object(text):
    """括号配平抓第一个完整 {...}（考虑字符串内转义）。抓不到返回 None。"""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
    return None


def _to_index(key_hint, entry):
    idx = entry.get("index", entry.get("i", entry.get("n")))
    if idx is None and key_hint is not None:
        idx = key_hint
    try:
        return int(idx)
    except (TypeError, ValueError):
        return None


def _norm_score_entry(v):
    score = _clamp_score(v.get("score", v.get("s")))
    if score is None:
        return None
    issues = v.get("issues") or []
    if isinstance(issues, str):
        issues = [issues]
    issues = [str(x)[:200] for x in issues][:10]
    verdict = str(v.get("verdict") or v.get("v") or "")[:300]
    return {"score": score, "issues": issues, "verdict": verdict}


SELF_WEIGHT = 0.5      # 评审给自己那席的权重（防自恋偏差）
OTHER_WEIGHT = 1.0
BAND_HIGH = 8.0        # ≥8 高可信
BAND_OK = 6.0          # 6-7.9 基本可信；<6 建议重问


def aggregate_scores(answers, reviews):
    """加权聚合。
    answers: [{model_id, name, ok, text}]（顺序即 index 1..N）
    reviews: {reviewer_model_id: {index:int -> {"score","issues","verdict"}}}
              —— 只含解析成功的评审席（失败者已被 run_* 剔除，这里不再判 None）。
    返回 {index(int 1..N): {"final":float, "band":str, "n_votes":int,
                            "votes":[{"reviewer","score","weight"}...]}}；
    没有任何有效投票的回答 final=None / band="no_score"。
    """
    result = {}
    for i, ans in enumerate(answers, start=1):
        votes = []
        for rid, table in reviews.items():
            if not isinstance(table, dict):
                continue
            entry = table.get(i)
            if not entry:
                continue
            s = entry.get("score")
            if s is None:
                continue
            w = SELF_WEIGHT if ans.get("model_id") == rid else OTHER_WEIGHT
            votes.append({"reviewer": rid, "score": s, "weight": w})
        if not votes:
            result[i] = {"final": None, "band": "no_score", "n_votes": 0, "votes": []}
            continue
        num = sum(v["weight"] * v["score"] for v in votes)
        den = sum(v["weight"] for v in votes)
        final = round(num / den, 2) if den else None
        result[i] = {"final": final, "band": band_of(final),
                     "n_votes": len(votes), "votes": votes}
    return result


def band_of(final):
    if final is None:
        return "no_score"
    if final >= BAND_HIGH:
        return "high"
    if final >= BAND_OK:
        return "ok"
    return "low"


def best_index(agg):
    """最高分的 1 起 index；并列取先出现的；无有效分返回 None。"""
    best_i, best_v = None, None
    for i in sorted(agg.keys()):
        f = (agg.get(i) or {}).get("final")
        if f is None:
            continue
        if best_v is None or f > best_v:
            best_i, best_v = i, f
    return best_i


# ---------- 模型解析 ----------

def hall_models(cfg, model_ids):
    """把用户勾选的 model_ids 解析成启用中的模型 dict 列表（保序、去重、剔除无效）。
    少于 2 个时返回实际解析到的列表（调用方自行判 400）。

    两条剔除规则（v1.0.801 测试抓出的死锁根因）：
      · 解析结果必须**就是**请求的模型——resolve_model 对未命中的 id 会静默回落
        默认模型，大厅里"勾了个不存在的 id 变成默认模型"是错的，一律剔除；
      · 按解析后的模型 id 去重——同模型占两席会让评审阶段 reviewed 集合
        （按 mid 去重）永远数不满 → rq.get() 死等。
    """
    from llm_client import resolve_model
    seen, seen_resolved, out = set(), set(), []
    for mid in (model_ids or []):
        if not mid or mid in seen:
            continue
        seen.add(mid)
        m = resolve_model(cfg, mid)
        if not m:
            continue
        rid = _mid(m)
        if rid != mid:        # 未命中回落默认 → 剔除（大厅只认显式勾选的模型）
            continue
        if rid in seen_resolved:
            continue
        seen_resolved.add(rid)
        out.append(m)
    return out


# ---------- 纯分析流（一个模型一次，无工具） ----------

def _stream_collect(model, messages, poll_abort):
    """跑一次无工具流式调用，累积全文。返回 (full_text, ok, err)。
    内部处理 stream_llm_events 的 token/reasoning/error/done 契约。"""
    from llm_client import stream_llm_events, is_stream_interrupt
    buf = []
    ok, err = True, None
    try:
        for ev in stream_llm_events(model, messages, tools=None, poll_abort=poll_abort):
            kind = ev[0]
            if kind == "token":
                buf.append(ev[1])
            elif kind == "error":
                code = ev[2] if len(ev) > 2 else None
                if code == "aborted":
                    return "".join(buf), False, "aborted"
                if is_stream_interrupt(code, ev[1] if len(ev) > 1 else ""):
                    continue  # 瞬态断流：自动重试中，继续消费
                ok, err = False, str(ev[1])
                break
            elif kind == "done":
                break
    except Exception as e:  # noqa: BLE001
        ok, err = False, str(e) or type(e).__name__
    return "".join(buf), ok, err


def _answer_worker(q, mid, model, messages, poll_abort):
    """线程：跑一个模型的纯分析，把 start/token/done 事件塞进共享队列。"""
    name = model.get("name") or model.get("model") or mid
    q.put(("answer_start", mid, {"model": mid, "name": name}))
    full, ok, err = _stream_collect(model, messages, poll_abort)
    if ok:
        q.put(("answer_done", mid, {"model": mid, "name": name, "text": full}))
    else:
        q.put(("answer_error", mid, {"model": mid, "name": name,
                                     "error": "已停止（用户中断）" if err == "aborted" else (err or "生成失败")}))


def _build_analysis_messages(user_text, history_msgs):
    msgs = [{"role": "system", "content": ANALYSIS_SYSTEM}]
    for m in (history_msgs or []):
        role = m.get("role")
        content = m.get("content")
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": str(content)[:1200]})
    msgs.append({"role": "user", "content": str(user_text or "")[:4000]})
    return msgs


def _build_review_messages(question, answers):
    """answers: [{model_id,name,ok,text}]。拼评审提示词（含 N 份回答，按 1..N 编号）。"""
    parts = ["以下是 %d 份回答（按序号 1..%d）：" % (len(answers), len(answers)), ""]
    for i, a in enumerate(answers, start=1):
        if a.get("ok") and a.get("text"):
            body = a["text"][:2500]
        else:
            body = "（该顾问本轮未产出有效回答，请给低分并指出缺失）"
        parts.append("【回答 %d · %s】\n%s\n" % (i, a.get("name") or a.get("model_id"), body))
    parts.append("")
    parts.append("用户问题：" + str(question or "")[:1500])
    parts.append("请按评审规则对每份回答打分，只输出 JSON。")
    return [{"role": "system", "content": REVIEW_SYSTEM},
            {"role": "user", "content": "\n".join(parts)}]


def run_hall(cfg, model_ids, user_text, history_msgs=None, poll_abort=None):
    """全程模式生成器。yield 事件 dict（route 负责序列化成 SSE）：
      hall_start {models:[{model,name}]}
      hall_answer_start {model,name}
      hall_answer_done {model,name,text}
      hall_answer_error {model,name,error}
      hall_review_start {model}
      hall_score {model, scores:{index:{score,issues,verdict}}}   # 仅解析成功
      hall_review_error {model,error}                              # 解析失败→剔除
      hall_aggregate {aggregate:{...}, best:int|None, answers:[{model,name,ok}]}
      hall_done {}
    """
    models = hall_models(cfg, model_ids)
    if len(models) < 2:
        yield {"type": "error",
               "text": "议事大厅需要至少 2 个有效模型（当前解析到 %d 个）。请在设置→议事大厅勾选 2 个及以上已启用模型。" % len(models)}
        return
    yield {"type": "hall_start",
           "models": [{"model": _mid(m), "name": _name(m)} for m in models]}
    analysis_msgs = _build_analysis_messages(user_text, history_msgs)

    # ---- 阶段一：N 份纯分析并行 ----
    q = queue.Queue()
    threads = []
    for m in models:
        t = threading.Thread(target=_answer_worker,
                             args=(q, _mid(m), m, analysis_msgs, poll_abort), daemon=True)
        t.start()
        threads.append(t)
    answers = []          # 顺序 = models 顺序（index 1..N）
    # 每个 worker 恒推 2 个事件（start + done/error）；按「收集到 N 个结果」终止，
    # 不数固定次数（start/done 交错到达，固定次数会漏事件 / 错位）。
    while len(answers) < len(models):
        kind, mid, payload = q.get()
        if kind == "answer_start":
            yield {"type": "hall_answer_start", "model": mid, "name": payload.get("name")}
        elif kind == "answer_done":
            answers.append({"model_id": mid, "name": payload.get("name"),
                             "ok": True, "text": payload.get("text", "")})
            yield {"type": "hall_answer_done", "model": mid, "name": payload.get("name"),
                   "text": payload.get("text", "")}
        elif kind == "answer_error":
            answers.append({"model_id": mid, "name": payload.get("name"),
                             "ok": False, "text": ""})
            yield {"type": "hall_answer_error", "model": mid, "name": payload.get("name"),
                   "error": payload.get("error")}
    for t in threads:
        t.join()
    # 兜底：线程顺序与 models 不一致时用模型 id 对齐（answers 按 mid 重排到 models 顺序）
    by_id = {a["model_id"]: a for a in answers}
    answers = [by_id.get(_mid(m), {"model_id": _mid(m), "name": _name(m), "ok": False, "text": ""})
               for m in models]

    if poll_abort and poll_abort():
        yield {"type": "hall_done", "aborted": True}
        return

    # ---- 阶段二：N 次评审席并行（每个模型审全部回答）----
    reviews = {}
    reviewed = set()
    rq = queue.Queue()
    threads = []
    review_msgs = _build_review_messages(user_text, answers)
    for m in models:
        t = threading.Thread(target=_review_worker,
                             args=(rq, _mid(m), m, review_msgs, poll_abort), daemon=True)
        t.start()
        threads.append(t)
    while len(reviewed) < len(models):
        kind, mid, payload = rq.get()
        if kind == "review_start":
            yield {"type": "hall_review_start", "model": mid}
        elif kind == "review_done":
            reviews[mid] = payload["scores"]
            reviewed.add(mid)
            yield {"type": "hall_score", "model": mid, "scores": payload["scores"]}
        elif kind == "review_error":
            reviewed.add(mid)
            yield {"type": "hall_review_error", "model": mid, "error": payload.get("error")}
    for t in threads:
        t.join()

    # ---- 阶段三：加权聚合 ----
    agg = aggregate_scores(answers, reviews)
    best = best_index(agg)
    yield {"type": "hall_aggregate", "aggregate": agg, "best": best,
           "answers": [{"model": a["model_id"], "name": a.get("name"), "ok": a.get("ok")}
                        for a in answers]}
    yield {"type": "hall_done"}
    log_event("[hall] 全程合议完成：%d 模型 / 评审席 %d 席 / 最高分序号 %s"
              % (len(models), len(reviews), best))


def _review_worker(q, mid, model, messages, poll_abort):
    q.put(("review_start", mid, {}))
    raw, ok, err = _stream_collect(model, messages, poll_abort)
    if not ok:
        q.put(("review_error", mid, {"error": "已停止（用户中断）" if err == "aborted" else (err or "评审失败")}))
        return
    parsed = parse_review_json(raw)
    if parsed is None:
        q.put(("review_error", mid, {"error": "评审输出无法解析为打分 JSON（已剔除，不计均值）"}))
        return
    q.put(("review_done", mid, {"scores": parsed}))


def run_audit(cfg, model_ids, question, answer_text, poll_abort=None):
    """针对模式生成器：对某个既有回答，N 模型各审一次。
      audit_start {models:[...]}
      audit_review_start {model}
      audit_score {model, score, issues, verdict}     # 单份回答的评审（每模型一条）
      audit_review_error {model, error}
      audit_aggregate {aggregate:{...}}              # 复用 aggregate_scores 的口径
      audit_done {}
    这里每个评审模型只给"这一份回答"打分，index 恒为 1。
    """
    models = hall_models(cfg, model_ids)
    if len(models) < 2:
        yield {"type": "error",
               "text": "议事大厅需要至少 2 个有效模型（当前解析到 %d 个）。" % len(models)}
        return
    yield {"type": "audit_start",
           "models": [{"model": _mid(m), "name": _name(m)} for m in models]}
    fake_answers = [{"model_id": "__answer__", "name": "待审回答", "ok": True,
                    "text": str(answer_text or "")[:3000]}]
    review_msgs = _build_review_messages(question, fake_answers)
    reviews = {}
    reviewed = set()
    rq = queue.Queue()
    threads = []
    for m in models:
        t = threading.Thread(target=_review_worker,
                             args=(rq, _mid(m), m, review_msgs, poll_abort), daemon=True)
        t.start()
        threads.append(t)
    while len(reviewed) < len(models):
        kind, mid, payload = rq.get()
        if kind == "review_start":
            yield {"type": "audit_review_start", "model": mid}
        elif kind == "review_done":
            reviewed.add(mid)
            entry = (payload.get("scores") or {}).get(1)
            reviews[mid] = payload.get("scores") or {}
            if entry:
                yield {"type": "audit_score", "model": mid,
                       "score": entry.get("score"), "issues": entry.get("issues"),
                       "verdict": entry.get("verdict")}
            else:
                yield {"type": "audit_review_error", "model": mid,
                       "error": "未覆盖 index=1（已剔除）"}
        elif kind == "review_error":
            reviewed.add(mid)
            yield {"type": "audit_review_error", "model": mid, "error": payload.get("error")}
    for t in threads:
        t.join()
    agg = aggregate_scores(fake_answers, reviews)
    yield {"type": "audit_aggregate", "aggregate": agg}
    yield {"type": "audit_done"}
    log_event("[hall] 针对审计完成：%d 模型 / 有效评审 %d 席" % (len(models), len(reviews)))


def _mid(model):
    return model.get("id") or model.get("model") or ""


def _name(model):
    return model.get("name") or model.get("model") or ""
