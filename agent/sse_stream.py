"""agent.sse_stream — SSE 包装器（GeneratorExit 清理 + 心跳防断流，P1-3/P2-5）。
逐字自 backend.py 迁出（T04）；_HEARTBEAT 提为模块常量（值不变）。
契约：空闲超阈值时 yield 注释行 ": keepalive\n\n"（前端忽略注释行）。

v1.0.755（评审 P1-4）：新增 run_id 旁路轨迹。普通 Thread 不继承 contextvars，
故泵线程改用 copy_context().run 启动；每条 data 事件在透传前录一条摘要到
产物库/runs/<run_id>.jsonl。录制是 fail-open 旁路，主链路行为零变化。
v1.0.755：泵函数拆到模块级 `_pump_events`——巨型函数棘轮（>100 行）只许下降，
把闭包搬出去后 `_sse_stream` 回到 ~70 行，不抬基线。
"""

import time
import queue as _q
import threading as _th
import contextvars as _ctx

from .session import (_set_abort, drop_chat_state,
                     is_current_run, release_run_slot,
                     mark_run_terminated)
from .interject import drop as interject_drop   # v1.0.804：本轮收尾清空插队信箱
from .team import _parse_sse_event   # v1.0.804：收尾清页前判「本链是否停在待用户处理」
from core import run_trace as _rt
from core.logging import log_event

_HEARTBEAT = 8.0          # 空闲超过 8s 发一次心跳（远小于 WebView2 ~30s 断连阈值）
# v1.0.646：背压兜底。队列满 = 主线程卡在 socket 写（客户端不读）或消费极慢，
# 此时泵线程会一直 10ms 空转重试，任务就这样"看似在跑、实际永久停摆"——
# 既占着 LLM/tool，也没有任何报错（界面只剩转圈）。超过本阈值判定客户端已失联，
# 主动中止任务（置 abort + 清断点 + 发 error 事件），把"卡死"变成"可感知的失败"。
_STALL_TIMEOUT = 30.0
_STOP, _ERR = object(), object()


def _finish_chain(paused):
    """整条任务链正常走完时的收尾动作（v1.0.804）。

    用户报障："操作企微打开的网页，操作完不会关闭，开一堆网页"。
    放在 SSE 收口而不是 agent_loop 收尾——自动续跑下每段都会走一遍 loop 收尾，
    在那里关页会抽走下一段要用的页；而本函数只在整个链（含 auto_continue 各段）
    结束时被调一次。断连/中止走 GeneratorExit 分支，不清理（用户点「继续」还要用）。
    paused=True（本链停在 need_continue）时同样不清——那时任务没做完。
    判据全在 bridge.close_agent_pages（只认 note_agent_open 登记的 target_id）。
    """
    if paused:
        log_event("[sse] 本链停在待用户处理（need_continue），保留已开页面供「继续」使用")
        return
    _close_agent_pages()


def _is_need_continue(item):
    """这条 SSE 字节串是不是 need_continue 事件（收尾清页的判据之一，故独立可测）。"""
    try:
        if not isinstance(item, str) or '"need_continue"' not in item:
            return False
        return _parse_sse_event(item).get("type") == "need_continue"
    except Exception:  # noqa: BLE001
        return False


def _close_agent_pages():
    """v1.0.804：任务链正常收尾 → 关掉本软件自己开过的企微标签页（用户实报"开一堆网页"）。

    fail-open：任何异常只留痕，绝不影响任务收尾（清理是附加收益，不是交付条件）。
    """
    try:
        from bridge import targets as _bt   # 直连定义处：bridge 聚合壳不再为新名加转发
        _r = _bt.close_agent_pages()
        if _r.get("closed"):
            log_event(f"[sse] 收尾关闭本软件开页 {_r['closed']} 个（跳过 {_r.get('skipped', 0)}）")
    except Exception as e:  # noqa: BLE001
        log_event(f"[sse] 收尾关页失败（忽略，不影响任务）：{type(e).__name__}: {e}")


def _pump_events(gen, q, stop, err_holder):
    """后台泵线程主体：把 gen 的事件塞进有界队列，背压超时判定客户端失联。

    由 `_sse_stream` 用 `copy_context().run(...)` 在新线程进入，以便继承主线程的
    run_id（普通 Thread 不继承 contextvars，工具/日志轨迹会全部串不上）。
    """
    try:
        for item in gen:
            if stop.is_set():
                return
            t0 = time.monotonic()
            while True:
                try:
                    q.put_nowait(item)
                    break
                except _q.Full:
                    if stop.is_set():
                        return
                    if time.monotonic() - t0 > _STALL_TIMEOUT:
                        # 客户端长时间不消费：不等了，把任务判死（见 _STALL_TIMEOUT 注释）
                        err_holder["exc"] = RuntimeError(
                            f"SSE 背压超时：{_STALL_TIMEOUT:.0f}s 内客户端未消费任何事件，判定已失联")
                        # v1.0.800（P1-7）：判死即「断点将清」路径——先标 error 再放 gen：
                        # 下方 return 会释放 gen（其 GeneratorExit 处理器按此标选落库文案，
                        # 断点已被 _ERR 路径清掉，不许再承诺「可点「继续」」）。
                        mark_run_terminated(_rt.current_run_id(), "error")
                        try:
                            q.put(_ERR, timeout=1.0)
                        except _q.Full:
                            try:
                                q.get_nowait()      # 挤掉一条最老的渲染事件也要把错误送出去
                                q.put_nowait(_ERR)
                            except Exception:  # noqa: BLE001
                                pass
                        return
                    time.sleep(0.01)
        try:
            # v1.0.652（审计 P2-7）：收尾 put 加超时——客户端早退+队列积压时
            # 无超时 put 永久阻塞泵线程（daemon 泄漏且持有 gen 引用）。
            q.put(_STOP, timeout=1.0)
        except Exception:  # noqa: BLE001
            pass
    except GeneratorExit:
        pass  # 生成器自身被关闭，静默退出即可
    except Exception as e:  # noqa: BLE001
        err_holder["exc"] = e
        try:
            q.put_nowait(_ERR)
        except _q.Full:
            pass  # silent-ok: 队列满时 _ERR 已由主路径投递，丢弃这条不会吞掉错误


def _sse_stream(gen, pane_id=None, run_id=None):
    """包装 SSE 生成器（心跳防断流 + 断线清理 + run_id 轨迹旁路）：
    - 客户端断开（GeneratorExit）→ 置 abort 防后端空耗，但**保留断点**
      （v1.0.800 P0-1：断连/看门狗重载是非主动中断，清断点会让无人值守长任务
      不可恢复——重载后用户点「继续」从断点恢复；仅用户主动停走 /chat/abort
      显式清断点，见 routes/chat.py）；
    - 生成异常 → 同样清理（断点状态不可信）并补发一条干净的 error 事件；
    - 正常走完（含到达轮次上限已存断点）→ 不清理，保留「继续」能力；
    - 空闲超 _HEARTBEAT 发 `: keepalive` 注释行，防 WebView2 ~30s 断流；
    - run_id 在本生成器生命周期内绑定，退出时复位，避免线程池复用串号。
    """
    _tok = _rt.bind(run_id) if run_id else None
    # v1.0.756（评审 P1-4）：细粒度埋点全部在 SSE 单收口完成，不动业务链路
    _t0 = time.monotonic()
    _n_events = 0
    _failed = False
    # v1.0.804：本链是否以「等用户处理」收尾（need_continue：轮次预算触顶/待审批/
    # 待回答/待授权）。这类收尾**任务没做完**，用户点「继续」还要接着用当前那些页面，
    # 所以收尾清页必须跳过——否则"关页"正好抽走用户下一步要操作的窗口。
    _paused = False
    _rt.record("run_start", run_id=run_id, pane_id=pane_id,
               started_at=round(time.time(), 3))
    q = _q.Queue(maxsize=64)
    stop = _th.Event()
    err_holder = {"exc": None}
    _pump_ctx = _ctx.copy_context()
    _th.Thread(target=_pump_ctx.run,
               args=(_pump_events, gen, q, stop, err_holder), daemon=True).start()
    try:
        while True:
            try:
                item = q.get(timeout=_HEARTBEAT)
            except _q.Empty:
                yield ": keepalive\n\n"
                continue
            if item is _STOP:
                _finish_chain(_paused)
                break
            if item is _ERR:
                if pane_id:
                    # v1.0.800（P1-6）：晚到回调只对本 run 生效——pane 已被新 run 接管时
                    # 置 abort / 清断点会误伤新任务：run_id 不匹配则 no-op + 留痕。
                    # （流自身的 error 事件与收尾照发，见下——那是本 run 自己的失败。）
                    if is_current_run(pane_id, run_id):
                        _set_abort(pane_id, True)
                        drop_chat_state(pane_id)
                    else:
                        log_event(f"[sse] 忽略陈旧 run 的 _ERR 回调：pane={pane_id} run={run_id}")
                # 先补发干净 error 事件，再抛出交 Flask 收尾（裸抛会让前端收不到
                # done/error，typing 残留、气泡塌成窄列且看不到报错）。
                import json as _json
                _err_text = "agent 内部异常：" + str(err_holder["exc"])
                _failed = True
                _rt.record("run_error", run_id=run_id, error=_err_text[:200],
                           elapsed_ms=int((time.monotonic() - _t0) * 1000))
                yield "data: " + _json.dumps({"type": "error", "text": _err_text}, ensure_ascii=False) + "\n\n"
                raise RuntimeError(f"agent 生成器内部异常：{err_holder['exc']}") from err_holder["exc"]
            _n_events += 1
            if not _paused and _is_need_continue(item):
                _paused = True
            _rt.record_sse(item, run_id=run_id,
                           elapsed_ms=int((time.monotonic() - _t0) * 1000))
            yield item
    except GeneratorExit:
        _failed = True
        if pane_id:
            # v1.0.800（P1-6）：同 _ERR 分支——run_id 不匹配 = 陈旧 run 的晚到回调，
            # 置 abort 会误停新任务：no-op + 留痕。
            if is_current_run(pane_id, run_id):
                _set_abort(pane_id, True)
                # v1.0.800（P0-1）：客户端断连/页面重载是**被动**中断，不再是"清断点"。
                # 旧行为把断点一并 drop：看门狗自愈重载（backend._js_liveness_watchdog）
                # 或 WebView2 断连一次，数小时无人值守任务就不可恢复地被掐断。
                # 现在：断点（内存+盘上）保留，重载后「继续」可恢复（/chat/continue 会
                # 先 _set_abort(pane_id, False) 复位，不受这里置的 abort 影响）；
                # 置 abort 本身保留——让被弃的 agent_loop 尽快在 close 时中止、放 LLM 连接。
            else:
                log_event(f"[sse] 忽略陈旧 run 的断连回调：pane={pane_id} run={run_id}")
        # v1.0.800（P1-7）：标「被动终止」供 _memory_watch 给半截回答落库选文案
        # （断点保留 → 可承诺「可点「继续」」）。必须在 stop.set() 之前：泵线程见
        # 到 stop 才释放内层 gen，标记要先于释放就位。
        mark_run_terminated(run_id, "passive")
        stop.set()
        raise
    finally:
        stop.set()
        # v1.0.804：本轮收尾清空插队信箱——插队消息属于「这一轮任务」的临时插话，
        # 任务结束还没被轮首投喂的（例如最后一步之后才发）绝不能漏进下一条任务的
        # 上下文（那会变成一句没有来由的用户指令）。与 drop_chat_state 同一收尾口径。
        interject_drop(pane_id)
        # v1.0.800（P1-6）：注销在飞槽位（release_run_slot 内部先校验 run_id 匹配
        # 才 pop——陈旧 run 晚到不会误删新 run 的登记）。
        release_run_slot(pane_id, run_id)
        _rt.record("run_end", run_id=run_id,
                   duration_ms=int((time.monotonic() - _t0) * 1000),
                   events=_n_events, ok=not _failed)
        # v1.0.800（P1-1）：run 结束把内存缓冲一次性落盘（唯一允许的 flush 行；
        # ok=False 时 run_end 本身是 error 事件，record 内已即时 flush，这里幂等）
        _rt.flush_run(run_id)
        _rt.unbind(_tok)
