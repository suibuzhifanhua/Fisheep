# -*- coding: utf-8 -*-
"""core.run_trace — 一次 agent 任务的 `run_id` 与结构化轨迹（评审 P1-4）。

一次 chat 任务生成一个 run_id，旁路录到 `产物库/runs/<run_id>.jsonl`：
  · 每行一条结构化事件（ts / run_id / event / 摘要字段），不落整段回复或页面快照；
  · SSE 是任务唯一的输出通道，工具调用 / LLM 结果 / 用量 / 错误 / done 都以事件
    形式经过它，所以在 `_sse_stream` 一个收口处旁路录制即可覆盖整条调用链，
    **不需要改十几处业务代码**（评审说「不动业务逻辑，风险低」即指此）；
  · contextvars 保存当前 run_id；`_sse_stream` 用 `copy_context()` 把值传播进
    后台泵线程（普通 Thread 不继承 contextvars，这是本实现最容易踩的坑）。

设计铁律：**record() 永不抛异常**。轨迹是旁路观测，任何 IO/序列化故障都只能
被忽略并留痕，绝不能把 SSE 主链路拖断。
"""
import contextvars
import datetime
import io
import json
import os
import re
import threading
import time
import uuid

from core import paths

RUNS_DIRNAME = "runs"
SSE_FIELD_MAX = 200          # 摘要字段截断长度，避免把整段回复写进轨迹
# v1.0.800（P1-1）：内存批量落盘阈值。旧实现每条事件（每 token 热路径）都跑
# makedirs + open/append/close 一整组系统调用（SSE 每 token 一次 record_sse）；
# 现在事件先入内存 list，每 FLUSH_BATCH 条或 run 结束时**一次** open/append/close
# 批量落盘。崩溃会丢尾 ≤FLUSH_BATCH 条未落盘事件——报告口径明确可接受。
FLUSH_BATCH = 16
_run_id_var = contextvars.ContextVar("run_id", default=None)
_write_lock = threading.Lock()
# v1.0.800（P1-1）：每 run 的内存缓冲（run_id -> [已序列化行, ...]）。
# 记录/落盘/读取全路径共用 _write_lock（单锁最简，record 在泵线程与主线程都会发生）。
_buffers = {}


def new_run_id():
    """可读前缀 + 随机后缀：同一秒内并行任务也不会撞号。"""
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def current_run_id():
    return _run_id_var.get()


def bind(run_id):
    """绑定当前上下文，返回 token 供 unbind 复位（防止线程池复用串号）。"""
    return _run_id_var.set(run_id)


def unbind(token):
    if token is not None:
        _run_id_var.reset(token)


def runs_dir():
    return os.path.join(paths.workspace_root(), RUNS_DIRNAME)


def run_path(run_id):
    return os.path.join(runs_dir(), run_id + ".jsonl")


def _log_failure(msg):
    """轨迹自身的故障只留痕，不向主链路抛。"""
    try:
        from core.logging import log_event
        log_event("[run_trace] " + msg)
    except Exception:  # noqa: BLE001  silent-ok: 连日志都写不出去时只能放弃，不能拖断 SSE
        return


def record(event, run_id=None, **fields):
    """录一条结构化事件。无 run_id（非 chat 链路）时静默跳过，返回是否入缓冲。

    v1.0.800（P1-1）：改为内存缓冲 + 批量落盘。事件先进 _buffers[rid]，
    攒满 FLUSH_BATCH 条 / error / abort 事件 / run 结束时才做**一次**
    open/append/close；旧实现每条事件（SSE 每 token 热路径）都跑一整组
    makedirs + open/append/close 系统调用。
    """
    rid = run_id or _run_id_var.get()
    if not rid:
        return False
    try:
        row = {"ts": round(time.time(), 3), "run_id": rid, "event": event}
        for k, v in fields.items():
            row[k] = v
        line = json.dumps(row, ensure_ascii=False, default=str)
        urgent = _is_error_event(row)   # error / abort 事件必须即时落盘（取证价值）
        n = 0
        with _write_lock:
            buf = _buffers.get(rid)
            if buf is None:
                buf = _buffers[rid] = []
            buf.append(line)
            if urgent or len(buf) >= FLUSH_BATCH:
                n = _flush_locked(rid)
        if n:
            _post_flush_hook()
        return True
    except Exception as e:  # noqa: BLE001
        _log_failure("record 失败（忽略）：%s" % e)
        return False


def flush_run(run_id):
    """v1.0.800（P1-1）：单 run 批量落盘——把内存缓冲一次 open/append/close 写完。

    返回写入行数；失败时保留缓冲（下次 record / flush 重试）。写成功后触发
    retention 钩子（prune_runs，日历天节流，默认关闭时为空操作）。
    """
    if not run_id:
        return 0
    with _write_lock:
        n = _flush_locked(run_id)
    if n > 0:
        _post_flush_hook()
    return n


def flush_all():
    """把全部 run 的内存缓冲一次性落盘（读取侧入口，防止在途事件丢失）。"""
    with _write_lock:
        total = sum(_flush_locked(rid) for rid in list(_buffers))
    if total > 0:
        _post_flush_hook()
    return total


def _post_flush_hook():
    """落盘成功后的 retention 钩子（在 _write_lock 外执行）：跑 runs/ 归档。
    prune_runs 自身永不抛 + 日历天节流，这里再加一层双保险。"""
    try:
        prune_runs()
    except Exception as e:   # noqa: BLE001
        _log_failure("post_flush 钩子异常（忽略）：%r" % (e,))


def _flush_locked(rid):
    """假定 _write_lock 已持有：排空 _buffers[rid] 一次写完；失败保留缓冲。"""
    buf = _buffers.get(rid)
    if not buf:
        return 0
    try:
        d = runs_dir()
        os.makedirs(d, exist_ok=True)
        with io.open(run_path(rid), "a", encoding="utf-8") as f:
            f.write("".join(l + "\n" for l in buf))
        del _buffers[rid]
        return len(buf)
    except Exception as e:  # noqa: BLE001
        _log_failure("flush 失败（缓冲保留待重试）：%s" % e)
        return 0


def record_sse(item, run_id=None, **extra):
    """从一条 SSE `data: {...}` 字符串抽摘要并录制。解析失败一律忽略。

    v1.0.756（评审 P1-4 字面补做）：除文本摘要外，把 token / 耗时 / 判定依据
    等数值字段原样保留，供 summarize() 聚合「耗时分布 + token」。extra 允许
    SSE 收口处注入 elapsed_ms 等旁路字段，**不需要改十几处业务事件结构**。
    """
    if not isinstance(item, str) or not item.startswith("data: "):
        return False
    try:
        obj = json.loads(item[6:].strip())
    except (ValueError, TypeError):
        return False
    if not isinstance(obj, dict):
        return False
    fields = {"type": obj.get("type")}
    for k in ("tool", "name", "code", "round", "text", "reason", "summary",
              "verdict", "result", "stage", "model", "ok", "error"):
        if k in obj and obj[k] is not None:
            fields[k] = str(obj[k])[:SSE_FIELD_MAX]
    # 数值型字段原样保留（token / 耗时），不截断成字符串，便于聚合
    for k in ("tokens", "prompt_tokens", "completion_tokens", "usage",
              "duration_ms", "elapsed_ms"):
        if k in obj and obj[k] is not None:
            fields[k] = obj[k]
    fields.update(extra)
    return record("sse", run_id=run_id, **fields)


def read_run(run_id):
    """一次查询拿完整调用链；文件不存在 / 坏行都按空处理。

    v1.0.800（P1-1）：读前先把该 run 的内存缓冲落盘，在途事件不丢。"""
    flush_run(run_id)
    p = run_path(run_id)
    if not os.path.isfile(p):
        return []
    out = []
    try:
        with io.open(p, "r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    row = json.loads(ln)
                except ValueError:
                    continue        # 坏行跳过，不让一条截断的写坏整条轨迹
                if isinstance(row, dict):
                    out.append(row)
    except OSError:
        return []
    return out


def _is_error_event(e):
    low = str(e.get("type") or "").lower()
    return (low in ("error", "aborted")
            or str(e.get("code") or "").lower() in ("error", "aborted")
            or e.get("ok") is False
            or str(e.get("event") or "").lower() == "run_error")


def summarize(events):
    """耗时分布 + 事件计数 + token / 工具 / 失败定位，一次查询看清整个任务。

    v1.0.756（评审 P1-4）：新增 failed / tokens / tool_calls / first_error /
    slowest_gap_s；旧键（events / duration_s / types / errors / started_at /
    ended_at）全部保留，回放页与既有 API 不用改消费方式。
    """
    empty = {"events": 0, "duration_s": 0.0, "types": {}, "errors": 0,
             "failed": False, "tokens": 0, "tool_calls": 0,
             "first_error": None, "slowest_gap_s": 0.0,
             "started_at": None, "ended_at": None}
    if not events:
        return empty
    ts = sorted(e.get("ts") for e in events
                if isinstance(e.get("ts"), (int, float)))
    types = {}
    tokens = 0
    tool_calls = 0
    first_error = None
    for e in events:
        t = str(e.get("type") or e.get("event") or "?")
        types[t] = types.get(t, 0) + 1
        for k in ("tokens", "prompt_tokens", "completion_tokens"):
            v = e.get(k)
            if isinstance(v, (int, float)):
                tokens += int(v)
        if e.get("tool") or e.get("name"):
            tool_calls += 1
        if first_error is None and _is_error_event(e):
            first_error = e
    errors = sum(1 for e in events if _is_error_event(e))
    gaps = [round(b - a, 3) for a, b in zip(ts, ts[1:])]
    return {"events": len(events),
            "duration_s": round(ts[-1] - ts[0], 3) if len(ts) >= 2 else 0.0,
            "types": types, "errors": errors, "failed": errors > 0,
            "tokens": tokens, "tool_calls": tool_calls,
            "first_error": first_error,
            "slowest_gap_s": max(gaps) if gaps else 0.0,
            "started_at": ts[0] if ts else None,
            "ended_at": ts[-1] if ts else None}


def list_runs(limit=50):
    """最近 limit 个 run（按文件名倒序，文件名前缀即时间）。

    v1.0.800（P1-1）：列前先把全部 run 的内存缓冲落盘，刚结束的 run 可见。"""
    flush_all()
    d = runs_dir()
    try:
        names = [n for n in os.listdir(d) if n.endswith(".jsonl")]
    except OSError:
        return []
    names.sort(reverse=True)
    return [n[:-6] for n in names[:limit]]


# v1.0.800（P2-4b）：run 级文件元信息索引——
# 旧 list_runs_with_status 每次把最近 limit（默认 50）个 run 的 jsonl **全量重读**
# （read_run + summarize 各一遍，回放页轮询一次就 50 个文件整读）。现按 run 缓存
# 文件级摘要元信息，键 = (mtime_ns, size)：
#   · 指纹不变 → 零磁盘读直接回缓存（读多写少：已结束的 run 文件不再变化）；
#   · 在途 run 的内存缓冲 flush 后文件必增 → 指纹自然失配重建，无需显式失效；
#   · 内容详情仍惰性走 /api/runs/<id>（read_run），列表不拖整条轨迹；
#   · 容量上限 1024 条，超出整体清空（runs/ 目录有界且 prune_runs 归档旧档，
#     一次全量重读是可接受代价，不引入无界内存增长）。
_STATUS_KEYS = ("events", "errors", "failed", "duration_s",
                "tokens", "tool_calls", "started_at")
_status_cache = {}    # run_id -> {"key": (mtime_ns, size), "meta": {字段: 值}}
_status_lock = threading.Lock()


def run_status_meta(rid):
    """单个 run 的文件级元信息（_STATUS_KEYS 七字段，与旧逐项 summarize 同口径）。
    先 flush 该 run 的内存缓冲（在途事件可见；flush 使文件变化 → 缓存自然失效）；
    文件不存在时返回全零 meta（与旧行为 summarize(read_run→[]) 一致）。"""
    flush_run(rid)
    p = run_path(rid)
    try:
        st = os.stat(p)
    except OSError:
        s = summarize([])
        return {k: s[k] for k in _STATUS_KEYS}
    key = (st.st_mtime_ns, st.st_size)
    with _status_lock:
        ent = _status_cache.get(rid)
        if ent is not None and ent["key"] == key:
            return ent["meta"]
    s = summarize(read_run(rid))
    meta = {k: s[k] for k in _STATUS_KEYS}
    with _status_lock:
        if len(_status_cache) > 1024:
            _status_cache.clear()
        _status_cache[rid] = {"key": key, "meta": meta}
    return meta


def list_runs_with_status(limit=50):
    """v1.0.756（评审 P1-4）：最近任务 + 失败标记，供回放页列表一次标红。

    每个 run 读一遍自己的 jsonl（最多 limit 个文件），不要求调用方再逐个请求
    /api/runs/<id>；「任取一次失败任务」在列表里直接可见。
    v1.0.800（P2-4b）：改走 run_status_meta 的文件级缓存——未变化的 run 文件
    零重读，只有刚追加过/在途的 run 才重建。
    """
    out = []
    for rid in list_runs(limit):
        out.append({"run_id": rid, **run_status_meta(rid)})
    return out


# ---------------------------------------------------------------------------
# v1.0.800（P1-1）：runs/ 保留策略——复用 services.retention 的既有口径
# （归档不删除、日历天节流、保守默认=关闭、不新增用户配置项）。
# 挂点选 flush_run 写路径：runs/ 的唯一写口，零新增线程。
# ---------------------------------------------------------------------------
_RUNS_DAY_RE = re.compile(r"^\d{8}")
_last_prune_day = None   # 节流键（日历天），测试用 monkeypatch 重置


def prune_runs(days=None, ws_root=None):
    """把 runs/ 下文件名日期前缀超 N 天的 *.jsonl 移入 runs归档/<YYYYMMDD>/。

    · days 缺省读全局 security.backup_retention_days（0=关 → 空操作，保守默认）；
    · 只移不删：归档目录不受任何体积上限管（误删没有回头路）；
    · 同名冲突：目标已存在同名文件则跳过并记 skipped（源文件保留，不覆盖）；
    · 日历天节流（每天至多跑一次）；永不抛；
    · 返回 {moved, skipped, total_bytes}（与 retention 同构）。
    """
    global _last_prune_day
    rep = {"moved": [], "skipped": [], "total_bytes": 0}
    try:
        if days is None:
            from core.config_store import load_config
            from security_ops import sec_cfg
            days = int((sec_cfg(load_config()) or {}).get("backup_retention_days") or 0)
        days = int(days or 0)
        if days <= 0:
            return rep
        today = datetime.date.today().strftime("%Y%m%d")
        if _last_prune_day == today:
            return rep
        _last_prune_day = today
        root = str(ws_root or paths.workspace_root())
        src = os.path.join(root, RUNS_DIRNAME)
        if not os.path.isdir(src):
            return rep
        cutoff = datetime.datetime.now() - datetime.timedelta(days=days)
        for fn in os.listdir(src):
            if not fn.endswith(".jsonl"):
                continue
            head = fn[:8]
            if not _RUNS_DAY_RE.match(head):
                continue
            try:
                day_dt = datetime.datetime.strptime(head, "%Y%m%d")
            except ValueError:
                continue
            if day_dt > cutoff:
                continue
            sfp = os.path.join(src, fn)
            if not os.path.isfile(sfp):
                continue
            dst_dir = os.path.join(root, RUNS_DIRNAME + "归档", head)
            os.makedirs(dst_dir, exist_ok=True)
            tfp = os.path.join(dst_dir, fn)
            if os.path.exists(tfp):
                rep["skipped"].append(head + "/" + fn)
                continue
            os.replace(sfp, tfp)
            rep["moved"].append(fn)
            try:
                rep["total_bytes"] += os.path.getsize(tfp)
            except OSError as se:   # 取不到大小时只少算，不影响归档本身
                _log_failure("归档文件取大小失败（忽略）：%r" % (se,))
    except Exception as e:   # noqa: BLE001
        # _log_failure 内部已全捕获、永不向主链路抛——无需再包一层嵌套 try
        _log_failure("prune_runs 失败（忽略）：%s: %s" % (type(e).__name__, str(e)[:160]))
    return rep
