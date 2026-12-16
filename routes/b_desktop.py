# -*- coding: utf-8 -*-
"""routes.b_desktop — 桌面浮窗/引导域路由（v1.0.832 自 b_admin.py 拆出）

attention / toast-tip / quick-input(state|poll|popup) / reply-popup /
onboarding / webui——全部是「后端 ↔ desktop/ 浮窗组件」的桥接端点，只依赖
desktop.* 与 core.safe_open / core.config_store，与 b_admin 的配置/连接器域零共享。
蓝图对象复用 b_admin 的 mgmt_admin（同蓝图注册，URL 与 endpoint 名不变）。
"""
from flask import request, jsonify

from core.logging import log_event
from core import safe_open  # v1.0.646：打开本机地址的唯一收口
from core.config_store import load_config, update_config, APP_PORT
from .b_admin import bp  # 共享 mgmt_admin 蓝图对象（v1.0.832 拆分：路由注册不换蓝图）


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


