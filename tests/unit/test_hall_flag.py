# -*- coding: utf-8 -*-
"""tests/unit/test_hall_flag.py — v1.0.833 议事大厅总闸（feature_flags.hall）行为锁。

用户需求：①议事大厅默认关闭；②所有任务除非用户主动打开议事大厅否则都不触发；
③单模型下不再反复提醒。锁三层：
  A. Python：FEATURE_FLAGS 含 ("hall", False, True)（默认关、进 UI）；
     /api/chat/hall 与 /api/chat/hall/audit 路由源码含总闸守卫（flag 非 True → 400）。
  B. JS：10c-hall 的 hallShouldRoute/hallInjectToggle/hallAuditMsg 都先看 __hallFlag；
     hallTogglePane 在模型 <2 时不再翻开开关（防反复 400 提醒）；
     07-usage-models 注入 hallSetFlag；09-chat-render 议事按钮按 flag 渲染。
  C. 三方一致：_FF_KEYS / _FF_OFF_BY_DEFAULT / opt_ff_hall 复选框都在（test_misc_fixes
     的集合锁会再核一遍，这里锁 hall 键本身的存在）。
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _rd(*parts):
    return io.open(os.path.join(ROOT, *parts), encoding="utf-8").read()


# ── A. Python ────────────────────────────────────────────────

def test_feature_flags_hall_default_off():
    from core import config_store as cs
    assert ("hall", False, True) in cs.FEATURE_FLAGS, "hall 总闸必须是 (默认关, 进 UI)"
    assert "hall" in cs.FEATURE_FLAG_OFF_BY_DEFAULT
    assert "hall" in cs.FEATURE_FLAG_WRITABLE_KEYS


def test_hall_routes_guarded_by_flag():
    src = _rd("routes", "chat.py")
    for fn in ("api_chat_hall", "api_chat_hall_audit"):
        i = src.find("def %s(" % fn)
        assert i > 0, "路由 %s 不见了" % fn
        seg = src[i:src.find("def ", i + 10)]
        assert 'feature_flags' in seg and '"hall"' in seg, (
            "%s 缺总闸守卫——未开启时必须 400，任何任务不得触发合议" % fn)


# ── B. JS ────────────────────────────────────────────────────

def test_js_hall_gate_wiring():
    hall = _rd("js", "10c-hall.js")
    # hallShouldRoute：总闸关 = 一律 false
    m = re.search(r"function hallShouldRoute\(paneId\)\{.*?\}", hall, re.S)
    assert m and "__hallFlag" in m.group(0), "hallShouldRoute 未先看总闸"
    # hallInjectToggle：总闸关 = 不注入
    m = re.search(r"function hallInjectToggle\(\)\{.*?forEach", hall, re.S)
    assert m and "__hallFlag" in m.group(0), "hallInjectToggle 未先看总闸"
    # hallAuditMsg：总闸关 = 不发起
    m = re.search(r"async function hallAuditMsg\(el, paneId\)\{.*?if\(!mc\)", hall, re.S)
    assert m and "__hallFlag" in m.group(0), "hallAuditMsg 未先看总闸"
    # hallSetFlag 存在且导出
    assert "function hallSetFlag(" in hall
    assert re.search(r"export \{[^}]*hallSetFlag", hall, re.S), "hallSetFlag 未导出"


def test_js_toggle_no_flip_when_lt2_models():
    """需求 3 核心：模型 <2 时开关不翻开——旧逻辑先翻再提醒，开关开着但合议
    跑不起来，之后每条消息都撞 400，形成反复提醒。"""
    hall = _rd("js", "10c-hall.js")
    i = hall.find("function hallTogglePane(paneId){")
    assert i > 0, "hallTogglePane 不见了"
    seg = hall[i:hall.find("\nfunction ", i)]
    assert "hallModelsCount()<2" in seg and "return false" in seg, (
        "hallTogglePane 未在模型 <2 时拒绝翻开")
    # 节流提醒在位（60s 内同一提示只弹一次）
    assert "_hallWarnOnce" in hall and "60000" in hall


def test_js_flag_injection_and_button_gate():
    js07 = _rd("js", "07-usage-models.js")
    assert "hallSetFlag" in js07, "07-usage-models 未注入总闸状态"
    # 状态行三态：总闸关时不再喊「未就绪」（单模型用户的反复提醒源）
    assert "议事大厅未开启" in js07, "状态行缺「未开启」态（默认关时的安静文案）"
    js09 = _rd("js", "09-chat-render.js")
    assert "hallGetState().flag" in js09, "议事按钮未按总闸渲染"


# ── C. 三方一致（hall 键本身）────────────────────────────────

def test_hall_checkbox_in_html():
    html = _rd("index.html")
    assert 'id="opt_ff_hall"' in html, "功能管理缺「议事大厅」复选框"
    js11 = _rd("js", "11-workspace-kb-study.js")
    assert '"hall"' in js11, "_FF_KEYS 缺 hall"
