# -*- coding: utf-8 -*-
"""agent.auto_continue — 长任务「自动继续」（v1.0.804）

用户报障（原话）：
    「现在稍微长任务会要用户自行点继续，优化一下：只要模型没有进入幻觉循环就
      自动继续任务，对上下文进行合理压缩以换取更长的对话」

原先的三条停住路径里，有两条**根本不需要用户在场**：
  · 无限模式的软预算收尾超时（loop.py `unlimited and tail_started` 分支）
  · 主预算 + 收尾段都耗尽（_finalize_final 的 `current_round >= total_rounds`）
两者都发 `need_continue stop_reason=budget` 然后停下等人点「继续」。而断点已经
存好、上下文也已经压缩过——**继续就是同一件事再来一轮**，让用户点一下纯属折腾。

而另外三条是**真需要人**的，一条都不能自动续：
  · approval_request / ask_user（要人做决定）
  · skill_request / import_skill_source（要人授权装东西）
  · blocked（judge 判定目标受阻——继续只会再撞同一堵墙）
所以本模块的闸门是「白名单」：**只认 stop_reason=budget**，别的一律放行给人。

「幻觉循环」边界（用户明确要求）：只要本轮出现过熔断判定（`error` 事件
stop_reason=blocked，即 LoopGuard 的 kill），就**绝不**自动续跑——那正是
"模型在原地打转"的机器可判形态。continue 次数也有上限，兜住"每轮都换花样
但实质没进展"这种熔断抓不到的空转。

设计要点：
  · 本模块只做**编排**，不碰 loop 内部状态——每轮重新构造 agent_loop 生成器，
    上下文/断点/预算全部由 agent_loop 自己的断点恢复路径接管（与用户点「继续」
    完全同一条路径，没有第二套语义）。
  · 每次续跑前向 SSE 插一条 sys 提示（不计入正文），让用户看得见"它自己接着跑了"。
  · 前端另有开关（设置 → 界面偏好），关掉后 routes/chat.py 不套这层壳。
"""
import json

from core.logging import log_event
from .session import _is_aborted, _set_abort, chat_states
from .team import _parse_sse_event

# 单次任务最多自动续跑几段。取 8：每段已经是「预算量级」的工作（默认 40 万 token /
# 120 分钟），8 段足够覆盖真实长任务（批量审核百来项、多轮考试），又不至于让一个
# 走偏的任务在无人看管时烧一整晚。
AUTO_CONTINUE_MAX = 8


def _sys_notice(text):
    """系统提示走 sys=1 的 token 事件——前端按系统条渲染，不计入 AI 正文/不落库回灌。"""
    return "data: " + json.dumps(
        {"type": "token", "text": text, "sys": 1}, ensure_ascii=False) + "\n\n"


def should_auto_continue(ev, *, saw_loop_kill, rounds_done, aborted, has_breakpoint):
    """判定这条 need_continue 该不该自动续跑。返回 (bool, 原因文本)。

    纯函数（便于行为断言）：所有输入都是显式参数，不读全局。
    """
    if not isinstance(ev, dict) or ev.get("type") != "need_continue":
        return False, "不是 need_continue"
    if aborted:
        return False, "用户已停止"
    if saw_loop_kill:
        return False, "本轮已判定死循环/受阻（幻觉循环），交回用户"
    reason = str(ev.get("stop_reason") or "").strip()
    if reason != "budget":
        # 审批/提问/装技能/目标受阻 —— 都要人，绝不自动续
        return False, f"停止原因 {reason or '交互式'} 需要用户处理"
    if not has_breakpoint:
        return False, "没有可恢复的断点"
    if rounds_done >= AUTO_CONTINUE_MAX:
        return False, f"已达自动续跑上限（{AUTO_CONTINUE_MAX} 段）"
    return True, ""


def auto_continue_chain(gen_factory, *, pane_id, on_resume=None):
    """包住 agent_loop 生成器：need_continue(budget) → 自动再开一段。

    gen_factory：无参可调用，返回**新的** agent_loop 生成器（由调用方捕获 cfg /
    pane / 模型等参数，本模块不关心）。必须是工厂而不是现成生成器——每段都要新的。
    on_resume：可选回调 (round_no) → None，供调用方记日志/埋点。

    产出与内层完全一致的 SSE 字节流，只在续跑前多插一条 sys 提示。
    """
    rounds = 0
    gen = gen_factory()
    while True:
        saw_loop_kill = False
        need_ev = None
        # 【本段终止事件必须扣住，不能边读边发】need_continue / done 一旦流到前端，
        # 前端就当场收摊：need_continue 让它提前 return（runStream 的 earlyRet），
        # done 让它把 chip 判成"已完成"（进而触发排队消息）。可后端这时还要接着跑
        # 下一段——前端不再读 socket，30s 后触发背压看门狗把任务判"客户端失联"中止，
        # 自动续跑等于白续。所以先攒着，等本段结束、判完要不要续，再决定放不放。
        held = []
        for item in gen:
            ev = _parse_sse_event(item)
            if not isinstance(ev, dict):
                yield item
                continue
            if ev.get("type") == "error" and str(ev.get("stop_reason") or "") == "blocked":
                saw_loop_kill = True
            if ev.get("type") in ("need_continue", "done"):
                held.append((item, ev))
                if ev.get("type") == "need_continue":
                    need_ev = ev
                continue
            yield item
        if need_ev is None:
            for it, _e in held:
                yield it
            return
        ok, why = should_auto_continue(
            need_ev, saw_loop_kill=saw_loop_kill, rounds_done=rounds,
            aborted=_is_aborted(pane_id), has_breakpoint=(pane_id in chat_states))
        if not ok:
            log_event(f"[auto_continue] 不续跑：{why} pane={pane_id}")
            for it, _e in held:      # 交回用户 → 本段的 need_continue/done 原样放行
                yield it
            return
        # 要续跑 → 本段的 need_continue/done **丢弃**（它们会让前端当场收摊），
        # 由下面这条 sys 提示代替，前端据此知道"它在自己接着跑"。
        rounds += 1
        log_event(f"[auto_continue] 预算触顶 → 自动续跑第 {rounds} 段 pane={pane_id}")
        yield _sys_notice(
            f"\n\n---\n\n[自动继续 {rounds}/{AUTO_CONTINUE_MAX}] 上一段到达资源预算，"
            "上下文已压缩、进度已存断点，现在自动接着往下做（无需点「继续」）。")
        if on_resume:
            try:
                on_resume(rounds)
            except Exception as e:  # noqa: BLE001
                log_event(f"[auto_continue] on_resume 回调异常（忽略）：{e}")
        # 【必须复位 abort】内层 agent_loop 收尾时若因某种原因置了 abort（或上一段被
        # 别的路径标记过），新一段一进循环就会被 _stop_requested() 判停——自动续跑
        # 会"续了个寂寞"。这与 /chat/continue 恢复前 _set_abort(pane_id, False) 同源。
        _set_abort(pane_id, False)
        gen = gen_factory()
