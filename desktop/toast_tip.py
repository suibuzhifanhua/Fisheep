# -*- coding: utf-8 -*-
"""desktop/toast_tip.py — 弱提醒转发壳（v1.0.815）

v1.0.815（用户原话）：
    「这个通知取消 保留win自带的通知」（截图：Fisheep 自绘的右下角小窗
    「任务停住了 / 点这里回到工作台看它停在哪一步」，旁边是 Windows 通知中心里
    已经堆了 +19 条的系统通知）

用户的意思很明确：**自绘的那条不要了，统一走 Windows 通知中心**。两个理由都成立：
  · 系统通知本来就在发（agent 完成/失败、批审结果都走 core.notify.native_toast），
    自绘小窗等于同一件事报两遍，还各自一套配色要维护；
  · 自绘窗口是 WS_EX_TOPMOST + 不抢焦点，最容易出的观感问题恰恰是「突然闪一下」
    （v1.0.805-814 反复调过圆角/配色/动画，成本远高于收益）。

所以本模块从「一套 Win32 自绘窗口」降级为**转发壳**：保留同名 API（show / enabled /
stop / dismiss / enqueue），内部一律转发到 `core.notify.native_toast`。这样
todo_watch / daily_digest / batch_flow / quick_input / routes 的调用点一行都不用改，
而用户看到的只剩系统通知。

⚠️ 不要在这里再画窗口。用户已经明确否掉自绘那条通道；这里再长出一个窗口，
就等于把刚删掉的东西重新造一遍。

`enabled()` 仍然是**总开关**（用户：「留着当总开关」）：读 `config.ui.corner_tip`，
缺键=开。关掉后连 Windows 原生通知也不发——它现在管的就是「弱提醒要不要发」这件事，
只是送达通道换成了系统通知。存 config 而不是 localStorage 的理由不变：调用方全是
后端线程，读不到浏览器存储。
"""
import os

from core.logging import log_event

# 转发壳没有窗口、没有队列、没有泵线程，_TTL 只为兼容旧调用方签名保留。
_TTL = 8.0


def enabled():
    """是否允许发弱提醒（总开关）。缺键=开；读配置失败也按开处理。

    提醒通道的默认方向应该是「尽量提醒」，而不是因为配置读不出来就静默失声。
    """
    try:
        from core.config_store import load_config
        ui = (load_config() or {}).get("ui") or {}
        return ui.get("corner_tip") is not False
    except Exception as e:  # noqa: BLE001
        log_event(f"[toast-tip] 读开关失败（按开处理）：{e}")
        return True


def show(title, msg, on_click=None, ttl=_TTL, force=False):
    """发一条弱提醒（转发到 Windows 原生通知）。返回 True=已发送。

    保留旧签名（on_click / ttl / force）是为了不动调用方：
      · on_click 不再有意义——系统通知点击由 Windows 决定（点横幅会激活本程序），
        这里只记录忽略，绝不因此不发送；
      · ttl 同理（系统通知由系统管理显示时长）；
      · force=True 跳过总开关，只给设置页「测试一次」用（用户关掉开关后仍要能验证
        通道本身是否正常，否则关了就没法排查）。
    """
    if os.name != "nt":
        return False
    if not force and not enabled():
        return False
    if on_click is not None:
        # 明确留痕：旧调用方传了点击回调，但系统通知带不了自定义回调。不静默丢弃，
        # 否则以后排查「点了怎么没反应」会一头雾水。
        log_event("[toast-tip] 点击回调已忽略（v1.0.815 起走系统通知，点击由 Windows 处理）")
    try:
        from core.notify import native_toast
        return bool(native_toast(str(title or "Fisheep")[:60], str(msg or "")[:200]))
    except Exception as e:  # noqa: BLE001
        log_event(f"[toast-tip] 转发系统通知失败（忽略）：{e}")
        return False


def enqueue(title, msg, on_click=None, ttl=_TTL):
    """兼容旧接口：直接发送（转发壳没有队列）。"""
    return show(title, msg, on_click=on_click, ttl=ttl, force=False)


def dismiss():
    """兼容旧接口：转发壳没有窗口可收，空操作。"""
    return False


def stop():
    """兼容旧接口：转发壳没有泵线程可停，空操作。"""
    return None
