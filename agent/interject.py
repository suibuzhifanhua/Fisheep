# -*- coding: utf-8 -*-
"""agent.interject — 生成中的「插队」消息（v1.0.804）

用户原话：
    「软件正在回答生成中的时候再打字可以进行插队或者排队：插队是马上发给模型
      （期间模型不中断），排队是这轮任务做完就安排排队的对话进行」

两种语义的落点完全不同：
  · **排队**（queue）纯前端：本轮 SSE 收尾后自动把下一条发出去，后端无感。
  · **插队**（interject）必须落到**正在跑的那一轮 agent 循环里**——不能停掉当前
    生成再发新请求（那会丢进度、断点被清、且同 pane 在飞互斥直接 409）。

所以这里只是一个「待投喂信箱」：前端 POST /api/chat/interject 把文本投进来，
agent_loop 在**每轮开头**（上一轮工具结果已落进 loop_msgs、下一次 LLM 请求还没发）
把信箱里的消息按序 append 成 user 消息——模型下一轮就看见了，当前这一轮不中断。

为什么在轮首而不是立即：LLM 请求已经在飞时无法往同一个请求里塞消息；轮首是
唯一"上一轮已闭合、下一轮尚未开始"的稳定插入点。工具调用密集的任务里轮间隔通常
是秒级，用户感受就是"它做完手上这一步就看到了"。

清理口径：任务正常收尾/用户停止/开新对话时清空——插队消息属于"这一轮任务"的
临时插话，绝不能漏进下一条任务的上下文（那会变成一句没有来由的用户指令）。
"""
import threading

from core.logging import log_event

_lock = threading.Lock()
_pending = {}          # pane_id -> [text, ...]
MAX_PENDING = 20       # 单个会话最多囤 20 条，防前端异常刷屏撑爆上下文
MAX_TEXT_CHARS = 4000  # 单条上限：插队是"补一句"，不是"再发一篇需求"


def push(pane_id, text):
    """投一条插队消息。返回 (ok, 说明)。空文本/超长/无 pane 一律拒绝。"""
    if not pane_id:
        return False, "缺少 pane_id"
    t = str(text or "").strip()
    if not t:
        return False, "内容为空"
    if len(t) > MAX_TEXT_CHARS:
        t = t[:MAX_TEXT_CHARS]
    with _lock:
        box = _pending.setdefault(str(pane_id), [])
        if len(box) >= MAX_PENDING:
            return False, "插队消息过多，请等模型处理完当前几条"
        box.append(t)
        n = len(box)
    log_event(f"[interject] 收到插队消息（pane={pane_id}，待投喂 {n} 条）")
    return True, ""


def drain(pane_id):
    """取走该会话全部待投喂消息（按投递顺序）。无 pane 返回空列表。"""
    if not pane_id:
        return []
    with _lock:
        return _pending.pop(str(pane_id), []) or []


def drop(pane_id):
    """任务结束/用户停止/开新对话时清空，避免漏进下一条任务。"""
    if not pane_id:
        return
    with _lock:
        _pending.pop(str(pane_id), None)


def pending_count(pane_id):
    """还有几条没投喂（前端提示/排障用）。"""
    if not pane_id:
        return 0
    with _lock:
        return len(_pending.get(str(pane_id)) or [])
