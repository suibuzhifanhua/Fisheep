# -*- coding: utf-8 -*-
"""routes.b_admin — 管理员/自启动/经验/连接器/状态/配置/用量/快捷链/通知/版本/规则
"""
# -*- coding: utf-8 -*-
import os
import re
import sys
import time
import threading
import uuid

from flask import Blueprint, request, jsonify

from core.logging import log_event
from core.paths import workspace_root
from core import branding as _branding   # v1.0.680（改名）：品牌标识单一事实源
from agent_tools import CONNECTORS, is_connector_configured, user_connector_def
from core import safe_open  # v1.0.646：打开本机地址的唯一收口
from core.config_store import (load_config, update_config, _mask_connector_config,
                          _load_experiences, _save_experiences, _exp_rec, APP_PORT,
                          FEATURE_FLAG_WRITABLE_KEYS)   # v1.0.570 清理：_save_config_safe/save_config 未用摘除
from llm_client import resolve_model, judge_model
from agent.sys_prompts import _QUICK_AGENT_SYSTEM
from .wecom import bind_status
from .templates import _agent_gen, _run_agent_chat_endpoint

from version import get as _version_get  # v1.0.510（P2-13）：版本兜底块收敛到 version.get
VERSION = _version_get()


class _ConfigBadRequest(Exception):
    """v1.0.555（P0-10）：update_config 事务内的输入校验失败——由调用方转 400
    （update_config 对 mutate 抛出的异常只记日志返回 False，无法区分校验失败
    与写入失败，故用异常类型透传校验语义）。"""


from routes.b_models import mask_models  # status/config 脱敏复用

bp = Blueprint("mgmt_admin", __name__)

# v1.0.407 修复：v1.0.402 拆分时 GET 装饰器遗失（POST /experiences 在，GET 404）——
# 经验库列表/编辑弹窗拿不到数据。与 b_models.get_models 同款问题，AST 扫描确认仅此两处。
@bp.route("/experiences", methods=["GET"])
def api_experiences_list():
    return jsonify({"ok": True, "items": _load_experiences()})


@bp.route("/experiences", methods=["POST"])
def api_experiences_add():
    data = request.get_json(force=True, silent=True) or {}
    if not str(data.get("problem") or "").strip() and not str(data.get("solution") or "").strip():
        return jsonify({"ok": False, "error": "问题与解决方法不能同时为空"}), 400
    items = _load_experiences()
    rec = _exp_rec(data)
    items.append(rec)
    ok, err = _save_experiences(items)
    if not ok:
        return jsonify({"ok": False, "error": f"保存失败：{err}"}), 500
    return jsonify({"ok": True, "item": rec})


@bp.route("/experiences/<eid>", methods=["PUT"])
def api_experiences_update(eid):
    data = request.get_json(force=True, silent=True) or {}
    items = _load_experiences()
    for i, e in enumerate(items):
        if e.get("id") == eid:
            items[i] = _exp_rec(data, e)
            ok, err = _save_experiences(items)
            if not ok:
                return jsonify({"ok": False, "error": f"保存失败：{err}"}), 500
            return jsonify({"ok": True, "item": items[i]})
    return jsonify({"ok": False, "error": "经验不存在"}), 404


@bp.route("/experiences/<eid>", methods=["DELETE"])
def api_experiences_delete(eid):
    items = _load_experiences()
    new_items = [e for e in items if e.get("id") != eid]
    if len(new_items) == len(items):
        return jsonify({"ok": False, "error": "经验不存在"}), 404
    ok, err = _save_experiences(new_items)
    if not ok:
        return jsonify({"ok": False, "error": f"删除失败：{err}"}), 500
    return jsonify({"ok": True})

@bp.route("/connectors", methods=["GET"])
def get_connectors():
    cfg = load_config()
    conns = cfg.get("connectors") or {}
    out = []
    # v1.0.667（用户："连接器只能保存一个"）：内置连接器 + 用户自定义（id 前缀 user-）
    # 一起返回，前端按同一张卡渲染（用户卡多一个展示名输入框 + 删除按钮）。
    defs = list(CONNECTORS)
    for cid, cc in (conns or {}).items():
        if isinstance(cid, str) and cid.startswith("user-") and cid not in {c["id"] for c in defs}:
            defs.append(user_connector_def(cid, cc or {}))
    for c in defs:
        cc = conns.get(c["id"]) or {}
        masked = _mask_connector_config(cc)
        out.append({
            "id": c["id"], "name": c["name"], "icon": c.get("icon", ""), "desc": c.get("desc", ""),
            "user": bool(c.get("user")),
            "config_schema": c.get("config_schema", []),
            "enabled": bool(cc.get("enabled")), "configured": is_connector_configured(c, cc),
            # name 对内置连接器来自定义；用户连接器回显用户填的展示名（不在 schema 内，
            # 单独补回——否则脱敏拷贝里没有它的字段来源）。
            "config": {**masked, **({"name": str(cc["name"])} if c.get("user") and cc.get("name") else {})},
        })
    return jsonify({"connectors": out})


@bp.route("/connectors", methods=["POST"])
def post_connectors():
    data = request.get_json(force=True, silent=True) or {}
    incoming = data.get("connectors") or {}
    # v1.0.555（P0-10）：load→改→save 改 update_config 锁内事务——原无整体锁，
    # 连接器凭据（api_key 等）存在被并发写覆盖静默丢失的风险。
    def _mutate(cfg):
        existing = cfg.get("connectors") or {}
        for cid, val in incoming.items():
            if not isinstance(cid, str) or not isinstance(val, dict):
                continue
            # v1.0.667：用户连接器（user-*）动态构造 def——这是"能保存多个"的
            # 落点。id 只允许 user- 前缀 + 字母数字下划线短横线（防任意 key 注入
            # 配置顶层；id 还会拼进 agent 工具名，必须与工具命名空间安全）。
            if cid.startswith("user-"):
                if not re.fullmatch(r"user-[A-Za-z0-9_-]{1,64}", cid):
                    continue
                defn = user_connector_def(cid, val)
            else:
                defn = next((c for c in CONNECTORS if c["id"] == cid), None)
                if not defn:
                    continue
            store = existing.get(cid, {})
            # 展示名（仅用户连接器使用）：非敏感短字符串，独立于 schema 循环处理
            if defn.get("user"):
                nm = str(val.get("name") or "").strip()[:60]
                if nm:
                    store["name"] = nm
            store["enabled"] = bool(val.get("enabled"))
            for f in defn.get("config_schema", []):
                k = f["key"]
                if k not in val:
                    continue
                v = val[k]
                # v1.0.555（P1-13 修复）：前端对未改动的密码字段渲染成空输入框并送空串
                # （placeholder 承诺"留空=保留不变"），原逻辑 `if k in val: store[k]=val[k]`
                # 把已存 api_key 静默清空——每点一次保存且不重输 Key，凭据就被摧毁。
                # 敏感字段空串且原值非空 → 跳过写入，保留原值。
                if (isinstance(v, str) and v.strip() == ""
                        and str(f.get("type") or "") == "password"
                        and str(store.get(k) or "") != ""):
                    continue
                store[k] = v
            existing[cid] = store
        cfg["connectors"] = existing
        return True

    if not update_config(_mutate):
        return jsonify({"ok": False, "error": "保存失败：配置写入异常（详见日志）"}), 500
    return jsonify({"ok": True})


@bp.route("/connectors/<path:cid>", methods=["DELETE"])
def delete_connector(cid):
    # v1.0.667：删除用户自定义连接器（内置 generic-http 不可删，防误删把
    # 唯一执行通道打没——停用走 enabled=False 即可）。
    if not (isinstance(cid, str) and cid.startswith("user-") and re.fullmatch(r"user-[A-Za-z0-9_-]{1,64}", cid)):
        return jsonify({"ok": False, "error": "只能删除用户添加的连接器"}), 400

    def _mutate(cfg):
        existing = cfg.get("connectors") or {}
        if cid not in existing:
            return True
        existing.pop(cid, None)
        cfg["connectors"] = existing
        return True

    if not update_config(_mutate):
        return jsonify({"ok": False, "error": "删除失败：配置写入异常（详见日志）"}), 500
    return jsonify({"ok": True})

# 模型连通探测缓存（v1.0.528-2）：60s TTL + 后台线程刷新——/api/status 高频调用
# 绝不同步等网络（探测失败最坏 2.5s 会拖慢状态刷新），首查返回 None=「检测中」。
_MODEL_PROBE = {"ts": 0.0, "data": None}
_MODEL_PROBE_LOCK = threading.Lock()


def _model_probe_payload():
    with _MODEL_PROBE_LOCK:
        cached = dict(_MODEL_PROBE)
    fresh = time.time() - cached["ts"] < 60
    if cached["data"] is None or not fresh:
        def _job():
            try:
                from llm_client import resolve_model, probe_model_reachable
                cfg = load_config()
                m = resolve_model(cfg)
                r = probe_model_reachable(m) if m else {"state": "none", "detail": "未配置模型"}
            except Exception as e:  # noqa: BLE001
                r = {"state": "down", "detail": str(e)[:100]}
            with _MODEL_PROBE_LOCK:
                _MODEL_PROBE["ts"] = time.time()
                _MODEL_PROBE["data"] = r
        threading.Thread(target=_job, name="model-probe", daemon=True).start()
    return cached["data"]   # 旧缓存/None（首查）——前端显示「检测中」


@bp.route("/status")
def api_status():
    cfg = load_config()
    model = resolve_model(cfg)
    jm = judge_model(cfg)
    return jsonify({
        "ready": model is not None,
        "model_probe": _model_probe_payload(),
        "version": VERSION,
        # v1.0.603：打包清空历史对话时 +1；前端据此失效 localStorage 里的 hist_* 缓存
        "chat_epoch": cfg.get("chat_epoch") or 0,
        "models_count": len([m for m in cfg.get("models", []) if m.get("enabled", True)]),
        "default_model": model.get("name") if model else None,
        "judge_model": jm.get("name") if jm else None,
        "dual_model": jm is not None,
        # 议事大厅（v1.0.801）：参与模型数（前端据此判断全程开关是否可用）。
        "hall_models_count": len((cfg.get("hall") or {}).get("model_ids") or []),
        "templates_count": len(cfg.get("templates") or []),
        "wecom": bind_status(cfg),
        "workspace": workspace_root(),
    })


@bp.route("/config", methods=["GET"])
def get_config():
    cfg = load_config()
    out = dict(cfg)
    out["wecom"] = dict(cfg.get("wecom", {}))
    out["wecom"].pop("bound_pid", None)
    out["wecom"].pop("bound_sig", None)
    # webhook 是含密钥的机器人地址，不向前端回传（P1-3）；但必须回一个"配没配"的布尔，
    # 否则输入框恒空 + POST 收空串 = 用户改任何一个企微开关都会把它清空（v1.0.616 P0）。
    out["wecom"]["webhook_set"] = bool(str(cfg.get("wecom", {}).get("webhook") or "").strip())
    out["wecom"].pop("webhook", None)
    out["models"] = [mask_models(m) for m in cfg.get("models", [])]
    if isinstance(out.get("connectors"), dict):
        out["connectors"] = {cid: _mask_connector_config(cc) for cid, cc in out["connectors"].items()}
    # v1.0.361 审查修复（P16）：dsh.api_key 与 models/connectors 同口径脱敏（原明文回传前端）
    if isinstance(out.get("dsh"), dict) and out["dsh"].get("api_key"):
        _k = str(out["dsh"]["api_key"])
        out["dsh"]["api_key"] = (_k[:4] + "****" + _k[-4:]) if len(_k) > 8 else "****"
    out["version"] = VERSION
    return jsonify(out)


def _mutate_config(cfg, data):
    """post_config 的写入体（v1.0.807 从内联闭包提到模块级）。

    提出来的理由与 _mutate_ui 同源：这段写入体本身就有 6 个域（wecom / webhook /
    判断模型 / 议事大厅 / 功能开关 / 用户规则），内联在 post_config 里会把路由函数
    顶过 100 行巨型函数棘轮。提到模块级后，post_config 只留「校验 → 事务 → 副作用」。
    """
    w = cfg.setdefault("wecom", {})
    for k in ("cdp_port", "auto_launch", "auto_cdp", "silent_mode",
              "cdp_highlight"):   # v1.0.732：接管窗口高亮边框开关
        if k in data:
            w[k] = data[k]
    # v1.0.732：外观项做白名单校验。脏值静默忽略而不是抛 400——同批提交里
    # 还有模型/连接器等设置，不能因为一个颜色字符串把整次保存挡掉。
    _hc = str(data.get("cdp_highlight_color") or "").strip()
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", _hc):
        w["cdp_highlight_color"] = _hc
    _hw = data.get("cdp_highlight_width")
    if isinstance(_hw, (int, float)) and not isinstance(_hw, bool):
        w["cdp_highlight_width"] = max(3, min(20, int(_hw)))
    # v1.0.616（P0）：空串＝**不修改**。GET 不回传 webhook（密钥不外泄），输入框恒空，
    # 旧写法 `is not None` 会把"用户只是勾了个静默开关"提交上来的空串当成清空指令写回
    # config —— 已配置的群机器人地址就此静默失效，界面上还看不出来。
    # 真要清除走显式 clear_webhook（与 dsh 凭据同口径）。
    _wh = str(data.get("webhook") or "").strip()
    if _wh:
        w["webhook"] = _wh[:500]
    elif data.get("clear_webhook"):
        w["webhook"] = ""
    # 双模型分工（v1.0.234）：持久化「判断模型」配置（必须是已启用模型 id 或空串）
    if "judge_model_id" in data:
        jid = data.get("judge_model_id") or ""
        valid_ids = {m.get("id") for m in cfg.get("models", []) if m.get("enabled", True)}
        if jid and jid not in valid_ids:
            raise _ConfigBadRequest("判断模型不是有效模型 id")
        cfg["judge_model_id"] = jid
    # 议事大厅（v1.0.801）：持久化参与合议/打分的模型列表。
    # 只收「已启用模型 id」且保序去重；允许存 <2 个（存不进去无效 id，
    # 可用性的 ≥2 约束由前端置灰 + 后端 run_hall 400 双重兜底）。
    if "hall_model_ids" in data:
        raw = data.get("hall_model_ids")
        if not isinstance(raw, list):
            raise _ConfigBadRequest("hall_model_ids 必须是列表")
        valid_ids = {m.get("id") for m in cfg.get("models", []) if m.get("enabled", True)}
        clean, _seen = [], set()
        for mid in raw:
            mid = str(mid or "").strip()
            if mid and mid in valid_ids and mid not in _seen:
                _seen.add(mid)
                clean.append(mid)
        cfg.setdefault("hall", {})["model_ids"] = clean
    # 功能管理总开关（v1.0.312）：只接受布尔键，逐键合并（防整段被脏数据覆盖）。
    # v1.0.617：白名单不再抄字面量，直接取 core.config_store.FEATURE_FLAG_WRITABLE_KEYS——
    # 以前加一个开关要在"默认值 / 路由白名单 / UI 数组"三处各写一遍，漏掉白名单
    # 就是"界面上勾了、保存成功、后端永远读不到"（permission_level 漏加即同型事故）。
    # 该白名单**故意不含 auto_save_dialogs**（另存为弹窗自动应答，用户口径弹窗零容忍，
    # 只允许手改 config.json），锁见 tests/unit/test_v617_flags.py。
    if "feature_flags" in data and isinstance(data.get("feature_flags"), dict):
        ff = cfg.setdefault("feature_flags", {})
        for k in FEATURE_FLAG_WRITABLE_KEYS:
            if k in data["feature_flags"]:
                ff[k] = bool(data["feature_flags"][k])
        cfg["feature_flags"] = ff
    # 用户固定规则（v1.0.313）：多行文本， cap 3000 字符
    if "user_rules" in data:
        cfg["user_rules"] = str(data.get("user_rules") or "")[:3000]
    _mutate_ui(cfg, data)
    return True


def _mutate_ui(cfg, data):
    """把 /api/config 里所有 ui.* 键写进 cfg（v1.0.807 从 post_config 的 _mutate 内联块提出）。

    提出来的理由：内联块本身就有四种三态语义（close_action 空=恢复询问、
    toggle_hotkey 空=关闭、corner_tip 布尔、quick_input_hotkey 空=回默认），
    再往里加键就把 _mutate 顶过巨型函数棘轮（100 行）。提成独立函数后，
    「加一个 ui 开关」只改这里一处，`_mutate` 保持短小。
    """
    # v1.0.664：关闭窗口行为 ui.close_action 三态——"" 恢复每次询问（删键）、
    # minimize / exit 写入。desktop/close_guard 每次 WM_CLOSE 现读，保存后下次点 X 生效。
    # 其他值一律 400（此前后端无写入口，用户在关闭弹窗勾「不再提醒」后无处改回）。
    if "close_action" in data:
        ca = data.get("close_action")
        if ca in (None, ""):
            _ui = cfg.get("ui")
            if isinstance(_ui, dict):
                _ui.pop("close_action", None)
        else:
            _ui = cfg.get("ui")
            if not isinstance(_ui, dict):
                _ui = {}
            _ui["close_action"] = ca
            cfg["ui"] = _ui
    # v1.0.788（P2-9）：全局热键（唤起/隐藏窗口）ui.toggle_hotkey——
    # ""=显式关闭（**存值不删键**：删键会回落默认 Ctrl+Alt+Space = 开，
    # 与 close_action 的「空=恢复默认」语义相反，这里刻意不同）。
    # 非空值的可解析性在事务外校验（desktop.close_guard.parse_hotkey）。
    if "toggle_hotkey" in data:
        _ui2 = cfg.get("ui")
        if not isinstance(_ui2, dict):
            _ui2 = {}
        _ui2["toggle_hotkey"] = str(data.get("toggle_hotkey") or "").strip()[:20]
        cfg["ui"] = _ui2
    # v1.0.806 建，v1.0.815 改口径：弱提醒总开关 ui.corner_tip（现在管系统通知）。
    # 布尔值直接存；缺键=开（见 desktop.toast_tip.enabled 的口径说明）。
    if "corner_tip" in data:
        _ui3 = cfg.get("ui")
        if not isinstance(_ui3, dict):
            _ui3 = {}
        _ui3["corner_tip"] = bool(data.get("corner_tip"))
        cfg["ui"] = _ui3
    # v1.0.807：迷你输入条总开关 ui.quick_input（缺键=开）与热键 ui.quick_input_hotkey。
    # 热键的语义与 toggle_hotkey 刻意不同：**空串=回默认 Ctrl+Alt+K**（不是关闭）——
    # 关掉这个功能的入口是 quick_input 开关，不该留一条「功能开着但永远唤不出来」的半死状态。
    if "quick_input" in data:
        _ui4 = cfg.get("ui")
        if not isinstance(_ui4, dict):
            _ui4 = {}
        _ui4["quick_input"] = bool(data.get("quick_input"))
        cfg["ui"] = _ui4
    if "quick_input_hotkey" in data:
        _ui5 = cfg.get("ui")
        if not isinstance(_ui5, dict):
            _ui5 = {}
        _ui5["quick_input_hotkey"] = str(data.get("quick_input_hotkey") or "").strip()[:20]
        cfg["ui"] = _ui5
    # v1.0.809（用户："默认是黑色的不符合软件主题 请跟随软件的夜晚白天模式进行变化"）：
    # 深浅主题 ui.dark_mode。迷你输入条/回复浮窗是**原生窗口**，读不到 localStorage，
    # 只能靠这份配置知道现在是白天还是夜晚；前端 applyDarkMode 切换时写进来。
    if "dark_mode" in data:
        _ui6 = cfg.get("ui")
        if not isinstance(_ui6, dict):
            _ui6 = {}
        _ui6["dark_mode"] = bool(data.get("dark_mode"))
        cfg["ui"] = _ui6
    return True


def _post_config_side_effects(data):
    """v1.0.788：/config 保存后的副作用（自 post_config 内联块提升）。
    原内联块把 post_config 撑到 >100 行被巨型函数棘轮拦；行为不变：
    ① 全局热键组合键改完 → 立即重注册（卸旧+注新），不等重启/主窗重挂；
    ② 高亮边框配置改完 → 主动失效守护线程 1.5s 配置缓存（下一 tick ≤0.35s 生效）。"""
    if "toggle_hotkey" in data:
        try:
            from desktop import close_guard as _cg_hk
            _cg_hk.apply_toggle_hotkey_change()
        except Exception as _e:  # noqa: BLE001 - 重注册失败不该让保存变 500
            log_event(f"[warn] 热键变更即时重注册失败（下次主窗重挂时生效）：{_e}")
    # v1.0.807：迷你输入条——开关或热键改完立即生效，不等重启。
    # 热键重注册必须投递到泵线程（RegisterHotKey 绑定调用线程，HTTP 线程注册 = 白注册）。
    # v1.0.809：主题变了要通知原生小窗换色（它们读 config，不读 localStorage）。
    if "dark_mode" in data:
        _dark = bool(data.get("dark_mode"))
        try:
            from desktop import quick_input as _qi_t
            _qi_t.apply_theme(_dark)
        except Exception as _e:  # noqa: BLE001 - 换色失败不该让保存变 500
            log_event(f"[warn] 迷你输入条主题切换失败（下次唤出时自动校准）：{_e}")
        # v1.0.815：角落提示条不再是自绘窗口（改转发 Windows 原生通知），没有换色入口。
        try:
            from desktop import reply_popup as _rp_t
            _rp_t._apply_theme(_dark)   # noqa: SLF001
        except Exception as _e:  # noqa: BLE001
            log_event(f"[warn] 回复浮窗主题切换失败（下次弹出生效）：{_e}")
    if "quick_input" in data or "quick_input_hotkey" in data:
        try:
            from desktop import quick_input as _qi
            # v1.0.830：开关关掉要**立即收口**——卸热键+停线程+销毁窗。
            # 旧代码只走 ensure_started()（开着才建窗），关掉时什么都不做：
            # 热键仍注册着（按下无反应但组合键被占用，别的软件用不了）、
            # 泵线程照跑。stop() 幂等（stop 标志 + UnregisterHotKey + DestroyWindow）。
            if "quick_input" in data and not bool(data.get("quick_input")):
                _qi.stop()
            elif _qi.ensure_started():
                _qi.request_rehook()
        except Exception as _e:  # noqa: BLE001 - 即时生效失败不该让保存变 500
            log_event(f"[warn] 快速输入配置即时生效失败（重启后生效）：{_e}")
    if any(k in data for k in ("cdp_highlight", "cdp_highlight_color",
                               "cdp_highlight_width")):
        try:
            import bridge as _wb_hl
            _wb_hl.highlight_config_changed()
        except Exception as _e:  # noqa: BLE001 - 通知失败不该让保存变 500
            log_event(f"[warn] 高亮边框配置失效通知失败（忽略）：{_e}")


def _validate_webhook_url(url):
    """v1.0.800（P1-10 第 4 项）：webhook 写入点 SSRF 校验（自 post_config 抽出，
    防巨函棘轮）。webhook 是本软件会**主动 POST** 的目标（services/event_notify 的
    待审批/事件通知），此前只截长度、不校验地址，指向内网/本机即 SSRF（内网 OA 探测、
    127.0.0.1:8787 自调本机 API、169.254.169.254 云元数据）。
    复用项目既有口径 agent_tools.executors._is_safe_public_url（v1.0.660 H5：http(s)
    白名单 + 本机名/本机关键端口硬拒 + 解析后**每个** IP 必须公网，范围与
    fetch_webpage 完全一致，不另起一套）。空串=不修改（v1.0.616 语义），不走校验。
    返回 ""＝通过；否则返回面向用户的拒绝原因串（post_config 转 400）。"""
    if not url:
        return ""
    from agent_tools.executors import _is_safe_public_url
    ok, why = _is_safe_public_url(url)
    if ok:
        return ""
    return ("webhook 地址未通过安全校验（%s）：群机器人地址必须是"
            "公网 http(s) 地址（如 https://qyapi.weixin.qq.com/…），"
            "禁止本机/内网/保留地址" % why)


@bp.route("/config", methods=["POST"])
def post_config():
    data = request.get_json(force=True, silent=True) or {}
    # v1.0.555（P0-10）：load→改→save 改 update_config 锁内事务——原无整体锁，
    # 自修复体检/启动绑定持 cfg 跨分钟级操作的场景下，用户在设置页保存的模型/
    # 连接器/功能开关会被陈旧快照静默回滚。
    # 判断模型 id 校验需要读 models——放事务内（fresh cfg），失败返回 400。
    def _mutate(cfg):
        return _mutate_config(cfg, data)

    # v1.0.664：枚举校验必须放在 update_config **之外**——update_config 对 mutate 抛出的
    # 任何异常只记日志并返回 False（→ 500），_ConfigBadRequest 会被吞掉。这里沿用同一
    # 异常类型，但由本函数自己捕获，保证非法三态真的回 400。
    try:
        if "close_action" in data and data.get("close_action") not in (None, "", "minimize", "exit"):
            raise _ConfigBadRequest("关闭窗口行为只能是空 / minimize / exit")
        _wh_err = _validate_webhook_url(str(data.get("webhook") or "").strip())   # v1.0.800：webhook 写入点 SSRF 校验（口径见 _validate_webhook_url）
        if _wh_err:
            raise _ConfigBadRequest(_wh_err)
        # v1.0.788（P2-9）：非空组合键必须可解析（空串=关闭，放行）
        if "toggle_hotkey" in data and str(data.get("toggle_hotkey") or "").strip():
            from desktop.close_guard import parse_hotkey
            if parse_hotkey(str(data.get("toggle_hotkey"))) is None:
                raise _ConfigBadRequest(
                    "全局热键只支持 Ctrl+Alt+单键（可选 Shift；单键 = 字母/数字/Space/F1-F12），留空 = 关闭")
        # v1.0.807：迷你输入条热键同款校验（空串=回默认，故空串放行）
        if "quick_input_hotkey" in data and str(data.get("quick_input_hotkey") or "").strip():
            from desktop.close_guard import parse_hotkey
            if parse_hotkey(str(data.get("quick_input_hotkey"))) is None:
                raise _ConfigBadRequest(
                    "快速输入热键只支持 Ctrl+Alt+单键（可选 Shift；单键 = 字母/数字/Space/F1-F12），留空 = 恢复默认 Ctrl+Alt+K")
        # v1.0.801：hall_model_ids 类型校验必须在事务外——_mutate 里抛的
        # _ConfigBadRequest 会被 update_config 吞掉转 500（与 close_action 同款坑）
        if "hall_model_ids" in data and not isinstance(data.get("hall_model_ids"), list):
            raise _ConfigBadRequest("hall_model_ids 必须是列表")
        ok = update_config(_mutate)
    except _ConfigBadRequest as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    if not ok:
        return jsonify({"ok": False, "error": "保存失败：配置写入异常（详见日志）"}), 500
    _post_config_side_effects(data)   # v1.0.788：热键重注册 + 高亮边框缓存失效（见函数 docstring）
    return jsonify({"ok": True})


@bp.route("/usage/summary")
def usage_summary():
    """Token 用量统计（v1.0.252）：聚合 dist/logs/usage_YYYYMM.jsonl 独立存档。"""
    try:
        days = int(request.args.get("days", 14))
    except (TypeError, ValueError):
        days = 14
    from services import usage_stats
    return jsonify(usage_stats.summary(days))


@bp.route("/usage/goal")
def usage_goal():
    """按目标聚合的 Token 用量（v1.0.781 目标级成本归属）：
    读同一份 usage_YYYYMM.jsonl，按 goal 字段分组；老记录无该字段归「未归属」桶。"""
    try:
        days = int(request.args.get("days", 14))
    except (TypeError, ValueError):
        days = 14
    from services import usage_stats
    return jsonify(usage_stats.goal_summary(days))


@bp.route("/usage/cost", methods=["GET", "POST"])
def api_usage_cost():
    """v1.0.788（P2-7）：成本单价（元/1K tokens 混合价）。
    GET 回显；POST {"per_1k": 数字} 保存（0=关闭成本估算；钳 0~1000）。"""
    if request.method == "GET":
        try:
            v = float(load_config().get("usage_cost_per_1k") or 0)
        except (TypeError, ValueError):
            v = 0.0
        return jsonify({"ok": True, "per_1k": max(0.0, v)})
    data = request.get_json(force=True, silent=True) or {}
    try:
        v = float(data.get("per_1k") or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "per_1k 必须是数字（元/1K tokens，0=关闭）"}), 400
    v = max(0.0, min(1000.0, v))
    if not update_config(lambda c: (c.__setitem__("usage_cost_per_1k", v), True)[1]):
        return jsonify({"ok": False, "error": "保存失败：配置写入异常（详见日志）"}), 500
    log_event("[usage] 成本单价已保存：%.6f 元/1K tokens（0=关闭）" % v)
    return jsonify({"ok": True, "per_1k": v})


@bp.route("/audit/progress")
def audit_progress():
    """后台批审进度（v1.0.523-6）：前端进度条轮询。"""
    from services import batch_flow
    return jsonify(batch_flow.background_progress())


@bp.route("/audit/abort", methods=["POST"])
def audit_abort():
    """中止后台批审（v1.0.537）：当前单据跑完后停止，已处理结果出报告，剩余可 resume。"""
    from services import batch_flow
    return jsonify(batch_flow.request_audit_abort())


@bp.route("/audit/resume", methods=["POST"])
def audit_resume():
    """续跑剩余批审（v1.0.540）：从断点接续（跳过已完成项），后台执行。"""
    from services import batch_flow
    return jsonify(batch_flow.start_background_audit(port=None, mode="resume"))


@bp.route("/audit/recheck")
def audit_recheck_queue():
    """复验队列（v1.0.788 P0-3）：最近一轮全量口径里的非 green 项（红/待定）。
    看板据此显示「待复验 N」；数据源=判定历史 runs[-1]（复验轮已写回全量口径）。"""
    from services import batch_flow
    return jsonify(batch_flow.recheck_queue())


@bp.route("/audit/recheck/run", methods=["POST"])
def audit_recheck_run():
    """复验执行（v1.0.788 P0-3）：只重跑上一轮非 green 项（mode="retry"），后台执行。
    机构重新上传附件后点一下即可复查，30 秒级而非全量 3 分钟。"""
    from services import batch_flow
    return jsonify(batch_flow.start_background_audit(port=None, mode="retry"))


@bp.route("/asr/status")
def asr_status():
    """语音转写引擎状态（v1.0.536 组件化）：三态 installed/missing/False + 安装进度。"""
    from services import asr
    return jsonify({"available": asr.asr_available(),
                    "installed": asr.component_installed(),
                    # v1.0.611：把「装好了却加载失败」的真实原因透出去，界面不再只有一句转写失败
                    "last_error": asr.last_error(),
                    "progress": asr.install_progress()})


@bp.route("/asr/install", methods=["POST"])
def asr_install():
    """安装/重装语音组件（v1.0.545）：pypi wheel 下载解压到 产物库/组件/asr/。
    已安装时允许重装（修复旧组件缺依赖——v1.0.544 教训：手挑清单漏 tqdm 被标记
    「假成功」，重装 = staging 完整替换）。"""
    from services import asr
    return jsonify(asr.install_component())


@bp.route("/asr/transcribe", methods=["POST"])
def asr_transcribe():
    """语音转文字（v1.0.523-5）：multipart 音频 → 文本。
    录音在浏览器本地产生、模型本地推理——音频不外发。"""
    from services import asr
    f = request.files.get("audio")
    if f is None or not f.filename:
        return jsonify({"ok": False, "error": "未收到音频文件"}), 400
    ext = (f.filename.rsplit(".", 1)[-1] or "webm").lower()[:5]
    # v1.0.614：体积判定要在读之前。原来 `data = f.read()` 之后才在 transcribe_bytes 里
    # 判 20MB —— 超大文件会先整块进内存再被拒（Werkzeug 虽会落盘中转，但 read() 一把梭）。
    _cl = f.content_length or 0
    if _cl and _cl > 20 * 1048576:
        return jsonify({"ok": False, "error": "音频过大（>20MB），请说短一点"}), 413
    data = f.read(20 * 1048576 + 1)
    if len(data) > 20 * 1048576:
        return jsonify({"ok": False, "error": "音频过大（>20MB），请说短一点"}), 413
    text, info = asr.transcribe_bytes(data, ext=ext)
    if text is None:
        return jsonify({"ok": False, "error": str(info)}), 500
    return jsonify({"ok": True, "text": text, "info": info})


# ---------- 任务运行看板（v1.0.523-2） ----------
_DASH_CACHE = {"ts": 0.0, "data": None}
# v1.0.616（审查 P2）：读写都要锁。同文件的 _MODEL_PROBE 早就有锁，这里却是裸的——
# `jsonify(_DASH_CACHE["data"])` 序列化途中被另一个请求的写线程改写，能撞出
# "dictionary changed size during iteration" 的 500（Flask 是 threaded=True）。
_DASH_LOCK = threading.Lock()


@bp.route("/dashboard")
def dashboard():
    """任务运行看板聚合（v1.0.523-2）：定时任务/会话/知识库/今日用量四块。
    60s 缓存（前端打开工作台拉一次，不做实时轮询，数据半静态）。"""
    with _DASH_LOCK:
        _hit = _DASH_CACHE["data"]
        if _hit is not None and time.time() - _DASH_CACHE["ts"] < 60:
            return jsonify(_hit)
    out = {"schedules": {}, "conversations": {}, "kb": {}, "usage_today": {}}
    today = time.strftime("%Y-%m-%d")
    # 1) 定时任务：清单 + 今日运行成败计数（last_result 无结构化历史，取"最后一次"口径）
    try:
        from services import scheduler
        items = scheduler.list_schedules() or []
        s = {"total": len(items), "enabled": sum(1 for x in items if x.get("enabled")),
             "ran_today": 0, "failed_last": 0, "running_now": 0, "items": []}
        for x in items:
            lr = str(x.get("last_run") or "")
            if lr.startswith(today):
                s["ran_today"] += 1
            if x.get("running"):
                s["running_now"] += 1
            res = str(x.get("last_result") or "")
            # v1.0.614：判据落到结构化字段 last_status（scheduler._run_one 现在会回
            # ok/timeout/blocked/error）。原来只嗅"异常|失败"字样，超时中止的文案里
            # 根本没这两个词 → 超时被算成成功。老记录没这个字段时才回落字样判定。
            st = str(x.get("last_status") or "")
            if lr and (st in ("timeout", "blocked", "error")
                       or (not st and res and ("异常" in res or "失败" in res))):
                s["failed_last"] += 1
            if lr:
                s["items"].append({"name": x.get("name") or x.get("id", ""),
                                   "last_run": lr, "last_result": res[:60],
                                   "last_status": st or "unknown"})
        s["items"].sort(key=lambda x: x["last_run"], reverse=True)
        out["schedules"] = s
    except Exception as e:  # noqa: BLE001
        out["schedules"] = {"error": str(e)[:120]}
    # 2) 会话统计：总数 + 今日新增（按文件 mtime）
    try:
        from services.conversations import conv_dir
        d = conv_dir()
        total, today_new = 0, 0
        for n in os.listdir(d):
            if not n.endswith(".json"):
                continue
            total += 1
            try:
                if time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(os.path.join(d, n)))) == today:
                    today_new += 1
            except OSError:
                continue
        out["conversations"] = {"total": total, "today": today_new}
    except Exception as e:  # noqa: BLE001
        out["conversations"] = {"error": str(e)[:120]}
    # 3) 知识库规模：各分类 md 文件计数
    try:
        kb_root = os.path.join(workspace_root(), "知识库")
        by_dir, total = {}, 0
        if os.path.isdir(kb_root):
            for sub in os.listdir(kb_root):
                p = os.path.join(kb_root, sub)
                if not os.path.isdir(p) or sub.startswith("."):
                    continue
                cnt = 0
                for root, _dirs, files in os.walk(p):
                    cnt += sum(1 for f in files if f.lower().endswith((".md", ".txt")))
                if cnt:
                    by_dir[sub] = cnt
                    total += cnt
        out["kb"] = {"total": total, "by_dir": by_dir}
    except Exception as e:  # noqa: BLE001
        out["kb"] = {"error": str(e)[:120]}
    # 4) 今日用量（复用 usage_stats 聚合，days=1）
    try:
        from services import usage_stats
        out["usage_today"] = usage_stats.summary(1).get("today", {})
    except Exception as e:  # noqa: BLE001
        out["usage_today"] = {"error": str(e)[:120]}
    # 5) 批审历史趋势（v1.0.540：最近 5 轮判定摘要，台账/月报判定.json）
    try:
        from services import batch_flow
        out["audit_history"] = batch_flow.audit_history(5)
        out["audit_resumable"] = bool(batch_flow._load_progress())
    except Exception as e:  # noqa: BLE001
        out["audit_history"] = []
        out["audit_resumable"] = False
        # v1.0.619（审查③）：原实现 `except Exception as e` 里的 e 从不使用、也不记日志——
        # 界面只显示"没有批审历史"，分不清"真没跑过"还是"读挂了"（月报进度.json 坏了、
        # batch_flow 导入失败都会长这样）。错误原文进 payload + 日志各留一份。
        out["audit_history_error"] = type(e).__name__ + ": " + str(e)[:120]
        log_event(f"[dashboard] 批审历史/断点读取失败：{type(e).__name__}: {e}")
    with _DASH_LOCK:
        _DASH_CACHE["ts"] = time.time()
        _DASH_CACHE["data"] = out
    return jsonify(out)


@bp.route("/usage/clear", methods=["DELETE", "POST"])
def usage_clear():
    """清空 Token 用量统计（v1.0.270）：删除全部 dist/logs/usage_*.jsonl 存档。"""
    from services import usage_stats
    r = usage_stats.clear()
    log_event(f"[usage] 用量统计已清空：{r['records']} 条记录 / {r['removed']} 个月度文件")
    return jsonify({"ok": True, **r})


@bp.route("/quick_links", methods=["POST"])

def post_quick_links():
    """保存左侧栏「快捷入口」可编辑列表（持久化到 config.json 的 quick_links）。"""
    data = request.get_json(force=True, silent=True) or {}
    links = data.get("quick_links")
    if not isinstance(links, list):
        return jsonify({"ok": False, "error": "quick_links 必须是数组"}), 400
    cleaned = []
    for it in links:
        if not isinstance(it, dict):
            continue
        cleaned.append({
            "id": str(it.get("id", "")),
            "icon": str(it.get("icon", "🔗")),
            "name": str(it.get("name", "")),
            "prompt": str(it.get("prompt", "")),
            # v1.0.249：即发（点击直接执行）与自动续跑（auto_loop，考试未过自动开新会话）
            "auto_send": bool(it.get("auto_send", False)),
            "auto_loop": bool(it.get("auto_loop", False)),
        })
    # v1.0.555（P0-10）：update_config 事务——原 load→改→save 无整体锁，
    # 与其它设置项并发保存时互相覆盖。
    if not update_config(lambda cfg: (cfg.__setitem__("quick_links", cleaned), True)[1]):
        return jsonify({"ok": False, "error": "保存失败：配置写入异常（详见日志）"}), 500
    return jsonify({"ok": True, "quick_links": cleaned})

def _quick_agent_gen(msgs, cfg, model):
    """快捷入口 AI 生成流：快捷入口 result 清洗，其余走共用生成器（routes.templates._agent_gen）。"""
    def _on_result(res):
        if isinstance(res, list) and res:
            cleaned = []
            for it in res[:8]:
                if not isinstance(it, dict):
                    continue
                nm = str(it.get("name") or "").strip()[:40]
                if not nm:
                    continue
                cleaned.append({
                    "id": "q" + uuid.uuid4().hex[:10],
                    "icon": (str(it.get("icon") or "🔗").strip() or "🔗")[:8],
                    "name": nm,
                    "prompt": str(it.get("prompt") or ""),
                })
            if cleaned:
                yield {"type": "result", "links": cleaned}

    return _agent_gen(msgs, cfg, model, sys_prompt=_QUICK_AGENT_SYSTEM,
                      schema_name="quick_links_gen_reply",
                      result_schema={"type": ["array", "null"], "items": {"type": "object",
                          "properties": {"name": {"type": "string"}, "icon": {"type": "string"},
                                         "prompt": {"type": "string"}},
                          "required": ["name", "icon", "prompt"]}},
                      on_result=_on_result)


@bp.route("/quick_links/agent/chat", methods=["POST"])
def api_quick_links_agent_chat():
    """快捷入口 AI 生成：无状态聊天（前端每次全量传 messages），SSE 返回 token/options/result/error/done。"""
    data = request.get_json(force=True, silent=True) or {}
    return _run_agent_chat_endpoint(data, _quick_agent_gen)

# v1.0.407 修复：v1.0.402 拆分时此处遗留孤儿装饰器 @bp.route("/models") GET（函数体已
# 搬去 b_models），它把下方 api_rules 错误注册到 GET /api/models——模型管理页 GET /api/models
# 被规则模块列表遮蔽，前端 loadModels 拿到 {"modules":[...]}，模型列表/添加全部失效。
# 现删除孤儿装饰器，GET /api/models 回归 b_models.get_models（POST 本就正常）。
# v1.0.779（用户确认）：/api/rules/check + /api/rules/list 已删——仓内零消费的 HTTP
# 直判入口（v1.0.94 为外部脚本调试预留）。判定引擎本体 services/rule_check.py 保留：
# agent 工具 run_rule_check 走进程内直调（agent_tools/executors.py），与 HTTP 无关。
# 复活条件：真出现外部消费方时按 test_route_map._DEAD_MUST_STAY_DEAD 的口径更新。

# 管理员模式解锁的系统级能力（普通模式下这些操作会被 Windows 直接拒绝 Access Denied）：
#   ① 系统级命令与服务（sc 创建服务、修改 hosts、系统配置类命令）
#   ② 写入系统保护目录（Program Files / Windows 下自更新、部署文件；仍受安全中心审批约束）
#   ③ HKLM 全机注册表（全机自启、系统级配置）
#   ④ 系统级计划任务（schtasks /ru SYSTEM）
# 安全边界：管理员模式不改变安全中心审批流程——危险命令仍走 block/ask，fail-closed 不变。

def _is_admin_now():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


@bp.route("/doctor", methods=["GET"])
def api_doctor():
    """v1.0.788（P1-5）一键自诊：聚合各子系统状态成单页报告（报告可一键复制）。"""
    from services.doctor import run
    return jsonify(run())


# ---------------- v1.0.788（P1-6）：迁移包（换机/备份 配置+经验+技能+知识库） ----------------
@bp.route("/migration/export", methods=["POST"])
def api_migration_export():
    """导出迁移包：zip 落 产物库/系统/迁移包/，含 config（路径归一 <HOME>）/经验/技能/知识库树。"""
    from services import migration_pack
    r = migration_pack.export_pack()
    if r.get("ok"):
        log_event("[migration] 迁移包已导出：%s（%s KB）"
                  % (os.path.basename(r.get("path") or ""), r.get("size_kb")))
    return jsonify(r), (200 if r.get("ok") else 500)


@bp.route("/migration/import", methods=["POST"])
def api_migration_import():
    """导入迁移包：{"path": zip 路径, "conflict": "skip"|"overwrite"}。
    overwrite 覆盖前一律时间戳备份（保留 3 份）；skip 本地已有优先。"""
    data = request.get_json(force=True, silent=True) or {}
    path = str(data.get("path") or "").strip()
    conflict = str(data.get("conflict") or "skip")
    if not path:
        return jsonify({"ok": False, "error": "迁移包文件路径（path）必填"}), 400
    if conflict not in ("skip", "overwrite"):
        return jsonify({"ok": False, "error": "conflict 只能是 skip 或 overwrite"}), 400
    from services import migration_pack
    r = migration_pack.import_pack(path, conflict=conflict)
    log_event("[migration] 导入完成（%s）：ok=%s%s" % (
        conflict, r.get("ok"),
        "" if r.get("ok") else "  错误=" + str(r.get("error"))[:200]))
    return jsonify(r), (200 if r.get("ok") else 400)


@bp.route("/admin/status", methods=["GET"])
def api_admin_status():
    """管理员模式状态：当前是否以管理员运行 + 是否可提权（frozen exe 才能自我提权重启）。"""
    return jsonify({"ok": True, "is_admin": _is_admin_now(),
                    "elevatable": os.name == "nt" and bool(getattr(sys, "frozen", False)),
                    "exe": sys.executable if getattr(sys, "frozen", False) else "",
                    # v1.0.655（B6）：并入原 /admin/task_status 的 armed（自举任务是否
                    # 已注册，前端决定重启走哪条链）——查询侧零成本，省一个端点。
                    "armed": _task_armed()})


@bp.route("/attention/ping", methods=["POST"])
def api_attention_ping():
    """v1.0.804（用户："弹窗需要用户提权或者批准这类操作，软件缩小在任务栏没有提示"）。

    前端在**需要用户处理**的弹窗挂出来时调一次（审批 / ask_user / 技能安装 / 技能源导入）：
    窗口不在前台 → 任务栏闪烁 + 系统 Toast；在前台则什么都不做（弹窗自己会跳出来）。
    幂等且不阻塞——前端 fire-and-forget，绝不 await，提醒失败也不影响弹窗。

    body: {title?, msg?}（都可省，走默认文案）。"""
    d = request.get_json(force=True, silent=True) or {}
    try:
        from desktop import attention
        res = attention.ping(str(d.get("title") or "需要你确认")[:60],
                             str(d.get("msg") or "有一个操作正在等你批准或选择")[:180])
        return jsonify({"ok": True, **res})
    except Exception as e:  # noqa: BLE001
        # 提醒是旁路，异常也必须 200——前端不该因为这个弹错误提示
        log_event(f"[attention] 提醒通道异常（忽略）：{e}")
        return jsonify({"ok": True, "skipped": "异常已降级"})


@bp.route("/toast-tip", methods=["POST"])
def api_toast_tip():
    """弱提醒通道（v1.0.805 建，v1.0.815 改为转发 Windows 原生通知）。

    v1.0.815（用户原话）：「这个通知取消 保留win自带的通知」——用户附了两张截图：
    一张是 Fisheep 自绘的右下角小窗（品牌行 +「任务停住了」），一张是 Windows 通知
    中心里已经堆了 +19 条系统通知。同一件事报两遍，用户明确要留系统的、去掉自绘的。

    所以本路由的**语义没变**（还是发一条弱提醒），变的只是送达通道：
    `desktop.toast_tip.show` 现在是个转发壳，内部走 `core.notify.native_toast`。

    与 /attention/ping 的分工仍是硬性的：
      · /attention/ping —— 强提醒（审批/选择/技能确认）：闪任务栏 + 系统 Toast，
        因为用户必须回来点按钮，漏掉任务就卡住；
      · /toast-tip（本路由）—— 弱提醒（信息类）：不点也不影响任务推进。

    body: {title?, msg?}。永远返回 200——提醒是旁路，前端 fire-and-forget，
    不该因为它弹错误提示。"""
    d = request.get_json(force=True, silent=True) or {}
    try:
        from desktop import toast_tip
        # v1.0.825：skip_if_popup=true 且浮窗可见（有内容在显示）→ 跳过系统通知。
        # 同一件事报两遍（浮窗里一份、通知中心一份）是 v1.0.815 用户明确嫌弃过的；
        # 收尾钩子现在浮窗、通知两头都发，浮窗开着时通知就是重复的那份。
        # 判据用 pending_count()（content 在=浮窗在），不查窗口可见性——窗口句柄
        # 在泵线程手里，HTTP 线程读它有竞态；content 是锁保护的。
        if d.get("skip_if_popup"):
            try:
                from desktop import reply_popup as _rp
                if _rp.pending_count() > 0:
                    return jsonify({"ok": True, "shown": False,
                                    "skipped": "浮窗可见，跳过系统通知"})
            except Exception as _e:  # noqa: BLE001
                log_event(f"[toast-tip] 查浮窗状态失败（照发通知）：{_e}")
        # force=true：跳过 ui.corner_tip 开关（只给「测试一次」按钮用——用户把开关
        # 关掉后仍需要能验证这条通道本身是不是好的，否则关了就没法排查）
        ok = toast_tip.show(str(d.get("title") or "Fisheep")[:60],
                            str(d.get("msg") or "")[:200],
                            force=bool(d.get("force")))
        return jsonify({"ok": True, "shown": bool(ok),
                        "enabled": bool(toast_tip.enabled())})
    except Exception as e:  # noqa: BLE001
        log_event(f"[toast-tip] 路由异常（忽略）：{e}")
        return jsonify({"ok": True, "shown": False, "skipped": "异常已降级"})


@bp.route("/quick-input/state", methods=["GET"])
def api_quick_input_state():
    """v1.0.807：迷你输入条状态——设置页读它渲染开关/热键，前端据此决定要不要轮询。

    ready 的语义是「窗口建好且热键注册成功」：为 False 时前端仍可轮询（设置页的
    「测试一次」会 force 唤出），但界面要提示「热键没注册上（可能被别的软件占用）」。
    """
    try:
        from desktop import quick_input
        return jsonify({"ok": True, "enabled": bool(quick_input.enabled()),
                        "ready": bool(quick_input.is_ready()),
                        "hotkey": quick_input.hotkey_spec(),
                        "default_hotkey": quick_input.default_hotkey(),
                        "pending": quick_input.pending_count()})
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 状态读取异常（降级为不可用）：{e}")
        return jsonify({"ok": True, "enabled": False, "ready": False,
                        "hotkey": "", "default_hotkey": "", "pending": 0})


@bp.route("/quick-input/poll", methods=["GET"])
def api_quick_input_poll():
    """v1.0.807：前端轮询取走原生输入条收下的文本（一次取走全部，取完即清）。

    为什么用轮询而不是后端主动推送：输入条是**原生窗口**，它和网页之间没有 SSE
    通道（那需要主窗可见，恰恰是本功能要绕开的场景）。前端本来就有一条可见性感知
    的轮询链（12-init.js），这里只是多挂一条低频 GET，实现最省、失败面最小。

    v1.0.825 响应升级（老字段全保留）：
      · items 从 [str] 变为 [{text, pane}]——pane 是浮窗追问时记下的目标会话，
        前端据此把话发到**那个会话**而不是当前视图；pane=null 按老行为派发。
      · nav：用户点了浮窗「开 主界面」时记下的目标会话（取走即清），前端
        switchConv 定位过去——原来按钮只唤主窗，落在哪个会话全凭运气。
      · popup_conv：浮窗当前显示的会话（侧栏「⌨ 小窗对话」段打「浮窗中」标记）。

    永远 200——轮询失败不该刷错误提示。
    """
    try:
        from desktop import quick_input
        items = quick_input.drain_items()
        nav = None
        popup_conv = None
        try:
            from desktop import reply_popup as _rp
            nav = _rp.take_nav()          # 取走即清：只跳一次
            popup_conv = _rp.current_conv()
        except Exception as _e:  # noqa: BLE001
            log_event(f"[quick-input] 读浮窗联动状态失败（忽略）：{_e}")
        return jsonify({"ok": True, "items": items,
                        "nav": nav, "popup_conv": popup_conv,
                        "pending": quick_input.pending_count()})
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 轮询异常（本次空返回）：{e}")
        return jsonify({"ok": True, "items": [], "nav": None,
                        "popup_conv": None, "pending": 0})


@bp.route("/quick-input/popup", methods=["POST"])
def api_quick_input_popup():
    """v1.0.807：设置页「试一下」——主动唤出输入条（force 跳过忙保护）。

    用户是自己按的按钮，不存在「抢焦点打断自动化」的意外，所以 force=True。
    """
    try:
        from desktop import quick_input
        shown = bool(quick_input.popup(force=True))
        return jsonify({"ok": True, "shown": shown,
                        "ready": bool(quick_input.is_ready()),
                        "hotkey": quick_input.hotkey_spec()})
    except Exception as e:  # noqa: BLE001
        log_event(f"[quick-input] 唤出异常（忽略）：{e}")
        return jsonify({"ok": True, "shown": False, "skipped": "异常已降级"})


@bp.route("/reply-popup", methods=["POST"])
def api_reply_popup():
    """v1.0.810 建，v1.0.811 升级为**对话浮窗**。

    用户需求演进：
      v1.0.810「小窗输入以后出现小浮窗界面进行回复  浮窗可以有按钮转到软件主页面」
      v1.0.811「浮窗加在这里 这里输入完以后自动展开浮窗显示对话」（截图：浮窗就在
        迷你输入条正下方、同宽）

    所以现在的语义是：迷你输入条**提交那一刻**就把「我说的 + 正在处理」投进来，
    浮窗立刻在输入条下方展开；agent 边生成边用新的 turns 覆盖同一份内容，答完
    再投一次终稿。用户不必等答完才看到东西。

    body:
      {turns:[{role:"user"|"agent", text:"…"}], title?, ttl?, anchor?}
      {msg:"…"}  ← 兼容 v1.0.810 的单条回复写法（等价于一段 agent）
    anchor 缺省时后端**自己取迷你输入条的窗口矩形**——前端在浏览器里拿不到原生
    窗口坐标，让后端现取比让前端传更可靠（前端传的可能是过期的）。

    v1.0.825 新增 body 字段：
      conv:   本次对话的 paneKey（conv_<id>/scratch）——点「开 主界面」时前端
              要定位到这个会话；侧栏「浮窗中」标记也读它。
      status: 显式状态 queued/interjected/paused（排队/插队发生在开跑之前，
              is_pending 判不出来；paused 是轮次上限，文案与通知三态对齐）。

    永远返回 200——浮窗是旁路，不该因为它弹错误提示。
    """
    d = request.get_json(force=True, silent=True) or {}
    try:
        # v1.0.830：浮窗是迷你输入条的伴生功能——开关关了就不弹。
        # 旧代码无条件 show()：用户关掉 quick_input 后，前端 800ms 推送循环
        # 仍会把任务正文弹成浮窗（还连带 toast 的 skip_if_popup 误判「浮窗在」
        # 而跳过系统通知，两头落空）。守卫放路由层：前端不用改，后端一处收口。
        from desktop import quick_input as _qi_gate
        if not _qi_gate.enabled():
            return jsonify({"ok": True, "shown": False,
                            "skipped": "迷你输入条已关闭，浮窗随之停用"})
        from desktop import reply_popup
        turns = d.get("turns")
        anchor = d.get("anchor") or _qi_window_rect()
        title = str(d.get("title") or "Fisheep")[:60]
        try:
            ttl = float(d.get("ttl") or 0) or reply_popup.DEFAULT_TTL
        except (TypeError, ValueError):
            ttl = reply_popup.DEFAULT_TTL
        ok = reply_popup.show(title, d.get("msg"), ttl=ttl,
                              turns=turns, anchor=anchor,
                              conv=d.get("conv"), status=d.get("status"))
        n = len(reply_popup.normalize_turns(turns)) if turns else (1 if d.get("msg") else 0)
        return jsonify({"ok": True, "shown": bool(ok), "turns": n,
                        "anchored": bool(anchor)})
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 路由异常（忽略）：{e}")
        return jsonify({"ok": True, "shown": False, "skipped": "异常已降级"})


def _qi_window_rect():
    """迷你输入条当前窗口矩形 (l,t,r,b)；拿不到返回 None（浮窗退回右下角）。

    为什么由后端取：浮窗要贴在输入条正下方，而坐标只有原生窗口自己知道。前端是
    网页，拿不到别的原生窗口的位置，也不该为此再开一条接口。
    """
    try:
        from desktop import quick_input
        return quick_input.window_rect()
    except Exception as e:  # noqa: BLE001
        log_event(f"[reply-popup] 取输入条位置失败（浮窗按右下角摆）：{e}")
        return None


@bp.route("/onboarding", methods=["GET"])
def api_onboarding_get():
    """v1.0.808：首次使用教程（含快捷键速查）。

    用户原话：「快捷键介绍要加入软件第一次使用教程里面让用户知悉」。
    返回 {ok, seen, hotkeys:[{keys,label,note}], quick_input_enabled}。

    热键清单**从真实配置读**（ui.toggle_hotkey / ui.quick_input_hotkey）而不是写死
    一串字面量：用户改过热键后教程必须显示改后的值，否则教程本身就在误导人。
    Ctrl+Alt+S（停止所有任务）是硬编码内置、不可配的，所以直接给常量。
    """
    try:
        cfg = load_config()
        ui = cfg.get("ui") if isinstance(cfg.get("ui"), dict) else {}
        # 唤窗热键：空串=关闭（与 close_guard._current_toggle_spec 同口径）
        toggle = ui.get("toggle_hotkey")
        toggle = "Ctrl+Alt+Space" if not isinstance(toggle, str) else toggle
        qi_hk = ui.get("quick_input_hotkey")
        qi_hk = qi_hk if (isinstance(qi_hk, str) and qi_hk.strip()) else "Ctrl+Alt+K"
        try:
            from desktop import quick_input as _qi
            qi_on = bool(_qi.enabled())
        except Exception:  # noqa: BLE001 - 状态读不到按默认（关）展示（v1.0.830 缺键=关）
            qi_on = False
        hotkeys = [
            {"keys": toggle or "（已关闭）", "label": "唤起 / 隐藏主窗口",
             "note": "" if toggle else "你在设置里关掉了这个热键"},
            {"keys": "Ctrl+Alt+S", "label": "停止所有正在跑的任务",
             "note": "固定内置，不可改"},
            {"keys": qi_hk, "label": "迷你输入条：不打开主窗，直接交代一句话",
             "note": "" if qi_on else "默认关闭，可在「设置 → 界面偏好」开启"},
        ]
        return jsonify({"ok": True, "seen": bool(ui.get("onboarding_seen")),
                        "hotkeys": hotkeys, "quick_input_enabled": qi_on})
    except Exception as e:  # noqa: BLE001
        log_event(f"[onboarding] 读取异常（降级为空清单）：{e}")
        return jsonify({"ok": True, "seen": True, "hotkeys": [],
                        "quick_input_enabled": False})


@bp.route("/onboarding", methods=["POST"])
def api_onboarding_post():
    """v1.0.808：标记首次使用教程已看过（ui.onboarding_seen），只弹一次。"""
    try:
        def _mut(cfg):
            _ui = cfg.get("ui")
            if not isinstance(_ui, dict):
                _ui = {}
            _ui["onboarding_seen"] = True
            cfg["ui"] = _ui
            return True
        update_config(_mut)
        return jsonify({"ok": True})
    except Exception as e:  # noqa: BLE001
        log_event(f"[onboarding] 标记已读失败（下次还会弹）：{e}")
        return jsonify({"ok": False})


@bp.route("/webui/open", methods=["POST"])
def api_webui_open():
    """v1.0.405（M6 死引用补齐）：用系统默认浏览器打开本机服务地址。
    背景：设置页「🌐 打开网页版」按钮调用的前端 openWebUI 与本端点此前都未实现
    （按钮点击 ReferenceError）。无头模式（WECOM_NO_GUI=1）下这也是标准入口。"""
    url = f"http://127.0.0.1:{APP_PORT}/"
    try:
        # v1.0.646：走 core/safe_open 收口（只放行 http(s) + 本机 host）
        ok, err = safe_open.open_url(url)
        if not ok:
            return jsonify({"ok": False, "error": err, "url": url}), 400
        return jsonify({"ok": True, "url": url})
    except Exception as e:  # noqa: BLE001
        log_event(f"[webui] 打开浏览器失败：{e}")
        return jsonify({"ok": False, "error": f"打开失败：{e}", "url": url}), 500


# ---------- v1.0.542 管理员重启·计划任务方案 ----------
_ADMIN_TASK = _branding.ADMIN_BOOTSTRAP_TASK   # 预授权自举任务（/sc once 占位，仅 /run 手动触发）
# v1.0.691 改名 Fisheep：两代旧自举任务名（WeComCompanion/Lingban 系）都要查
_LEGACY_ADMIN_TASKS = _branding.ALL_ADMIN_BOOTSTRAP_TASKS


def _admin_flag_path():
    return os.path.join(os.path.dirname(sys.executable), "产物库", "系统", "admin_respawn.flag")


def _schtasks(args, timeout=15):
    """schtasks 同步执行（普通权限），返回 (rc, stdout)。"""
    import subprocess as _sp
    r = _sp.run(["schtasks"] + args, capture_output=True, timeout=timeout,
                creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
    return r.returncode, (r.stdout or b"").decode("gbk", "ignore")


def _task_armed():
    """管理员自举任务是否已注册。新旧任务名都查（v1.0.680 改名兼容）。"""
    try:
        for _tn in (_ADMIN_TASK, *_LEGACY_ADMIN_TASKS):
            rc, _ = _schtasks(["/query", "/tn", _tn])
            if rc == 0:
                return True
        return False
    except Exception:  # noqa: BLE001
        return False


@bp.route("/admin/arm_task", methods=["POST"])
def api_admin_arm_task():
    """注册管理员重启自举任务（v1.0.542，**一次性 UAC**）。
    创建 /rl HIGHEST 的占位计划任务（仅 schtasks /run 手动触发，不自动跑）；
    之后「管理员模式重启」走 schtasks /run——预授权最高权限启动，**零 UAC、
    不经 runas（安全软件无从拦截）**。"""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return jsonify({"ok": False, "error": "仅打包版支持"}), 400
    exe = sys.executable
    # v1.0.652（审计 P1-16）：/tr 引号按 CommandLineToArgvW 语义转义。旧写法
    # `tr = '"exe" --admin-respawn'`（真实引号）再被 join 的 `"{}"` 包一层 →
    # `""C:\Program Files\...\exe" --admin-respawn"`——第二个引号即关闭引号态，
    # 空格处断词，/tr 只拿到 `C:\Program`（exe 在含空格路径时管理员重启静默失效；
    # 本机路径无空格从未暴露）。改与下方 autostart 同款 `\"` 转义：外层引号包裹时
    # \" 是字面引号，argv 值完整保留 `"exe 路径" --admin-respawn`。
    tr = '\\"{}\\" --admin-respawn'.format(exe)
    args = ["/create", "/f", "/tn", _ADMIN_TASK, "/tr", tr,
            "/sc", "once", "/st", "23:59", "/rl", "HIGHEST"]
    try:
        import ctypes
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteExW.restype = ctypes.c_int
        # SEE_MASK_NOASYNC 同步等 UAC；runas schtasks 创建最高权限任务（需管理员）
        rc = shell32.ShellExecuteW(None, "runas", "schtasks.exe",
                                   " ".join('"{}"'.format(a) if " " in a else a for a in args),
                                   None, 0)   # SW_HIDE
        if rc is None or int(rc) <= 32:
            return jsonify({"ok": False, "error": "UAC 被取消或创建失败"}), 400
        time.sleep(1.0)
        armed = _task_armed()
        if armed:
            log_event("[admin] 管理员重启自举任务已注册（此后重启零 UAC）")
            return jsonify({"ok": True, "hint": "已启用——之后「管理员模式重启」不再弹 UAC"})
        return jsonify({"ok": False, "error": "任务注册后未查询到（可能被安全软件拦截）"}), 500
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": f"注册失败：{e}"}), 500


@bp.route("/admin/restart", methods=["POST"])
def api_admin_restart():
    """以管理员模式重启软件（v1.0.542 计划任务方案）。
    前置：设置页一次性「启用管理员重启支持」（UAC 注册 /rl HIGHEST 自举任务，
    仅 schtasks /run 手动触发、不自动跑）。之后重启 = 写标志 + schtasks /run——
    预授权最高权限启动，**零 UAC、不经 runas**（安全软件无从拦截——v1.0.532/533
    两代 runas 链在用户机器上三次失败：cmd 中转被拦、直接 runas 也无痕迹）。
    看门狗保留：respawn 实例 20s 未起 → 托盘气泡归因。"""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return jsonify({"ok": False, "error": "仅打包版支持管理员模式重启；开发模式请以管理员身份运行 IDE/终端"}), 400
    if _is_admin_now():
        return jsonify({"ok": False, "error": "当前已经以管理员模式运行"}), 400
    if not _task_armed():
        return jsonify({"ok": False, "need_arm": True,
                        "error": "尚未启用管理员重启支持（需一次性 UAC 注册计划任务，之后零 UAC）"}), 400
    try:
        flag = _admin_flag_path()
        os.makedirs(os.path.dirname(flag), exist_ok=True)
        with open(flag, "w", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
        rc, out = _schtasks(["/run", "/tn", _ADMIN_TASK])
        if rc != 0:
            if os.path.isfile(flag):
                os.remove(flag)
            return jsonify({"ok": False, "error": f"计划任务触发失败（rc={rc}）：{out[:120]}"}), 500
        log_event("[admin] 管理员重启：计划任务已触发（预授权，无 UAC）；当前进程即将退出")
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": f"计划任务触发异常：{e}"}), 500

    def _quit_soon():
        time.sleep(0.8)   # 计划任务启动 onefile 解包需数秒，标志文件已核销（respawn 侧自删）
        try:
            from desktop import close_guard
            close_guard.remove_tray_icon()
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

    threading.Timer(0.1, _quit_soon).start()
    return jsonify({"ok": True, "hint": "已触发管理员模式重启（计划任务预授权，无 UAC）；若 20 秒内未出现会弹窗告知原因"})


# ---- 开机自启（v1.0.369）：HKCU Run 注册表开关，仅打包版（frozen exe）支持 ----
# PyInstaller onefile 下 sys.executable 指向用户真实运行的 exe（dist/Lingban.exe），
# 注册表值带引号包裹防空格路径被截断；开发模式（python backend.py）不支持——注册 python.exe 无意义。
# v1.0.373：支持「启动后隐藏主窗口」——注册表值追加 --minimized 启动参数，backend 启动时
# 检测该参数并 window.hide()（托盘常驻，从托盘菜单恢复）。
#
# v1.0.680（改名 WeComCompanion → Lingban）：**旧名要认**。
# 注册表 Run 的**值名**与计划任务的**任务名**都是产品标识，改名后老用户机器上
# 仍是旧名——若只查新名，"开机自启"开关会显示成"关闭"（用户以为功能坏了），
# 且老任务仍会拉起旧 exe（旧 exe 可能已被删 → 开机静默失败）。
# 因此：**读**时新旧都查（旧名命中即视为已开启），**写**时写新名并顺手清旧名
# （旧名留着会让开机跑旧 exe）。
AUTOSTART_NAME = _branding.AUTOSTART_VALUE
# v1.0.691 改名 Fisheep：两代旧值名/旧任务名（WeComCompanion/Lingban 系）都要读与清
LEGACY_AUTOSTART_NAMES = _branding.ALL_AUTOSTART_VALUES
_AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_AUTOSTART_HIDE_ARG = "--minimized"
_AUTOSTART_TASK = _branding.ADMIN_TASK              # v1.0.373：管理员模式自启动（计划任务，最高权限）
_LEGACY_AUTOSTART_TASKS = _branding.ALL_ADMIN_TASKS


def _admin_task_exists():
    """管理员自启动计划任务是否已创建（schtasks /query，普通权限可查）。

    v1.0.680（改名）：新旧任务名都查——改名过渡期老用户机器上仍是旧名任务，
    只查新名会让"管理员自启动"开关显示成关闭，且旧任务继续拉起旧 exe。
    """
    if os.name != "nt":
        return False
    try:
        import subprocess
        for _tn in (_AUTOSTART_TASK, *_LEGACY_AUTOSTART_TASKS):
            r = subprocess.run(["schtasks", "/query", "/tn", _tn],
                               capture_output=True, timeout=15,
                               creationflags=0x08000000 if os.name == "nt" else 0)
            if r.returncode == 0:
                return True
        return False
    except Exception:  # noqa: BLE001
        return False


def _shell_execute_w_runas(exe, params):
    """UAC 提权启动一个 exe 并传参。返回是否成功派发（rc>32）。

    v1.0.680：原本 _runas_schtasks 里直接改共享 shell32 的函数签名
    （ShellExecuteW.restype/argtypes）——**共享 windll 对象的签名是进程全局的**，
    并发改它会互踩（tests/unit/test_wecom_windows.py 的棘轮就是盯这件事）。
    现在把签名设置收敛到这一处，调用方不再各自改。
    """
    import ctypes
    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    shell32.ShellExecuteW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                      ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
    rc = shell32.ShellExecuteW(None, "runas", exe, params, None, 0)
    return rc is not None and int(rc) > 32


def _runas_schtasks(args):
    """UAC 提权执行 schtasks（创建/删除最高权限任务）。返回是否成功派发（rc>32）。"""
    return _shell_execute_w_runas("schtasks.exe", args)


def _runas_cmd(cmds):
    """UAC 提权执行一条 cmd 命令串（多条用 & 串联）。返回是否成功派发（rc>32）。

    v1.0.680（改名）：删除新旧两个计划任务时需要**一次** UAC 弹窗完成两件事——
    分两次 ShellExecuteW("runas") 会弹两次 UAC，用户体感很差。
    注意 cmds 是我们自己拼的固定格式（任务名来自品牌常量，无用户输入），
    不存在命令注入面。
    """
    return _shell_execute_w_runas("cmd.exe", "/c " + cmds)


def _parse_autostart_value(val):
    """解析 HKCU Run 值 → (enabled, hide_main)。"""
    v = str(val or "").strip()
    return bool(v), (_AUTOSTART_HIDE_ARG in v)


def _autostart_cmdline(hide_main):
    return '"%s"%s' % (sys.executable, (" " + _AUTOSTART_HIDE_ARG) if hide_main else "")


def _autostart_status():
    """返回 (supported, enabled, hide_main)。enabled = HKCU Run 或管理员计划任务任一存在。

    v1.0.680（改名）：注册表**新旧值名都读**——老用户机器上仍是旧名值，
    只读新名会把"已开启开机自启"显示成关闭（用户以为功能坏了）。
    """
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return False, False, False
    hkcu_on = False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_RUN_KEY, 0, winreg.KEY_READ) as k:
            for _vn in (AUTOSTART_NAME, *LEGACY_AUTOSTART_NAMES):
                try:
                    val, _t = winreg.QueryValueEx(k, _vn)
                except FileNotFoundError:
                    continue
                hkcu_on, _hide = _parse_autostart_value(val)
                if hkcu_on:
                    break
    except OSError as e:
        log_event(f"[autostart] 注册表读取异常（按关闭处理）：{e}")
    admin_task = _admin_task_exists()
    return True, (hkcu_on or admin_task), hkcu_on and _hide


def _hkcu_write(enable, hide_main):
    """写/删 HKCU Run 里的自启值。新旧值名一并处理（v1.0.680 改名兼容）。

    开启：写新名（值内容 = 当前 exe 路径 + 可选 --minimized），并删掉旧名值
    （旧值指向旧 exe 路径，留着会让开机拉起一个已被替换的旧版 → 自启静默失效）。
    关闭：新旧两个名都删。
    """
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enable:
            winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, _autostart_cmdline(hide_main))
        else:
            for _vn in (AUTOSTART_NAME, *LEGACY_AUTOSTART_NAMES):
                try:
                    winreg.DeleteValue(k, _vn)
                except FileNotFoundError:
                    pass  # silent-ok: 注册表值不存在＝本来就没设自启，删除即达成目标
            return
        # v1.0.691：两代旧名值都要清（旧值指向旧 exe 路径，留着会开机拉起旧版）
        for _vn in LEGACY_AUTOSTART_NAMES:
            try:
                winreg.DeleteValue(k, _vn)
            except FileNotFoundError:
                pass  # silent-ok: 旧名值不存在＝本机没有旧版留下的自启项，删除即达成目标


def _hkcu_clear():
    """清掉 HKCU Run 里的新旧自启值（切到管理员模式时用，与普通模式互斥）。"""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        for _vn in (AUTOSTART_NAME, *LEGACY_AUTOSTART_NAMES):
            try:
                winreg.DeleteValue(k, _vn)
            except FileNotFoundError:
                pass  # silent-ok: 注册表值不存在＝本来就没设自启，删除即达成目标


@bp.route("/autostart", methods=["GET", "POST"])
def api_autostart():
    """开机自启：GET 查状态；POST {"enabled": bool, "hide_main": bool, "admin": bool|null}。
    v1.0.373（需求2）：admin=true 时用「计划任务（/rl highest，最高权限）」实现管理员
    模式自启动——登录后免 UAC 直接提权运行；创建/删除需 UAC 确认（ShellExecuteW runas
    弹窗，等待任务出现/消失最多 30s）。与 HKCU Run 普通自启互斥（切换时自动清理对方）。"""
    if request.method == "GET":
        supported, enabled, hide_main = _autostart_status()
        admin_task = supported and _admin_task_exists()
        mode = "admin" if admin_task else ("normal" if enabled else None)
        cfg = load_config()
        admin_hide = bool((cfg.get("ui") or {}).get("autostart_admin_hide"))
        return jsonify({"ok": True, "supported": supported, "enabled": enabled,
                        "hide_main": hide_main, "mode": mode,
                        "admin_hide": admin_hide if admin_task else hide_main})
    data = request.get_json(force=True, silent=True) or {}
    enable = bool(data.get("enabled"))
    hide_main = bool(data.get("hide_main")) and enable
    admin = data.get("admin")
    if admin is None:
        admin = _admin_task_exists()   # 未指定 → 保持现有方式（hide 切换时重建）
    admin = bool(admin) and enable
    supported = _autostart_status()[0]
    if not supported:
        return jsonify({"ok": False, "error": "仅打包版（exe）支持开机自启，开发模式请手动配置"}), 400

    # hide 记忆（管理员任务重建 /tr 时需要）
    try:
        # v1.0.555（P0-10）：小 delta 走 update_config 锁内合并——原 load→save
        # 会与其它配置写并发竞争（陈旧快照整体覆盖）。
        update_config(lambda cfg: (cfg.setdefault("ui", {}).__setitem__(
            "autostart_admin_hide", hide_main), True)[1])
    except Exception:  # noqa: BLE001
        pass

    if enable and admin:
        # 管理员模式：删 HKCU（互斥）→ UAC 创建最高权限计划任务 → 轮询确认
        try:
            _hkcu_clear()
        except OSError as e:
            log_event(f"[autostart] HKCU 清理失败（忽略）：{e}")
        tr = '\\"%s\\"' % _autostart_cmdline(hide_main)
        args = '/create /f /tn "%s" /sc onlogon /rl highest /tr %s' % (_AUTOSTART_TASK, tr)
        if not _runas_schtasks(args):
            return jsonify({"ok": False, "error": "提权失败（UAC 被取消）"}), 400
        # v1.0.680（改名）/v1.0.691（再改名）：删掉旧名的管理员任务——它仍指向
        # 旧 exe 路径，留着开机会拉起旧版（用户以为更新没生效）。两代旧名都清。
        for _lt in _LEGACY_AUTOSTART_TASKS:
            if _lt == _AUTOSTART_TASK:
                continue
            try:
                _runas_schtasks('/delete /f /tn "%s"' % _lt)
            except Exception as e:  # noqa: BLE001
                log_event(f"[autostart] 旧计划任务清理失败（可手工删）：{e}")
        import time as _t
        deadline = _t.time() + 30
        while _t.time() < deadline:
            if _admin_task_exists():
                log_event("[autostart] 管理员模式自启动已开启（计划任务最高权限，启动后%s）"
                          % ("隐藏主窗口" if hide_main else "正常显示主窗口"))
                _s, enabled, _h = _autostart_status()
                return jsonify({"ok": True, "enabled": True, "mode": "admin", "hide_main": hide_main})
            _t.sleep(0.5)
        return jsonify({"ok": False, "error": "30 秒内未检测到计划任务（UAC 未确认或创建失败）"}), 400

    # 普通模式 / 关闭：若计划任务存在 → UAC 删除（切回普通或全关都要清）
    if _admin_task_exists():
        # v1.0.680（改名）：新旧任务名都要删——旧任务仍指向旧 exe 路径，
        # 留着开机会拉起旧版。两条命令用 cmd /c 串起来，**只弹一次 UAC**
        # （分两次调用 _runas_schtasks 会弹两次 UAC，用户体感很差）。
        # v1.0.691：新名+两代旧名任务全删，串一条 cmd /c 只弹一次 UAC
        _all_tnames = [_AUTOSTART_TASK] + [_lt for _lt in _LEGACY_AUTOSTART_TASKS
                                           if _lt != _AUTOSTART_TASK]
        if len(_all_tnames) > 1:
            _cmds = " & ".join('schtasks /delete /f /tn "%s"' % _tn for _tn in _all_tnames)
            _dispatched = _runas_cmd(_cmds)
        else:
            _dispatched = _runas_schtasks('/delete /f /tn "%s"' % _AUTOSTART_TASK)
        if _dispatched:
            import time as _t
            deadline = _t.time() + 25
            while _t.time() < deadline:
                if not _admin_task_exists():
                    break
                _t.sleep(0.5)
            if _admin_task_exists():
                return jsonify({"ok": False, "error": "管理员计划任务删除失败（UAC 未确认）"}), 400
        else:
            return jsonify({"ok": False, "error": "删除管理员计划任务失败（UAC 被取消）"}), 400
    try:
        _hkcu_write(enable, hide_main)
    except OSError as e:
        return jsonify({"ok": False, "error": "注册表写入失败：%s" % e}), 500
    log_event("[system] 开机自启已" + ("开启（普通权限%s）" % ("，启动后隐藏主窗口" if hide_main else ""))
              if enable else "[system] 开机自启已关闭")
    _s, enabled, hide = _autostart_status()
    return jsonify({"ok": True, "enabled": enabled, "hide_main": hide, "mode": ("normal" if enable else None)})


# ---------------- v1.0.647：定时任务 CRUD（自 routes/schedule.py 并入） ----------------
# 原文件 45 行、5 个端点，全部委托 services.scheduler；与设置页域同源故并入本蓝图。
# scheduler 不在模块级 import：保持 b_admin 原有的惰性口径（见上方 _dashboard 聚合）。
def _sched():
    from services import scheduler
    return scheduler


@bp.route("/schedules", methods=["GET"])
def api_schedules():
    return jsonify({"ok": True, "schedules": _sched().list_schedules()})


@bp.route("/schedules", methods=["POST"])
def api_schedule_upsert():
    data = request.get_json(force=True, silent=True) or {}
    ok, r = _sched().upsert(data)
    if not ok:
        return jsonify({"ok": False, "error": r}), 400
    log_event(f"[sched] 任务已保存：{data.get('name')}（{data.get('cron')}）")
    return jsonify({"ok": True, "id": r})


@bp.route("/schedules/<sid>", methods=["DELETE"])
def api_schedule_delete(sid):
    if not _sched().delete_schedule(sid):
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True})


@bp.route("/schedules/<sid>/enabled", methods=["POST"])
def api_schedule_toggle(sid):
    data = request.get_json(force=True, silent=True) or {}
    if not _sched().set_enabled(sid, bool(data.get("enabled"))):
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True})


@bp.route("/schedules/<sid>/run", methods=["POST"])
def api_schedule_run(sid):
    if not _sched().run_now(sid, load_config()):
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True, "msg": "已在后台执行，结果稍后见 产物库/产出/ 与任务列表"})


# ---------------- v1.0.755（评审 P1-4）：任务轨迹查询 ----------------
# run_id 直接拼进文件名，必须严格白名单校验，否则 ../ 可路径遍历读任意 .jsonl。
_RUN_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}\Z")


@bp.route("/runs", methods=["GET"])
def api_run_list():
    from core import run_trace as _rt
    limit = request.args.get("limit", 50, type=int)
    if not limit or limit < 1:
        limit = 50
    return jsonify({"ok": True, "runs": _rt.list_runs(min(limit, 200)),
                    "status": _rt.list_runs_with_status(min(limit, 200))})


@bp.route("/runs/<run_id>", methods=["GET"])
def api_run_detail(run_id):
    from core import run_trace as _rt
    if not _RUN_ID_RE.match(run_id or ""):
        return jsonify({"ok": False, "error": "非法 run_id"}), 400
    events = _rt.read_run(run_id)
    if not events:
        return jsonify({"ok": False, "error": "run 不存在或轨迹为空"}), 404
    return jsonify({"ok": True, "run_id": run_id,
                    "summary": _rt.summarize(events), "events": events})
