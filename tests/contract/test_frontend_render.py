# -*- coding: utf-8 -*-
"""tests/contract/test_frontend_render.py — 按域归并的回归锁合集

v1.0.648 由若干"按版本号起的文件"按域合并而来。每条 class/函数的 docstring 保留
原始出处与事故现场——版本编号是这些锁的**理由**，抹掉等于把锁降级成断言。
版本出处见各段上方的 `# ---- 来自 xxx ----` 标记。
"""
import io
import json
import os
import re
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)


# ============================================================ 来自 test_v556_close_and_toast.py（v1.0.556）
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import types


# ===================== ① Toast 来源名 =====================

def test_aumid_registered_and_used_in_toast(monkeypatch):
    """① native_toast 必须注册自有 AUMID（HKCU）并在 PowerShell 命令中使用——
    原固定用 PowerShell 的 AUMID，通知横幅来源显示成「Windows PowerShell」。
    注意：ModuleType 子类的类属性对实例不可见（Python 怪癖），fake 全部挂实例属性。"""
    import core.notify as N

    calls = {}
    fake = types.ModuleType("winreg")
    fake.HKEY_CURRENT_USER = 0x80000001
    fake.REG_SZ = "REG_SZ"

    class _FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _create_key(root, path):
        calls["path"] = path
        return _FakeKey()

    def _set_value(k, name, reserved, typ, val):
        calls.setdefault("values", {})[name] = val

    fake.CreateKey = _create_key
    fake.SetValueEx = _set_value
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(N, "_AUMID_STATE", {"done": False, "ok": False})

    class _FakeProc:
        pass

    monkeypatch.setattr("subprocess.Popen",
                        lambda cmd, **k: calls.update(cmd=cmd) or _FakeProc())

    ok = N.native_toast("软件已在运行", "已为你切换到正在运行的窗口")
    assert ok is True
    assert calls.get("path", "").endswith(N._AUMID), f"应注册自有 AUMID：{calls.get('path')}"
    # v1.0.703：DisplayName 必须取品牌常量（原断言钉死老显示名，把 bug 锁成了行为）
    from core import branding
    assert calls.get("values", {}).get("DisplayName") == branding.APP_TITLE
    ps_cmd = calls["cmd"][-1]
    assert N._AUMID in ps_cmd, "CreateToastNotifier 应使用自有 AUMID（而非 PowerShell 的）"
    assert "WindowsPowerShell" not in ps_cmd, "不应再回退 PowerShell AUMID"


def test_aumid_fallback_when_registry_denied(monkeypatch):
    """① 边界：注册失败（注册表被策略锁定）→ 回退 PowerShell AUMID，Toast 不中断。"""
    import core.notify as N

    def _boom(*a, **k):
        raise OSError("denied")

    fake = types.ModuleType("winreg")
    fake.HKEY_CURRENT_USER = 0x80000001
    fake.REG_SZ = "REG_SZ"
    fake.CreateKey = _boom
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(N, "_AUMID_STATE", {"done": False, "ok": False})

    calls = {}

    class _FakeProc:
        pass

    monkeypatch.setattr("subprocess.Popen",
                        lambda cmd, **k: calls.update(cmd=cmd) or _FakeProc())
    assert N.native_toast("t", "m") is True
    ps_cmd = calls["cmd"][-1]
    assert "WindowsPowerShell" in ps_cmd, "注册失败应回退 PowerShell AUMID"


# ===================== ② 关闭动作记忆 =====================

def test_close_action_roundtrip(monkeypatch):
    """② 勾选「下次不再提示」后的持久化读写：minimize/exit 双值 + 非法值兜底 None。"""
    import backend
    import core.config_store as CS

    cfg = {"ui": {}}
    monkeypatch.setattr(CS, "update_config", lambda m: (m(cfg), True)[1])
    monkeypatch.setattr(CS, "load_config", lambda: cfg)

    assert backend._saved_close_action() is None, "未记忆时应返回 None（每次弹窗）"

    backend._save_close_action(True)
    assert cfg["ui"]["close_action"] == "minimize"
    assert backend._saved_close_action() == "minimize"

    backend._save_close_action(False)
    assert cfg["ui"]["close_action"] == "exit"
    assert backend._saved_close_action() == "exit"

    cfg["ui"]["close_action"] = "bogus"   # 脏数据兜底
    assert backend._saved_close_action() is None


def test_close_guard_install_persistence_wiring():
    """② close_guard.install 必须接受 saved_action/save_action，且 WM_CLOSE 在弹窗前
    先查记住的动作（源码级护栏——对话框为 Win32 原生循环，无法在 pytest 内驱动）。"""
    import inspect
    from desktop import close_guard

    sig = inspect.signature(close_guard.install)
    assert "saved_action" in sig.parameters and "save_action" in sig.parameters
    src = inspect.getsource(close_guard.install)
    # 记住动作的三个分支：minimize 直接隐藏、exit 直接转发关闭、弹窗后按勾选持久化
    assert '_act == "minimize"' in src and '_act == "exit"' in src
    assert "save_action(bool(minimize))" in src
    # 复选框控件与读取
    dsrc = inspect.getsource(close_guard)
    assert "IDC_CHK_REMEMBER" in dsrc and "BS_AUTOCHECKBOX" in dsrc
    assert "BM_GETCHECK" in dsrc

# ============================================================ 来自 test_v601_thinking.py（v1.0.601）
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from llm_client import with_thinking_override   # noqa: E402


def _base():
    return {"id": "m1", "name": "T", "model": "t", "enable_thinking": True,
            "reasoning_effort": "low", "thinking_budget": 4000}


def test_off_turns_thinking_off_and_clears_effort():
    m = with_thinking_override(_base(), "off")
    assert m["enable_thinking"] is False and m["reasoning_effort"] is None


def test_levels_set_effort_and_enable():
    for lv in ("low", "medium", "high", "minimal"):
        m = with_thinking_override(_base(), lv)
        assert m["reasoning_effort"] == lv and m["enable_thinking"] is True
    # 大小写/空格容错
    assert with_thinking_override(_base(), " HIGH ")["reasoning_effort"] == "high"


def test_original_dict_never_mutated():
    src = _base()
    snapshot = dict(src)
    for v in ("off", "high", "", None, "junk"):
        with_thinking_override(src, v)
    assert src == snapshot, "覆盖写回了原模型 dict——会把模型管理配置改脏"


def test_empty_and_unknown_mean_follow_model():
    src = _base()
    assert with_thinking_override(src, "") is src
    assert with_thinking_override(src, None) is src
    assert with_thinking_override(src, "全部思考") is src       # 未知值原样返回
    assert with_thinking_override(None, "off") is None          # 没有模型也不炸


def test_budget_and_extra_fields_survive():
    m = with_thinking_override(_base(), "high")
    assert m["thinking_budget"] == 4000 and m["id"] == "m1"


def test_agent_loop_passes_overridden_model_to_llm(tmp_path):
    """端到端：agent_loop(thinking="off") 之后，真正交给 LLM 客户端的那个 model
    必须是关思考的副本，而 cfg 里那条模型配置保持原样。"""
    import agent.loop as AL
    import core

    orig = (core.paths.workspace_root, AL.stream_llm_events, AL.dispatch_tool)
    core.paths.workspace_root = lambda: str(tmp_path)
    seen = {}
    AL.dispatch_tool = lambda n, a, c: {"ok": True}
    AL.stream_llm_events = lambda *a, **k: (
        seen.__setitem__("model", a[0] if a else None),
        iter([("done", {"text": "好", "usage": None, "tool_calls": []})]))[1]
    cfg = {"models": [{"id": "m1", "name": "T", "base_url": "http://127.0.0.1:59999/v1",
                       "api_key": "", "model": "t", "enabled": True,
                       "enable_thinking": True, "reasoning_effort": "high"}],
           "wecom": {}, "connectors": {}, "custom_skills": [], "skill_overrides": {},
           "enabled_skills": [], "feature_flags": {"skills": False}}
    try:
        for _ in AL.agent_loop([{"role": "user", "content": "t"}], cfg,
                              pane_id="thkLock", max_rounds=2, thinking="off"):
            pass
    finally:
        core.paths.workspace_root, AL.stream_llm_events, AL.dispatch_tool = orig

    m = seen.get("model") or {}
    assert m.get("enable_thinking") is False, "thinking=off 没传到 LLM 客户端：%s" % (m,)
    assert m.get("reasoning_effort") is None
    assert cfg["models"][0]["enable_thinking"] is True, "把 cfg 里的模型配置改脏了"
    assert cfg["models"][0]["reasoning_effort"] == "high"


def test_agent_loop_without_thinking_keeps_model_config(tmp_path):
    """不传 thinking（旧前端/后台任务）→ 行为与今天完全一致，不多发任何参数。"""
    import agent.loop as AL
    import core

    orig = (core.paths.workspace_root, AL.stream_llm_events, AL.dispatch_tool)
    core.paths.workspace_root = lambda: str(tmp_path)
    seen = {}
    AL.dispatch_tool = lambda n, a, c: {"ok": True}
    AL.stream_llm_events = lambda *a, **k: (
        seen.__setitem__("model", a[0] if a else None),
        iter([("done", {"text": "好", "usage": None, "tool_calls": []})]))[1]
    cfg = {"models": [{"id": "m1", "name": "T", "base_url": "http://127.0.0.1:59999/v1",
                       "api_key": "", "model": "t", "enabled": True,
                       "enable_thinking": True, "reasoning_effort": "high"}],
           "wecom": {}, "connectors": {}, "custom_skills": [], "skill_overrides": {},
           "enabled_skills": [], "feature_flags": {"skills": False}}
    try:
        for _ in AL.agent_loop([{"role": "user", "content": "t"}], cfg,
                              pane_id="thkNone", max_rounds=2):
            pass
    finally:
        core.paths.workspace_root, AL.stream_llm_events, AL.dispatch_tool = orig
    m = seen.get("model") or {}
    assert m.get("enable_thinking") is True and m.get("reasoning_effort") == "high"


def test_reasoning_params_payload_reflects_override():
    """覆盖后的模型 dict 走 _apply_reasoning_params 时，请求体要真的带上参数
    （off 还要带 chat_template_kwargs——推理模型/vLLM 只认模板参数）。"""
    from llm_client import _apply_reasoning_params
    p = _apply_reasoning_params({"messages": []}, with_thinking_override(_base(), "off"))
    assert p["enable_thinking"] is False
    assert p.get("chat_template_kwargs", {}).get("enable_thinking") is False
    assert "reasoning_effort" not in p
    p2 = _apply_reasoning_params({"messages": []}, with_thinking_override(_base(), "high"))
    assert p2["reasoning_effort"] == "high" and p2["enable_thinking"] is True
    assert json.dumps(p2)


def test_timeouts_relax_for_a_model_turned_on(tmp_path):
    """开思考的模型要拿到放宽的超时——覆盖写在模型 dict 上，
    _model_timeouts 读同一个 dict，这条锁住这个副作用顺序。"""
    from llm_client import _model_timeouts
    plain = {"id": "x", "model": "x"}
    on = with_thinking_override(plain, "high")
    assert _model_timeouts(on)[0] > _model_timeouts(plain)[0]


# ============================================================ 来自 test_v598_tokens.py（v1.0.598）
import os
import re

CSS = os.path.join(ROOT, "css", "style.css")
JS_DIR = os.path.join(ROOT, "js")


def _read(p):
    with io.open(p, encoding="utf-8") as f:
        return f.read()


def _src_files():
    out = [CSS, os.path.join(ROOT, "index.html")]
    for f in sorted(os.listdir(JS_DIR)):
        if f.endswith(".js"):
            out.append(os.path.join(JS_DIR, f))
    return out


# ---- WCAG 2.1 ----
def _lin(v):
    v = v / 255.0
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def _lum(rgb):
    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _ratio(a, b):
    l1, l2 = _lum(a), _lum(b)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _root_vars():
    """取 :root 块里的自定义属性（浅色主题），值为 hex 的才解析成 rgb。"""
    css = _read(CSS)
    m = re.search(r":root\s*\{(.*?)\n\s*\}", css, re.S)
    assert m, ":root 变量块没找到（结构变了就同步改这个测试）"
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
    vals = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))
    return vals


def _rgb(hexstr):
    h = hexstr.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    assert len(h) >= 6, "非 hex 颜色：%s" % hexstr
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


# ---- A1 层级 ----
def test_zindex_uses_scale_not_bare_numbers():
    css = re.sub(r"/\*.*?\*/", "", _read(CSS), flags=re.S)
    bare = [ln.strip()[:70] for ln in css.split("\n") if re.search(r"z-index\s*:\s*\d", ln)]
    assert not bare, "CSS 里又出现裸 z-index 数字：%s" % bare
    for tok in ("--z-raised", "--z-chrome", "--z-menu", "--z-modal", "--z-toast", "--z-boot"):
        assert tok in css, "缺层级令牌 %s" % tok


def test_js_modals_share_modal_layer_not_9999():
    """JS 拼出来的弹窗以前各自内联 9999，把声明式 .overlay(100) 压在下面。"""
    for p in _src_files():
        s = re.sub(r"/\*.*?\*/", "", _read(p), flags=re.S)
        assert "z-index:9999" not in s, "%s 里还有内联 z-index:9999" % os.path.basename(p)


def test_layer_order_toast_above_modal_boot_above_all():
    css = re.sub(r"/\*.*?\*/", "", _read(CSS), flags=re.S)
    nums = dict((k, int(v)) for k, v in re.findall(r"(--z-[\w-]+)\s*:\s*(\d+)", css))
    assert nums["--z-menu"] < nums["--z-modal"] < nums["--z-toast"] < nums["--z-boot"], nums


# ---- A2/A3 文字对比度 ----
def test_no_semantic_color_used_as_text_color():
    """文字只准走 -fg/-ink 角色令牌：--brand/--ok/--accent 这些是"身份色"，
    白字压在上面 2.38:1，浅底上当文字也只有 2.38:1。"""
    rx = re.compile(r"(?<![-\w])color:(\s*)var\(--(?:brand2|brand|ok|accent|warn|err)(?:,[^)]*)?\)")
    rx2 = re.compile(r"(?<![-\w])color:(\s*)var\(--tx2,[^)]*\)")
    bad = []
    for p in _src_files():
        s = re.sub(r"/\*.*?\*/", "", _read(p), flags=re.S)
        for m in list(rx.finditer(s)) + list(rx2.finditer(s)):
            bad.append("%s: %s" % (os.path.basename(p), m.group(0)))
    assert not bad, "语义身份色当文字用（应改 -fg）：%s" % bad[:8]


def test_no_bare_semantic_token_in_js_inline_style():
    """style.color / style.background 里传裸令牌，CSS 侧的正则门禁看不见。"""
    bad = []
    for p in _src_files():
        if not p.endswith(".js"):
            continue
        s = re.sub(r"/\*.*?\*/", "", _read(p), flags=re.S)
        for m in re.finditer(r"style\.color\s*=\s*[\"']var\(--(?:brand2|brand|ok|accent|warn|err)\)[\"']", s):
            bad.append("%s: %s" % (os.path.basename(p), m.group(0)))
    assert not bad, "JS 内联 style.color 用了身份色（应走 -fg）：%s" % bad


def test_white_text_on_brand_fill_meets_aa():
    v = _root_vars()
    ink = _rgb(v["--brand-ink"])
    assert _ratio((255, 255, 255), ink) >= 4.5, "白字压 --brand-ink 只有 %.2f:1" % _ratio((255, 255, 255), ink)
    ink2 = _rgb(v["--accent-ink"])
    assert _ratio((255, 255, 255), ink2) >= 4.5
    # 曾经的身份色就是过不了这条
    assert _ratio((255, 255, 255), _rgb(v["--brand"])) < 3.0, "--brand 已够深，令牌分层可以合并（更新此测试说明原因）"


def test_muted_greys_meet_aa_on_light_surfaces():
    v = _root_vars()
    # --muted 会出现在描边色底上（.tag 就是 var(--muted) on var(--border)），
    # --muted2 只允许出现在面板/内容底上，所以两者的合格面不同。
    surfaces = {"--muted": ("--bg", "--panel", "--panel2", "--agent", "--border"),
                "--muted2": ("--bg", "--panel", "--panel2", "--agent")}
    for tok, surfs in surfaces.items():
        c = _rgb(v[tok])
        for surf in surfs:
            r = _ratio(c, _rgb(v[surf]))
            assert r >= 4.5, "%s on %s = %.2f:1（<4.5）" % (tok, surf, r)


def test_semantic_text_colors_meet_aa_in_both_themes():
    light = _root_vars()
    css = _read(CSS)
    m = re.search(r"body\.dark\s*\{(.*?)\n\s*\}", css, re.S)
    assert m
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
    dark = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))
    surfaces = {"light": ("--bg", "--panel", "--panel2"), "dark": ("--bg", "--panel", "--panel2")}
    for name, vars_ in (("light", light), ("dark", dark)):
        for tok in ("--brand-fg", "--accent-fg", "--warn-fg", "--err-fg", "--judge-fg"):
            raw = vars_.get(tok)
            assert raw, "%s 主题缺 %s" % (name, tok)
            if raw.startswith("var("):
                raw = vars_[re.match(r"var\((--[\w-]+)\)", raw).group(1)]
            for surf in surfaces[name]:
                r = _ratio(_rgb(raw), _rgb(vars_[surf]))
                assert r >= 4.5, "%s 主题 %s on %s = %.2f:1" % (name, tok, surf, r)


def test_no_undefined_token_fallback_in_text_colors():
    """var(--tx2,#999) 这类"看着像令牌、其实从没定义过"的写法：兜底值永久生效。
    声明集 = CSS 里的 `--x:` 定义 + JS/HTML 里 setProperty 的同名令牌（--sbw 是 JS 写的）。"""
    css = re.sub(r"/\*.*?\*/", "", _read(CSS), flags=re.S)
    used = set(re.findall(r"var\((--[\w-]+)", css))
    declared = set(re.findall(r"(--[\w-]+)\s*:", css))
    for p in _src_files():
        if p == CSS:
            continue
        declared |= set(re.findall(r"['\"](--[\w-]+)['\"]", _read(p)))
        declared |= set(re.findall(r"(--[\w-]+)\s*:", _read(p)))
    missing = sorted(t for t in used if t not in declared)
    assert not missing, "CSS 用了从未定义的令牌（一直吃兜底值）：%s" % missing


# ---- v1.0.614：内联 opacity 与裸 px 字号（扫描器补上"前景也合成 opacity"后暴露的一族）----
def _dark_vars():
    css = _read(CSS)
    m = re.search(r"body\.dark\s*\{(.*?)\n\s*\}", css, re.S)
    assert m, "body.dark 覆写块没找到（结构变了就同步改这个测试）"
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))


def test_no_inline_opacity_on_text():
    """文字弱化只准走色阶令牌（.dim → --muted2），不准内联 opacity。
    实测代价：安全审计时间戳挂着 style="opacity:.6"，把 --muted 压到
    浅 2.56:1 / 深 3.25:1；此前扫描器只把 opacity 合成进底色、不合成进前景，所以全漏。"""
    rx = re.compile(r"""style=["'][^"']*opacity\s*:""")
    bad = []
    for path in _src_files():
        for n, line in enumerate(_read(path).splitlines(), 1):
            if rx.search(line):
                bad.append("%s:%d" % (os.path.basename(path), n))
    assert not bad, "内联 opacity 又用到文字上（改用 .dim 类）：%s" % bad


def test_no_bare_px_font_size_in_js():
    """JS 拼的 HTML 里字号必须走 --fs-*，否则「界面字号四档缩放」对它完全无效。"""
    rx = re.compile(r"font-size:\s*\d+(?:\.\d+)?px|fontSize\s*=\s*[\"']\d+(?:\.\d+)?px")
    bad = []
    for path in _src_files():
        if not path.endswith(".js"):
            continue
        for n, line in enumerate(_read(path).splitlines(), 1):
            if rx.search(line):
                bad.append("%s:%d" % (os.path.basename(path), n))
    assert not bad, "JS 里出现裸 px 字号（改用 var(--fs-*)）：%s" % bad


def test_dim_class_is_readable_in_both_themes():
    """.dim 必须真存在且两主题都过 AA——否则"改用令牌"只是换个写法而已。"""
    assert re.search(r"\.dim\s*\{[^}]*color:var\(--muted2\)", _read(CSS)), ".dim 未定义或未走 --muted2"
    for name, vars_ in (("light", _root_vars()), ("dark", _dark_vars())):
        raw = vars_.get("--muted2")
        assert raw, "%s 主题缺 --muted2" % name
        for surf in ("--bg", "--panel", "--panel2"):
            if surf not in vars_:
                continue
            r = _ratio(_rgb(raw), _rgb(vars_[surf]))
            assert r >= 4.5, "%s 主题 .dim 文字 on %s = %.2f:1（不足 4.5）" % (name, surf, r)

# ============================================================ 来自 test_v616_visibility.py（v1.0.616）
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import tempfile

import core.paths as cp            # noqa: E402
import core.config_store as cs     # noqa: E402

@pytest.fixture()
def wsroot(tmp_path, monkeypatch):
    root = tmp_path / "产物库"
    for sub in cp._WORKSPACE_SUBS + ("台账", "日志", "组件", "系统", "知识库", "日报", "备份"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    (root / ".隐藏").mkdir(exist_ok=True)
    monkeypatch.setattr(cp, "workspace_root", lambda: str(root))
    return root


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cs, "config_path", lambda: str(cfg))
    cs._CFG_CACHE["cfg"] = None
    cs._CFG_CACHE["mtime"] = None
    import backend as backend_mod
    backend_mod.app.config["TESTING"] = True
    with backend_mod.app.test_client() as c:
        yield c
    cs._CFG_CACHE["cfg"] = None
    cs._CFG_CACHE["mtime"] = None


def test_tree_is_dynamic_new_dirs_show_up_without_code_change(wsroot):
    subs = cp.tree_subs()
    assert set(cp._WORKSPACE_SUBS) <= set(subs)
    for want in ("台账", "日志", "日报", "备份"):
        assert want in subs, want
    for hide in ("组件", "系统", "知识库", ".隐藏"):
        assert hide not in subs, "%s 不该出现在文件树里" % hide
    (wsroot / "新归档").mkdir()
    assert "新归档" in cp.tree_subs(), "新增目录仍要回来改代码 = 没做完"


def test_readonly_flag_is_writable_list_complement(wsroot, app_client, monkeypatch):
    import routes.workspace as RW
    monkeypatch.setattr(cp, "workspace_root", lambda: str(wsroot))
    d = app_client.get("/api/workspace").get_json()
    groups = {g["sub"]: g for g in d["tree"]}
    assert groups["备份"]["readonly"] is True and groups["产出"]["readonly"] is False
    assert groups["日报"]["readonly"] is True
    assert "系统" not in groups, "api_token.txt 所在段被列进了界面"


def test_hidden_segment_cannot_be_read_via_api(wsroot, app_client, monkeypatch):
    from urllib.parse import quote
    import routes.workspace as RW
    monkeypatch.setattr(cp, "workspace_root", lambda: str(wsroot))
    (wsroot / "系统" / "api_token.txt").write_text("secret-token", encoding="utf-8")
    (wsroot / "日报" / "工作小结_2026-10-24.md").write_text("今天做了事", encoding="utf-8")
    bad = app_client.get("/api/workspace/file?sub=%s&name=api_token.txt" % quote("系统"))
    assert bad.status_code == 400, "只读段动态化后必须仍然挡住隐藏段"
    ok = app_client.get("/api/workspace/file?sub=%s&name=%s" % (quote("日报"), quote("工作小结_2026-10-24.md")))
    assert ok.get_json()["content"] == "今天做了事"


def test_size_report_still_covers_everything(wsroot, monkeypatch):
    import core.workspace_io as wio
    monkeypatch.setattr(cp, "workspace_root", lambda: str(wsroot))
    (wsroot / "日报" / "a.md").write_bytes(b"x" * 1048576)
    wio.invalidate_size_cache()
    info = wio.workspace_size_info()
    assert info["dirs"].get("日报") == 1.0, info["dirs"]
    assert info["total_mb"] >= 1.0


# ---------------- 自修复：验证通过不等于可以烧掉退路 ----------------

def test_backup_is_kept_when_git_unavailable(tmp_path, monkeypatch):
    import services.self_repair as SR
    src = tmp_path / "mod.py"
    src.write_text("a = 1\n", encoding="utf-8")
    bak = tmp_path / "mod.py.__autofix_bak__"
    bak.write_text("a = 0  # 原内容\n", encoding="utf-8")
    monkeypatch.setattr(SR, "workspace_root", lambda: str(tmp_path))
    dst = SR._stash_backup(str(src), str(bak))
    assert not bak.exists(), "备份应被挪走而不是留在源码树里"
    assert os.path.isfile(dst)
    assert "自修复" in dst and "还原备份" in dst, dst
    assert io.open(dst, encoding="utf-8").read().startswith("a = 0")


def test_autofix_orders_commit_before_removing_backup():
    src = io.open(os.path.join(ROOT, "services", "self_repair.py"), encoding="utf-8").read()
    i = src.index("# ⑥ 验证通过")
    seg = src[i:i + 900]
    assert seg.index("_autofix_git_commit") < seg.index("os.remove(bak)"), \
        "又回到先删备份再试提交（本项目不是 git 仓库 = 每次都烧掉退路）"
    assert "_stash_backup" in seg


# ---------------- 剩下的"有配置没 UI"：dsh.cwd / extra_args / 轮询间隔 ----------------

def test_dsh_extra_fields_roundtrip(app_client):
    r = app_client.post("/api/personal/config", json={"dsh": {
        "cwd": r"D:\work\tasks", "extra_args": "  --timeout 600  "}})
    assert r.get_json()["ok"] is True
    d = cs.load_config()["dsh"]
    assert d["cwd"] == r"D:\work\tasks" and d["extra_args"] == "--timeout 600"
    got = app_client.get("/api/personal/config").get_json()["dsh"]
    assert got["cwd"] == d["cwd"] and got["extra_args"] == d["extra_args"]


def test_todo_interval_shares_the_consumer_formula(app_client):
    """界面显示的间隔必须与 services/todo_watch 实际用的算法一致，否则又是两套口径。"""
    from services import todo_watch
    app_client.post("/api/personal/config", json={"background": {"todo_watch": True,
                                                                 "todo_interval": 1}})
    cfg = cs.load_config()
    assert cfg["todo_watch"]["interval_min"] == 2, cfg["todo_watch"]     # 钳位与消费方同
    assert todo_watch._cfg(cfg)["interval_min"] == 2
    got = app_client.get("/api/personal/config").get_json()["background"]
    assert got["todo_interval"] == 2
    assert todo_watch._cfg(cfg)["enabled"] is True


def test_ui_has_the_new_fields():
    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    for i in ("dsh_cwd", "dsh_extra_args", "bg_todo_interval"):
        assert 'id="%s"' % i in html, i
    assert "每 10 分钟读一次待办页" not in html, "间隔写死在文案里，改了配置就失真"

# ============================================================ 来自 test_v623_quicklinks.py（v1.0.623）
import os
import re

import pytest

JS_PATH = os.path.join(ROOT, "js", "02-nav-quicklinks.js")


def _src():
    with io.open(JS_PATH, encoding="utf-8") as f:
        return f.read()


def _prompt_of(entry_id):
    """把某条内置入口的 prompt 字面量按 JS 转义规则还原成纯文本。"""
    src = _src()
    m = re.search(r'\{id:"%s".*?\n' % re.escape(entry_id), src)
    assert m, "默认快捷入口清单里找不到 %s" % entry_id
    seg = m.group(0)
    key = 'prompt:"'
    i = seg.index(key) + len(key)
    out = []
    while i < len(seg):
        ch = seg[i]
        if ch == "\\":
            nxt = seg[i + 1] if i + 1 < len(seg) else ""
            out.append({"n": "\n", "t": "\t", '"': '"'}.get(nxt, nxt))
            i += 2
            continue
        if ch == '"':
            return "".join(out)
        out.append(ch)
        i += 1
    pytest.fail("%s 的 prompt 字面量没有闭合" % entry_id)


# ===================== ① 逐项记录统一走 append_progress =====================

@pytest.mark.parametrize("entry_id,key_token", [
    ("exam_auto", 'append_progress(key="答题记录"'),
    ("web_form", 'append_progress(key="答题记录"'),
])
def test_item_ledger_uses_append_progress(entry_id, key_token):
    p = _prompt_of(entry_id)
    assert key_token in p, \
        "%s 仍没改用 append_progress 记单项——只有它会让系统「记一项精简一次上下文」，" \
        "无人值守长任务就是在这儿撞资源预算的" % entry_id


def test_item_ledger_no_longer_makes_the_model_write_files_per_item():
    """负向锁：逐项落盘的旧写法必须从这两条入口里彻底消失（不是"两种都留着"）。
    v1.0.768（学习模块移除）：study_auto 入口已删，只剩 exam_auto/web_form。"""
    for entry_id in ("exam_auto", "web_form"):
        p = _prompt_of(entry_id)
        assert "每答一题 save_workspace_file" not in p, entry_id
        assert "save_workspace_file 追加进度" not in p, entry_id


# v1.0.768（学习模块移除）：原 ② 有限次数考试 / ③ 静音表达式副本两节的断言对象
# study_auto 入口已随学习中心一并删除（倍速/开考口径现由 exam-solver 技能承载）。


# ===================== ③ 台账读写路径接成同一条闭环 =====================

@pytest.mark.parametrize("entry_id", ["exam_auto", "web_form"])
def test_ledger_read_path_covers_progress_file(entry_id):
    p = _prompt_of(entry_id)
    assert "答题记录_进度.md" in p, \
        "%s 只读 知识库/题库/答题记录_*.md，但 append_progress 落在 产出/答题记录_进度.md——" \
        "同款题复用这条闭环没接上" % entry_id


# ===================== ④ RESULT 标记：DEAD 用于「重试无意义」 =====================

def test_auto_entries_emit_three_state_result():
    for entry_id in ("exam_auto",):
        p = _prompt_of(entry_id)
        assert "RESULT: PASS" in p and "RESULT: FAIL" in p, entry_id
        assert "RESULT: DEAD" in p, \
            "%s 缺 DEAD：平台侧已失效（0题/考试已结束）却被写成 FAIL，auto_loop 会白续跑十几分钟" % entry_id
        assert "正文里绝不再出现 RESULT 字样" in p, \
            "%s 没提醒「正文别出现 RESULT」——auto_loop 按字符串判定，正文里顺嘴一提就误触发续跑" % entry_id


def test_dead_does_not_trigger_resume():
    """口径落地的前提：auto_loop 只对 RESULT: FAIL 续跑，DEAD 必须和 PASS 一样停手。"""
    src = io.open(os.path.join(ROOT, "agent", "auto_loop.py"), encoding="utf-8").read()
    assert 'if "RESULT: FAIL" not in final_answer' in src, \
        "续跑判据变了——提示词里的 RESULT 三态口径要跟着重核"
    assert "DEAD" not in src, \
        "auto_loop 里出现了 DEAD：若它被并进续跑条件，提示词写 DEAD 就变成白烧轮次"


# ===================== ⑤ 提示词里点名的工具，必须真的存在 =====================

@pytest.mark.parametrize("entry_id", ["exam_auto", "web_form"])
def test_named_tools_exist(entry_id, monkeypatch):
    from agent_tools.registry import TOOLS

    names = {t["function"]["name"] for t in TOOLS}
    p = _prompt_of(entry_id)
    called = set(re.findall(r"\b([a-z][a-z0-9_]{4,})\(", p))
    assert called, "%s 提示词里一个工具名都没点名（口径无法核对）" % entry_id
    ghost = sorted(n for n in called if n not in names)
    assert not ghost, "%s 提示词点名了不存在的工具：%s" % (entry_id, ghost)


# ============================================================ 来自 test_v614_copy_truth.py（v1.0.614）
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

def _read_v614(rel):
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


def test_rollback_count_copy_matches_code():
    """所有"近 N 版可回退"类文案里的 N 必须等于 version_store._KEEP。"""
    from services import version_store
    keep = version_store._KEEP
    bad = []
    for rel in ("index.html", "README.md"):
        # 先剥标签：`最近 <b>8 个版本</b>` 曾被下面的正则整个漏掉（"近"与数字之间夹了标签），
        # 于是帮助页写着 8 版、代码 _KEEP=3，这条锁却一路绿灯到 v1.0.615 才被查出。
        s = re.sub(r"<[^>]+>", "", _read_v614(rel))
        for m in re.finditer(r"(?:近|保留最近)\s*(\d+)\s*(?:个)?(?:版本|版)", s):
            if int(m.group(1)) != keep:
                bad.append("%s:%s版（代码 _KEEP=%d）" % (rel, m.group(1), keep))
    assert not bad, "回退版数文案与代码不一致：%s" % bad


def test_no_pointer_to_nonexistent_settings_ui():
    """体检/提示里指出的界面入口，界面上必须真找得到（曾经指向不存在的 dsh 配置区）。"""
    h = _read_v614("index.html") + _read_v614("js/11-workspace-kb-study.js")
    s = _read_v614("routes/b_ocr_admin.py")
    for m in re.finditer(r"设置\s*→\s*([^」，。；\n|）]{2,20})", s):
        name = m.group(1).strip()
        # 提示语常写成「设置 → 企微绑定里指定 exe 路径」——取能对上界面名的最长前缀，
        # 否则这条锁会被自己的措辞骗红（第一版就是这么红的）。
        hit = next((name[:n] for n in range(len(name), 3, -1) if name[:n] in h), None)
        assert hit, "提示指向『设置 → %s』，但界面里搜不到这个入口" % name


def test_component_footer_matches_one_click_set():
    """组件页脚注必须与「一键安装」的真实集合一致（不能再写 Git/Node 需自行下载）。"""
    h = _read_v614("index.html")
    i = h.find("「一键安装」")
    assert i > 0, "组件页脚注找不到了"
    seg = h[i:i + 260]
    assert "自行下载" not in seg, "脚注还在让用户自己下载：%s" % seg[:120]
    for k in ("OCR", "Git", "Node"):
        assert k in seg, "脚注漏了 %s" % k


def test_permission_copy_discloses_background_downgrade():
    """「每次询问」的文案必须披露：后台会话（定时/刷课）会自动降为自动审批。"""
    h = _read_v614("index.html")
    hits = [l for l in h.split("\n") if "每次询问" in l and "自动降" in l]
    assert hits, "权限档文案没披露后台会话的降级（agent/loop.py:98-102 会降）"


def test_silent_except_sites_now_log():
    """三处「吞异常只回传/只 pass」补日志的源码锁（同类缺口别再回到静默）。"""
    assert "工具执行异常" in _read_v614("agent/loop.py")
    lp = _read_v614("agent/loop.py")
    i = lp.find("def _exec_one")
    assert "traceback.format_exc()" in lp[i:i + 900], "_exec_one 的异常没落栈"
    b = _read_v614("backend.py")
    assert '[restart] 管理员重启看门狗异常' in b, "重启看门狗的整块 except 还是静默 pass"
    assert '[restart] 失败提示 toast 未发出' in b, "toast 失败分支仍无日志"
    c = _read_v614("services/conversations.py")
    assert "会话文件解析失败" in c, "list_all 解析失败仍是静默 continue"

# ============================================================ 来自 test_v616_frontend.py（v1.0.616）
import os
import re

def _read_v616(*rel):
    return io.open(os.path.join(ROOT, *rel), encoding="utf-8").read()


CSS_v616 = _read_v616("css", "style.css")
HTML = _read_v616("index.html")
CHAT = _read_v616("js", "10-chat.js")
WIN = _read_v616("js", "06-windows.js")
EXP = _read_v616("js", "03-experiences.js")
MOD = _read_v616("js", "07-usage-models.js")
WS = _read_v616("js", "11-workspace-kb-study.js")
CONN = _read_v616("js", "05-connectors-status.js")
CORE = _read_v616("js", "01-core.js")
INIT = _read_v616("js", "12-init.js")


def _lum_v616(hexcol):
    h = hexcol.lstrip("#")
    v = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    v = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


def _ratio_v616(a, b):
    """v616 这段吃的是 hex 字符串（不是 rgb 三元组），别和上面的 _ratio 混用。"""
    l1, l2 = _lum_v616(a), _lum_v616(b)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def test_side_muted_token_meets_aa_on_the_always_dark_sidebar():
    m = re.search(r"--side-muted\s*:\s*(#[0-9a-fA-F]{6})", CSS_v616)
    assert m, "缺少 --side-muted 令牌"
    fg = m.group(1)
    bg = re.search(r"\.sidebar\s*\{[^}]*linear-gradient\(180deg,\s*(#[0-9a-fA-F]{6})", CSS_v616).group(1)
    r = _ratio_v616(fg, bg)
    assert r >= 4.5, "--side-muted %s 压在侧栏底 %s 上只有 %.2f:1" % (fg, bg, r)
    # 侧栏内的弱化文字必须改用这个令牌，不能再拿浅主题的 --muted2 顶
    for sel in (".side-group-head", ".side-group-edit"):
        i = CSS_v616.index(sel)
        assert "var(--side-muted)" in CSS_v616[i:i + 260], sel


def test_archived_rows_are_gone_from_the_sidebar_rail():
    """v1.0.642 口径变更：归档项**不再进侧栏任务列表**（原先是灰化排在末尾一段），
    落脚地改到「设置 → 已归档任务」。所以这条锁从"归档行不许用 opacity 弱化"
    改成"归档行在侧栏里根本不该再存在"——`.arch` 选择器与灰化色一起删掉，
    留着一个永不命中的选择器就是下一个"看着还在其实已失效"。"""
    assert ".tr-item.arch" not in CSS_v616 and ".arch" not in CSS_v616, \
        "侧栏已不再渲染归档行，`.arch` 规则要一起删（留着就是永不命中的死选择器）"


def test_focus_ring_covers_tabindex_rows():
    """v1.0.650：原来用「文件里第一个 :focus-visible 前后 ±200/600 字」取窗口——
    新增任何一条更早的 :focus-visible 规则都会把窗口挪走（本版本就中招一次）。
    改成按选择器本身找规则，判据不变：这两条都必须带可见 outline。"""
    for sel in ('[tabindex="0"]:focus-visible', ".tr-item:focus-visible"):
        i = CSS_v616.index(sel)
        assert "outline" in CSS_v616[i:i + 260], f"{sel} 丢了可见焦点环"


def test_clickable_rows_are_keyboard_reachable():
    assert 'div.setAttribute("role", "button")' in _read_v616("js", "02-nav-quicklinks.js")
    assert 'el.setAttribute("role","button")' in WIN
    rows = [l for l in CHAT.splitlines() if 'class="tr-item' in l]
    assert len(rows) >= 3, rows
    assert all('tabindex="0"' in l and 'role="button"' in l for l in rows), \
        [l[:60] for l in rows if 'tabindex="0"' not in l]
    assert 'e.key !== "Enter"' in INIT and "t.click()" in INIT, "缺 Enter/Space → click 转接"


def test_status_spans_are_announced():
    assert 'id="opState" aria-live="polite"' in HTML
    assert 'id="setState" aria-live="polite"' in HTML


def test_failure_paths_surface_something():
    assert "_winListFailed" in WIN and "窗口列表读取失败" in WIN
    i = WIN.index("async function refreshWindows")
    assert "_winListFailed(" in WIN[i:i + 400], "拉取失败又变回静默 return"
    assert "截图读取失败" in WIN
    i = MOD.index("async function loadModels")
    seg = MOD[i:i + 1600]   # v1.0.801：loadModels 头部多了议事大厅配置读取，窗口放宽
    assert "Array.isArray" in seg and "模型列表读取失败" in seg
    assert "finally{ btn.disabled = false; }" in EXP, "保存按钮仍会在失败后永久禁用"


def test_escaping_is_consistent_across_surfaces():
    assert "escapeHtml(it.ts)" in WS, "记忆时间戳仍是不转义的模型产出"
    # v1.0.666（用户："带颜色的图标都换成统一素色的"）：连接器 icon 原先
    # escapeHtml 转义后原样内联；现走 icAny 渲染期翻译——未命中映射返回空串，
    # 页面可控输入永不原样进 innerHTML，XSS 面比转义更窄。锁不变量（icAny 参与渲染），
    # 不再锁旧字面量。
    assert 'icAny(c.icon||"plug")' in CONN, "连接器 icon 改走 icAny 后不得回退为裸内联"
    assert "jsStr(e.id)" in EXP, "经验 id 仍裸拼进 onclick"


def test_code_point_safe_truncation():
    assert "function safeSlice" in CORE and "Array.from" in CORE
    # 先剥 // 注释：本项目注释惯例是「WHY + 引用被替换掉的旧写法原文」，
    # 不剥就会把我自己写的 `t.slice(0,18)` 说明文字判成"残留未清"（本轮已踩三次）。
    win_code = re.sub(r"//[^\n]*", "", WIN)
    chat_code = re.sub(r"//[^\n]*", "", CHAT)
    assert ".slice(0,14)" not in win_code and "t.slice(0,18)" not in chat_code
    assert "safeSlice(t,14)" in CHAT and "safeSlice(pw.title" in WIN


def test_no_new_inline_hex_in_touched_spots():
    code = re.sub(r"//[^\n]*", "", WS)
    for hexcol in ("#fef3c7", "#b45309", "#d97706"):
        assert hexcol not in code, "%s 又回到内联硬编码" % hexcol
    assert ".tag.wrn" in CSS_v616 and "var(--warn-bg)" in CSS_v616[CSS_v616.index(".tag.wrn"):CSS_v616.index(".tag.wrn") + 160]
    for hexcol in ("#c0392b", "color:#888", "dashed #ccc"):
        assert hexcol not in HTML, hexcol

# ============================================================ 来自 test_v633_sidebar.py（v1.0.633）
import os
import re

def _src_v633(*rel):
    return io.open(os.path.join(ROOT, *rel), encoding="utf-8").read()


HTML_v633 = _src_v633("index.html")
CSS_v633 = _src_v633("css", "style.css")
JS02 = _src_v633("js", "02-nav-quicklinks.js")
JS10 = _src_v633("js", "10-chat.js")
JS11 = _src_v633("js", "11-workspace-kb-study.js")
JS12 = _src_v633("js", "12-init.js")


def _navmore_block():
    i = HTML_v633.find('id="navMore"')
    return HTML_v633[i:HTML_v633.find('data-view="help"', i)]


# ---------------------------------------------------------------- 结构
def test_quick_group_is_the_first_thing_in_the_nav():
    """v1.0.644（用户："快捷入口 放工作台按钮上面"）：分组是 .nav 的第一个子元素，
    不再寄存在「➕ 更多」里——它是"发起一次任务"的入口，不该埋在一个默认收起的折叠组下面。"""
    i = HTML_v633.find('<nav class="nav">')
    assert i > 0
    first = HTML_v633[i + len('<nav class="nav">'):].lstrip()
    # 允许紧跟一段注释，注释之后第一个元素必须是分组本身
    first = re.sub(r"^\s*<!--.*?-->\s*", "", first, flags=re.S)
    assert first.startswith('<div class="side-group collapsed" id="quickGroup">'), first[:120]
    assert 'id="quickLinksBox"' in HTML_v633[:HTML_v633.find('data-view="work"')], "分组体被留在了「更多」里"


def test_quick_group_is_out_of_nav_more_and_not_duplicated():
    """挪位置最容易留的尾：老副本没删干净 ⇒ 两个 id="quickGroup"，$() 只认第一个，
    于是「更多」里那份永远空着，用户以为快捷入口没了。"""
    assert HTML_v633.count('id="quickGroup"') == 1, HTML_v633.count('id="quickGroup"')
    assert HTML_v633.count('id="quickLinksBox"') == 1
    blk = _navmore_block()
    assert 'class="side-group' not in blk, "「更多」里还留着一份分组"
    assert "快捷入口" not in HTML_v633[HTML_v633.find('id="navMoreBtn"'):HTML_v633.find('id="navMore"')], \
        "「更多」的 title 还在承诺一个里面没有的入口"


def test_auto_task_group_is_gone():
    """v1.0.635（用户要求）：「🤖 自动任务」分组删除，auto_send 条目并回快捷入口。"""
    assert 'id="autoGroup"' not in HTML_v633 and 'id="autoLinksBox"' not in HTML_v633
    assert "renderAutoLinks" not in JS02


def test_quick_group_sits_above_every_view_item():
    blk = HTML_v633[HTML_v633.find('<nav class="nav">'):HTML_v633.find("</nav>")]
    i_q = blk.find('id="quickGroup"')
    order = ["work", "chat", "knowledge", "settings"]
    pos = [blk.find('data-view="%s"' % v) for v in order]
    assert -1 < i_q < min(pos), (i_q, pos)


def test_no_side_group_left_outside_nav():
    """任务区与状态条之间不该再夹着常驻分组（用户要的就是这块位置）。"""
    i = HTML_v633.find('id="taskSec"')
    j = HTML_v633.find("</aside>", i)
    seg = HTML_v633[i:j]
    assert 'class="side-group"' not in seg, seg[:300]


def test_quick_group_is_collapsed_in_the_markup():
    """"默认折叠"要在 JS 跑之前就已成立：HTML_v633 自带 collapsed（首帧不会闪一下展开），
    JS 侧的默认判据是"没写过就等于折叠"——只有显式 "0" 才算用户点开过。"""
    i = HTML_v633.find('<div class="side-group collapsed" id="quickGroup">')
    assert i > 0, "分组首帧不是折叠态"
    caret = HTML_v633[i:i + 900]
    assert 'aria-expanded="false"' in caret, "折叠态箭头没有 aria-expanded，首帧指向错误"
    m = re.search(r'let __quickFolded = [^\n]*getItem\("__quickFold"\)\s*!==\s*"(\d)"', JS02)
    assert m, "读不到分组折叠态的默认判据"
    assert m.group(1) == "0", \
        '默认判据改成 !== "%s" 了：没写过偏好的人一开机就看见分组摊开——用户要的是默认折叠' % m.group(1)


def test_group_fold_button_uses_the_unified_primitive():
    """v1.0.633 撤掉折叠钮是为了"别两层折叠"；v1.0.635 按用户要求把快捷入口做成
    默认折叠——但折叠钮必须用统一原语（class 带 fold-ic、状态走 aria-expanded），
    别再各写一套换字的按钮。"""
    i = HTML_v633.find('id="quickFoldBtn"')
    assert i > 0, "快捷入口分组没有折叠钮（用户要求默认折叠）"
    tag = HTML_v633[HTML_v633.rfind("<button", 0, i):i + 220]
    assert "fold-ic" in tag and 'aria-expanded="false"' in tag, tag
    assert "autoFoldBtn" not in HTML_v633, "自动任务的折叠钮该随分组一起消失"


def test_dead_fold_functions_are_not_referenced_anywhere():
    """经典脚本里一个悬空调用只中断那一行，界面表现是"少了半块"且没有任何提示。"""
    for name, src in (("10", JS10), ("11", JS11), ("12", JS12)):
        for fn in ("applyAutoFold(", "applyQuickFold(", "toggleAutoFold(", "renderAutoLinks("):
            assert fn not in src, f"js/{name} 还在引用已删除的 {fn}"
    # 「更多」里的快捷入口折叠只允许存在于 02（定义 + 钮的 onclick）
    assert JS02.count("function applyQuickFold") == 1


def test_stowaway_preference_is_really_gone():
    """设置页那个「自动任务分组默认收起」开关已经不驱动任何东西——留着就是一句不再生效的承诺。"""
    assert "opt_auto_fold" not in HTML_v633
    assert "opt_auto_fold" not in JS11
    # 只盯"真的在读写这个键"，注释里提到它正是为了说明它没了
    assert 'getItem("__autoFold"' not in JS02 and 'setItem("__autoFold"' not in JS02


# ---------------------------------------------------------------- 空间真的让给任务区
def test_tasksec_no_longer_capped_at_38vh():
    """.tasksec 的 38vh 上限是"下面还压着两个常驻分组"时代的分配，不撤掉等于白挪。"""
    i = CSS_v633.find(".tasksec {")
    body = CSS_v633[i:CSS_v633.find("}", i)]
    assert "max-height:none" in body, body
    assert "38vh" not in body


def test_nav_yields_space_and_scrolls_instead_of_growing():
    i = CSS_v633.find(".nav {")
    body = CSS_v633[i:CSS_v633.find("}", i)]
    assert "flex:0 1 auto" in body, "导航还在 flex-grow，抢的就是任务列表的剩余空间"
    assert "max-height" in body and "overflow:auto" in body, "「更多」展开时导航要自己滚动，别顶穿侧栏"
    assert "min-height:158px" in body, "v1.0.591 的保底高度不能退（窗口一矮导航被挤到 16px 那次）"


def test_groups_inside_more_are_not_nested_scrollers():
    """v1.0.644 起分组直接装在已经滚动的 .nav 里：外层滚 + 内层 max-height:30vh/overflow
    就是双层滚动条（滚轮一卡就找不到列表）。30vh 那条帽必须留在基础规则之外。"""
    blk = CSS_v633[CSS_v633.find(".side-group {"):]
    blk = blk[:blk.find("}")]
    assert "max-height" not in blk and "overflow" not in blk, blk


# ---------------------------------------------------------------- 任务区显示
def test_running_rows_get_pinned_and_counted():
    # 先剥注释：本轮解释"为什么撤掉归档段"的注释里就原样引用着「已归档」，
    # 不剥的话这条锁会被自己的文档判红（本项目注释风格的老坑）。
    js10 = _code_only(JS10, "js")
    seg = js10[js10.find("function renderTaskRail"):]
    seg = seg[:seg.find("\nfunction ", 10)]
    assert "进行中" in seg, "运行中的任务没有单独成段/计数"
    # v1.0.642：归档段整段撤掉——归档即离开任务列表，落脚地是「设置 → 已归档任务」。
    assert "已归档" not in seg, "侧栏又在渲染归档段（用户要求归档后不在任务模块显示）"
    assert "m.archived" in seg, "没有把归档项挡在列表之外"
    assert "filter(_trRunning)" in seg


def test_day_headers_are_sticky_and_titles_wrap_two_lines():
    assert re.search(r"\.tr-day \{[^}]*position:sticky", CSS_v633, re.S), "长列表滚动时日期头要吸顶"
    i = CSS_v633.find(".tasksec .tr-t {")
    body = CSS_v633[i:CSS_v633.find("}", i)]
    assert "-webkit-line-clamp:2" in body, body
    assert "white-space:nowrap" not in body, "还是单行省略号＝两行截断没落地"


def test_render_task_rail_stays_under_the_giant_function_ratchet():
    """B9 棘轮的直接受益例子：这次给渲染加了三件事，靠抽 _trRow/_trSection 才没越线。"""
    seg = JS10[JS10.find("function renderTaskRail"):]
    seg = seg[:seg.find("\nfunction ", 10)]
    assert seg.count("\n") < 100, seg.count("\n")
    for helper in ("function _trRow(", "function _trSection(", "function _trRunning("):
        assert helper in JS10, helper


# ---------------------------------------------------------------- v1.0.635 状态条钉底
def _code_only(text, kind):
    """剥掉注释再扫——这些锁要管的是**代码**，而注释里恰恰会提到被删掉的旧写法
    （本轮就自己咬过自己：解释"为什么删 .side-fold.on{transform}"的注释把锁判红了）。"""
    if kind == "html":
        return re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    s = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    if kind == "js":
        # 只剥整行注释：`//` 也出现在 "https://…" 字符串里，全局剥会把代码一起吞掉
        s = re.sub(r"(?m)^[ \t]*//.*$", " ", s)
    return s


def _rule(css, selector):
    """取该选择器**所有**规则体（.side-foot 在深浅主题下各有一条，只看第一条会测错东西）。"""
    return [m.group(0) for m in re.finditer(re.escape(selector) + r"\s*\{[^}]*\}", css)]


def test_status_bar_is_pinned_to_the_sidebar_bottom():
    """用户截图实锤：任务区一折叠，状态三圆点就飘到面板中间。
    侧栏是 flex 纵向列，剩余空间出现在状态条**之下**时它就往上走——只能靠 margin-top:auto 顶住。"""
    rules = [r for r in _rule(_code_only(CSS_v633, "css"), ".side-foot") if "padding" in r]
    assert rules, "找不到 .side-foot 的主规则"
    joined = " ".join(rules)
    assert "margin-top:auto" in joined, joined
    assert "flex:0 0 auto" in joined, joined


# ---------------------------------------------------------------- v1.0.635 折叠图标统一
def test_fold_primitive_exists_and_owns_the_glyph():
    """字形写在 CSS_v633 里、状态走 aria-expanded——这是"统一"的技术含义。"""
    css = _code_only(CSS_v633, "css")
    assert re.search(r"\.fold-ic::before\s*,\s*\.fold-caret::before\s*\{[^}]*content:\"▾\"", css, re.S), \
        "折叠字形没有收敛到一处"
    assert re.search(r"\[aria-expanded=\"false\"\][^{]*\{[^}]*rotate\(-90deg\)", css, re.S), \
        "收起态没通过 aria-expanded 旋转箭头"


def test_js_no_longer_swaps_fold_glyphs():
    """JS 里不许再出现 textContent=\"▶\"/\"▼\"/\"▸\"/\"▴\"/\"»\"/\"«\" 或「▾ 折叠」这类换字。
    换字就是"同一个动作五种画法"的根源，也让按钮在 JS 跑之前短暂显示错方向。"""
    banned = ('="▶"', '="▼"', '="▸"', '="▴"', '="»"', '="«"', "▾ 折叠", "▸ 展开")
    for name, src in (("02", JS02), ("04", _src_v633("js", "04-skills.js")),
                      ("06", _src_v633("js", "06-windows.js")), ("10", JS10),
                      ("11", JS11), ("12", JS12)):
        code = _code_only(src, "js")
        for b in banned:
            assert b not in code, f"js/{name} 仍在用换字表达折叠状态：{b}"


def test_set_fold_is_the_single_writer_of_fold_state():
    js = _src_v633("js", "02-nav-quicklinks.js")
    assert "function setFold(" in js, "没有统一入口"
    for name, src in (("10", JS10), ("11", JS11), ("04", _src_v633("js", "04-skills.js")),
                      ("06", _src_v633("js", "06-windows.js")), ("12", JS12)):
        assert "setFold(" in src or "aria-expanded" not in src, f"js/{name} 绕开了 setFold"


def test_active_state_no_longer_rotates_the_batch_button():
    """`.side-fold.on{transform:rotate(180deg)}` 本意是给"展开中的折叠钮"转向，
    但 .on 同时是 ☑ 批量管理的激活态——进入批量模式时那个对勾会上下颠倒。"""
    css = _code_only(CSS_v633, "css")
    assert not re.search(r"\.side-fold\.on\s*\{[^}]*transform", css, re.S), \
        "☑ 激活态又会被转 180° 了"
    assert not re.search(r"\.livecard\.collapsed \.foldbtn\s*\{[^}]*transform", css, re.S), \
        "折叠钮转向该由 aria-expanded 统一表达"


def test_nav_sub_items_share_the_top_level_font_size():
    """v1.0.643（用户："模板 技能中心 经验库一直到帮助 这几个按钮字的大小和工作台/学习中心/
    助手对话保持一致"）：原先同一列里三种字号（顶层 13px / 子项 12px / 组标题 11px），
    看着像这些入口低一等。层级交给缩进去表达，字号统一跟 `.nav-item`。
    v1.0.644：分组升到导航顶端后，组标题的选择器从 `.nav-more .side-group-head` 回到基础
    规则 `.side-group-head`——判据没变，只是它终于和邻居同级了。"""
    css = _code_only(CSS_v633, "css")
    top = re.search(r"\.nav-item \{[^}]*\}", css).group(0)
    assert "font-size:var(--fs-md)" in top, "顶层字号被改动过，下面两条比的就不是同一个基准"
    assert not re.search(r"\.nav-more \.nav-sub\s*\{[^}]*font-size", css), \
        "「更多」子项又被单独压小了"
    head = re.search(r"\.side-group-head \{[^}]*\}", css).group(0)
    assert "font-size:var(--fs-md)" in head, \
        "组标题还停在 --fs-xs：它是导航第一行，邻居全 13px 它留 11px 就是一列三种字号"


def test_nav_separator_is_actually_drawn():
    """v1.0.355 那句"设置移到导航最底部，加分隔线与功能视图区隔"一直没落地：
    `.nav-sep` 只有浅色主题的 border-top-color 和细条模式的 margin 两条覆盖规则，
    基础规则整条不存在 ⇒ 那根线从来没画出来过。快捷入口分组自己也要一根同款收尾线，
    顺手把标度定在一条地方。"""
    css = _code_only(CSS_v633, "css")
    sep = re.search(r"\.nav-sep \{([^}]*)\}", css).group(1)
    assert "border-top:1px solid" in sep, sep
    grp = re.search(r"\.side-group \{([^}]*)\}", css, re.S).group(1)
    assert "border-bottom:1px solid" in grp, grp


def test_help_text_no_longer_points_at_the_deleted_group():
    """口径同步：帮助/编辑器说明里若还写「🤖 自动任务」分组，用户会照着找一个不存在的东西。"""
    body = _code_only(HTML_v633, "html")
    assert "🤖 自动任务" not in body, "index.html 正文仍在指引已删除的分组"


# ---------------------------------------------------------------- v1.0.636 默认宽度 / 折叠留白
def test_folded_tasksec_releases_the_min_height():
    """用户第二张截图：任务区折叠后仍空一大片。
    `.tasksec.folded{flex:0 0 auto}` 只让它"不再长大"，基础规则的 min-height:140px
    仍然兜着——实测折叠态 139px 而标题行只有 39px。折叠必须连 min-height 一起撤。"""
    css = _code_only(CSS_v633, "css")
    folded = _rule(css, ".tasksec.folded")
    assert folded, "找不到 .tasksec.folded 规则"
    assert "min-height:0" in folded[0], folded[0]
    assert any("min-height:140px" in r for r in _rule(css, ".tasksec")), \
        "展开态的 140px 保底不能一起删（v1.0.591：窗口一矮列表被挤没那次）"


def test_default_sidebar_width_clears_the_tagged_rows():
    """192 不是拍脑袋：headless 扫过 168/176/184/192（build/_test_sidebar_v636.py），
    前三档下「学习中心」「持续答题」仍被截成省略号——图标 + 名字 + 行尾「即发/🔁」
    徽章一起吃宽度。低于这个值就是回归。"""
    m = re.search(r"\.sidebar\s*\{\s*width:var\(--sbw,\s*(\d+)px\)", _code_only(CSS_v633, "css"))
    assert m, "读不到侧栏默认宽"
    assert int(m.group(1)) >= 192, "侧栏默认宽退回 %s px，快捷入口条目又要截断" % m.group(1)


def test_reset_does_not_recopy_the_default_width():
    """「双击恢复默认」原先在 JS 里又写了一遍 168px——改 CSS_v633 默认值时它不会跟着改。
    正确做法是抹掉行内值与记忆，让 CSS_v633 的 var() 兜底成为唯一事实源。"""
    js = _code_only(JS02, "js")
    assert not re.search(r'setProperty\(\s*["\']--sbw["\']\s*,\s*["\']\d+px["\']', js), \
        "JS 里又手抄了一个默认宽度"
    assert not re.search(r'setItem\(\s*["\']sbw["\']\s*,\s*["\']\d+["\']', js), \
        "恢复默认不该把宽度值写回 localStorage"


def test_builtin_names_dropped_the_suffix_the_badge_already_says():
    """「(无人值守)」是 v1.0.251「🤖 自动任务」分组时代的唯一信号；v1.0.635 分组并回
    快捷入口、改由行尾「即发」徽章表达之后，它成了 5 个纯冗余字符，正好挤掉名字。"""
    js = _code_only(JS02, "js")
    seg = js[js.index("const QUICK_LINKS_DEFAULT"):js.index("let __quickLinks")]
    assert "(无人值守)" not in seg, "内置入口名还带着与「即发」重复的后缀"


def test_legacy_names_are_migrated_before_render():
    """改名只动了内置默认值——用户 config 里存的还是旧名，所以载入时必须按 id 换过来。
    只认旧默认名：用户自己改过的名字不许被覆盖。"""
    js = _code_only(JS02, "js")
    assert "function migrateBuiltinNames(" in js, "没有载入期改名这一步"
    # v1.0.768（学习模块移除）：study_auto 已从改名表退役，剩余项是 exam_auto
    assert '"持续答题(无人值守)": "持续答题"' in js.replace("  ", " "), "改名表少了持续答题"
    seg = js[js.index("async function loadQuickLinks"):]
    seg = seg[:seg.index("renderQuickLinks()")]
    assert "migrateBuiltinNames(__quickLinks)" in seg, "改名迁移没在渲染之前跑"


def test_help_text_points_at_labels_users_actually_see():
    body = _code_only(HTML_v633, "html")
    for old in ("学习中心(无人值守)", "持续答题(无人值守)"):
        assert old not in body, "帮助正文仍指引界面上已不存在的入口名：%s" % old

# ============================================================ 来自 test_v637_railfold.py（v1.0.637）
import os
import re

def _src_v637(*rel):
    return io.open(os.path.join(ROOT, *rel), encoding="utf-8").read()


def _code_only_v637(text, kind="js"):
    """剥注释再扫：本项目的注释风格是「WHY + 引用被替换掉的旧写法」，直接 grep 会自己咬自己。"""
    s = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    if kind == "js":
        s = re.sub(r"(?m)^[ \t]*//.*$", " ", s)
    return s


CSS_v637 = _src_v637("css", "style.css")
HTML_v637 = _src_v637("index.html")
# ---------------------------------------------------------------- 唯一写入点
def test_apply_rail_fold_is_the_single_writer_of_the_three_effects():
    """折叠任务区同时是三件事：收列表、放宽导航上限、联动展开「更多」。
    分三处写就一定会漏一处——所以要求它们集中在 applyRailFold 一个函数里。"""
    i = JS10.index("function applyRailFold(")
    body = JS10[i:JS10.index("\nfunction ", i + 10)]
    for token in ('classList.toggle("folded"', 'classList.toggle("rail-folded"',
                  "setFold(", "forceNavMoreForRail("):
        assert token in body, "applyRailFold 少了这一件事：%s" % token


def test_no_other_place_writes_the_tasksec_fold_classes():
    """别处再写一次任务区的 folded / rail-folded，就是第二个事实源
    （v1.0.636 刚为 --sbw 手抄道过歉）。
    注意 `folded` 这个词在本项目里还被别人用着——js/09 的 `.tool-body.folded` 是
    工具参数折叠，跟任务区无关，所以这里按**接收者**（taskSec 那个 sec）来判，不按类名判。"""
    hits = []
    for fn in os.listdir(JS_DIR):
        if not fn.endswith(".js"):
            continue
        src = _code_only_v637(_src_v637("js", fn))
        hits += [(fn, m.group(0)) for m in re.finditer(
            r'\w*[sS]ec\.classList\.(?:toggle|add|remove)\(\s*"folded"|classList\.toggle\(\s*"rail-folded"', src)]
    assert len(hits) == 2, "任务区折叠类被写了 %d 处（应只有 applyRailFold 里的 2 句）：%s" % (len(hits), hits)
    assert all(fn == "10-chat.js" for fn, _ in hits), hits


def test_toggle_task_rail_delegates_and_only_persists():
    body = JS10[JS10.index("function toggleTaskRail("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "applyRailFold(" in body, "toggleTaskRail 没走唯一写入点"
    assert 'lsSet("taskRailFold"' in body


# ---------------------------------------------------------------- 上限只撤折叠态
def test_nav_cap_is_lifted_only_in_the_folded_state():
    css = _code_only_v637(CSS_v637, "css")
    m = re.search(r"\.sidebar\.rail-folded \.nav \{([^}]*)\}", css)
    assert m and "max-height:none" in m.group(1), "折叠态没放宽 .nav 上限——空白只是搬进滚动条"
    base = re.search(r"\.nav \{([^}]*)\}", css).group(1)
    assert "max-height:58vh" in base, "展开态的 58vh 上限不能一起撤（窗口一矮导航会顶穿侧栏）"
    assert "min-height:158px" in base, "v1.0.591 的导航保底高度不能丢"


# ---------------------------------------------------------------- 偏好 vs 联动临时态
def test_linkage_never_writes_the_user_preference():
    """navMoreOpen 是用户偏好；任务区折叠带出来的展开是临时态，落盘就会"下次启动莫名是开的"。"""
    body = JS02[JS02.index("function setNavMoreOpen("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "persist !== false" in body, "setNavMoreOpen 无条件写偏好"
    forced = JS02[JS02.index("function forceNavMoreForRail("):]
    forced = forced[:forced.index("\n(function", 10)]
    for call in re.findall(r"setNavMoreOpen\(([^)]*)\)", forced):
        assert "false" in call, "联动里这一句会写偏好：%s" % call


def test_manual_click_takes_over_from_the_linkage():
    """用户在折叠期间手动点「更多」，联动必须让路——否则刚点就被下一次刷新盖回去。"""
    body = JS02[JS02.index("function toggleNavMore("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "__moreForced = false" in body, "toggleNavMore 没解除联动"
    unfold = JS02[JS02.index("function forceNavMoreForRail("):]
    unfold = unfold[:unfold.index("\n(function", 10)]
    assert "getItem(\"navMoreOpen\")" in unfold, "任务区展开后没回到偏好态"


def test_collapsing_the_sidebar_does_not_write_the_more_preference():
    """收成 54px 图标条会强制隐藏「更多」子菜单，但那是**视图动作**——
    原先它调 toggleNavMore()，等于"收个侧栏"就把 navMoreOpen 落盘成关闭，
    再展开时联动也接不回来（偏好已经是关闭了）。"""
    body = _code_only_v637(JS02)
    body = body[body.index("function toggleSidebar("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "toggleNavMore()" not in body, "toggleSidebar 又用手动切换来隐藏子菜单（会写偏好）"
    assert "setNavMoreOpen(false, false)" in body, "隐藏子菜单没走不写偏好的那条路"
    assert "applyRailFold(true)" in body, "重新展开图标条时没把联动补回来"


# ---------------------------------------------------------------- 快捷入口不再是被联动的一级
def test_quick_group_is_never_auto_expanded_by_the_rail():
    """v1.0.644（用户："快捷入口 放工作台按钮上面 且默认折叠，需要用户使用再去点展开按钮"）：
    v1.0.638 加的第二级填充整条撤掉。当时的判据是分组埋在「更多」里、折叠任务区是唯一把它
    掏出来的机会；现在它是导航第一行、随时可达，再自动摊开就变成"我没点它自己开了"。
    留这条锁是为了防止哪天又"顺手"把联动加回来——那块空白的代价用户已经知情。"""
    assert "forceQuickForRail" not in _code_only_v637(JS02, "js"), "快捷入口的联动展开函数又长回来了"
    assert "__quickForced" not in _code_only_v637(JS02, "js"), "又用「联动态」覆盖用户的手动折叠"
    body = JS10[JS10.index("function applyRailFold("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "forceQuickForRail" not in body, "applyRailFold 又去摊快捷入口了"
    assert "forceNavMoreForRail(fold)" in body, "第一级「更多」的接手不能一起删掉"


def test_quick_fold_always_persists():
    """没有联动之后，setQuickCollapsed 只剩"用户点的"这一种调用来源——
    再留 persist=false 这条支路就是一个永远走不到、却允许静默不写偏好的口子。"""
    body = JS02[JS02.index("function setQuickCollapsed("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "__quickFolded = collapsed" in body, "内存态没同步——重绘会把 DOM 打回原形"
    assert "applyQuickFold()" in body, "没落到 DOM"
    assert "persist" not in body, "还留着不写偏好的支路"
    assert 'lsSet("__quickFold"' in body, "折叠状态没写进偏好"


def test_more_handle_is_locked_while_the_rail_is_folded():
    """用户实报："只要把更多折叠回去以后就会出现空白"。折叠期间「更多」就是这块空间的
    唯一 occupant，收起它 = 空白立刻回来，所以两道一起上：函数里先拦（键盘/脚本也走得通），
    CSS_v637 再把箭头隐掉（不给一个点不动的钮）。"""
    body = JS02[JS02.index("function toggleNavMore("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "if(railFolded())" in body, "toggleNavMore 没有折叠期拦截"
    assert body.index("railFolded()") < body.index("setNavMoreOpen("), "拦截排在改状态之后"
    css = _code_only_v637(CSS_v637, "css")
    assert re.search(r"\.sidebar\.rail-folded \.nm-caret \{ display:none", css), \
        "折叠期间没把「更多」的箭头隐掉"


def test_quick_group_fold_is_never_locked_by_the_rail():
    """v1.0.640（用户澄清）：快捷入口与模板/技能中心/经验库是**同级入口**，只是自带一个列表，
    收起这个列表是它自己的事。v1.0.639 我把它跟「更多」一起锁了，那是锁错对象——
    任务区的状态不该没收一个平级模块的折叠能力。"""
    body = JS02[JS02.index("function toggleQuickFold("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "railFolded()" not in body, "toggleQuickFold 又被任务区锁住了"
    css = _code_only_v637(CSS_v637, "css")
    i = css.index(".sidebar.rail-folded .nm-caret")
    assert "#quickFoldBtn" not in css[i:i + 200], "折叠期间又把快捷入口的钮隐掉了"


def test_quick_group_head_reads_as_a_peer_row():
    """「平级」在界面上的落点：折叠钮在行尾（与「更多」箭头同一个位置同一个尺寸），
    行首不摆 24px 方框——否则它看着像"一个容器"而不是一条入口。
    v1.0.644 之后整行还是把手，所以行内两枚按钮必须挡住冒泡，不然点「✏️ 编辑」
    会连带把分组收起（弹窗开着、列表没了）。"""
    i = HTML_v637.index('id="quickGroup"')
    head = HTML_v637[i:HTML_v637.index("side-group-body", i)]
    btn = head[head.rindex("<button", 0, head.index("quickFoldBtn")):]
    btn = btn[:btn.index(">")]
    assert "quick-caret" in btn and "side-fold" not in btn, btn
    # v1.0.665：⚡ 换统一 SVG（data-ic="bolt"），label「快捷入口」仍在——
    # 断言点仍是「分组 label 在折叠钮之前」（折叠钮在行尾），只把 emoji 标记换成 label 文本。
    assert head.index("快捷入口") < head.index("quickFoldBtn"), "折叠钮还在行首"
    assert "fold-ic" in btn, "字形仍要来自统一原语"
    assert 'class="side-group-head" onclick="toggleQuickFold()"' in head, "整行不再是把手"
    assert head.count("event.stopPropagation()") == 2, "行内按钮没挡住冒泡（编辑会顺带收起分组）"


def test_manual_quick_toggle_takes_over():
    body = JS02[JS02.index("function toggleQuickFold("):]
    body = body[:body.index("\nfunction ", 10)]
    assert "setQuickCollapsed(!__quickFolded)" in body, "手动切换没走唯一的写入函数"
    assert "railFolded()" not in body, "v1.0.640 那条仍然成立：这颗钮不被任务区锁"


def test_fold_memory_is_restored_at_sidebar_init_not_in_list_render():
    """折叠记忆原先挂在 renderTaskRail() 末尾：列表接口没回来/拉失败时记忆整个不生效，
    而每 10 秒的静默轮询又把它重刷一遍。侧栏状态不该依赖列表数据。"""
    assert 'applyRailFold(localStorage.getItem("taskRailFold")' in _code_only_v637(JS02), \
        "initSidebarLayout 里没有折叠记忆恢复"
    js10 = _code_only_v637(JS10)
    assert 'getItem("taskRailFold")' not in js10, "renderTaskRail 还在自己读折叠记忆"
    assert 'lsSet("taskRailFold"' in js10, "toggleTaskRail 该继续写记忆"

# ============================================================ 来自 test_v645_layout_replay.py（v1.0.645）
import json
import os
import re
import sys
import tempfile

import pytest

sys.path.insert(0, ROOT)

import core                                                    # noqa: E402
from services import conversations                             # noqa: E402


def _src_v645(*rel):
    return io.open(os.path.join(ROOT, *rel), encoding="utf-8").read()


def _code(text, kind="js"):
    s = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    if kind == "js":
        s = re.sub(r"(?m)^[ \t]*//.*$", " ", s)
    elif kind == "html":
        s = re.sub(r"<!--.*?-->", " ", s, flags=re.S)
    return s


JS09, JS10 = _src_v645("js", "09-chat-render.js"), _src_v645("js", "10-chat.js")


@pytest.fixture
def tmp_ws(monkeypatch):
    # 目录**必须真叫「产物库」**、并且住在 `<base>/dist/产物库` 这层结构里：
    # resolve_workspace_ref 认「产物库/产出/x.md」是拿"运行目录的父目录 + 原样路径"去试的，
    # 而 _locatable_outside 第一条就把"软件自己那棵树"（= 产物库的父目录）整片排掉——
    # 两个条件任一不满足，测试要么测不到那条分支，要么把本该放行的桌面判成拒绝。
    base = tempfile.mkdtemp(prefix="wec_v645_")
    d = os.path.join(base, "dist", "产物库")
    os.makedirs(d, exist_ok=True)
    monkeypatch.setattr(core.paths, "workspace_root", lambda: d)
    monkeypatch.setattr(conversations, "workspace_root", lambda: d)
    os.makedirs(os.path.join(d, "会话"), exist_ok=True)
    return d


def _desk(tmp_ws):
    """产物库、软件目录之外的假桌面。"""
    base = os.path.dirname(os.path.dirname(tmp_ws))
    home = os.path.join(base, "Desktop")
    os.makedirs(home, exist_ok=True)
    return home


# ---------------------------------------------------------------- 存储层
def test_blocks_round_trip_and_old_shape_unchanged(tmp_ws):
    cid = conversations.create("版式复原")
    conversations.append_message(cid, "user", "帮我出一份月报")
    conversations.append_message(cid, "agent", "已生成 产物库/产出/月报.md",
                                 blocks=[{"k": "tool", "name": "write_file", "step": 1,
                                          "args": '{"path":"a.md"}', "res": '{"ok":true}',
                                          "ok": True, "path": "产物库/产出/月报.md"}])
    msgs = conversations.load(cid)["messages"]
    assert "blocks" not in msgs[0], "user 消息没传 blocks 就不该多出这个键（老会话形状不许变）"
    b = msgs[1].get("blocks")
    assert b and b[0]["k"] == "tool" and b[0]["path"].endswith("月报.md"), b


def test_clamp_blocks_caps_whitelist_and_marks_the_cut(tmp_ws):
    long_args = "x" * 9000
    blocks = [{"k": "tool", "name": "t%d" % i, "args": long_args, "step": i,
               "injected": "不该存的键"} for i in range(200)]
    blocks.insert(3, "不是 dict 的一条")
    out = conversations._clamp_blocks(blocks)
    assert len(out) == conversations._BLOCKS_MAX + 1, len(out)
    assert out[-1]["k"] == "more" and out[-1]["n"] == len(blocks) - conversations._BLOCKS_MAX, out[-1]
    assert all(len(b.get("args", "")) <= conversations._BLOCK_FIELD_MAX["args"] for b in out)
    assert all("injected" not in b for b in out), "字段白名单没生效：任意键都能跟着落盘"
    assert all(b.get("k") for b in out)


def test_render_log_never_enters_llm_context(tmp_ws):
    """blocks 是给界面重放用的，不是给模型看的。混进上下文等于把 60 步工具入参
    每轮再喂一遍——本地模型直接被顶爆（v1.0.628 就是被 20×20000 字历史撑爆那一类）。"""
    cid = conversations.create("上下文纯净")
    conversations.append_message(cid, "user", "跑一个长任务")
    conversations.append_message(cid, "agent", "完成", blocks=[
        {"k": "tool", "name": "run_cmd", "args": "y" * 3000, "res": "z" * 3000, "ok": True}])
    hist = conversations.history_messages(cid)
    assert hist and all(set(m.keys()) == {"role", "content"} for m in hist), hist
    assert "run_cmd" not in json.dumps(hist, ensure_ascii=False)


# ---------------------------------------------------------------- 采集点
def _sse(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def _drain(gen):
    for _ in gen:
        pass


@pytest.fixture
def no_side_effects(monkeypatch):
    """_memory_watch 收尾会挂记忆沉淀与技能自进化——测试里一律掐掉，
    不然单测往真实产物库里写东西（这类"测试顺手改了用户数据"必须零容忍）。"""
    import services.memory_ops as mo
    import services.skill_evolve as se
    monkeypatch.setattr(mo, "remember_async", lambda *a, **k: None)
    monkeypatch.setattr(se, "maybe_distill_async", lambda *a, **k: None)


def test_memory_watch_records_the_stream(tmp_ws, no_side_effects):
    from routes.chat import _memory_watch
    cid = conversations.create("采集")
    events = [
        _sse({"type": "meta", "model": "T"}),
        _sse({"type": "reasoning", "text": "先想清楚要读哪张表" * 30}),
        _sse({"type": "tool", "name": "read_wecom_page", "args": {"pick": 1}}),
        _sse({"type": "tool_result", "name": "read_wecom_page",
              "summary": '{"ok":true,"form_progress":{"required":5,"filled":3}}'}),
        _sse({"type": "tool", "name": "save_workspace_file", "args": {"path": "产出/月报.md"}}),
        _sse({"type": "tool_result", "name": "save_workspace_file",
              "summary": '{"ok":true}', "path": "产物库/产出/月报.md"}),
        _sse({"type": "token", "text": "【完成】月报已生成"}),
        # v1.0.650（F2）：done 收据带全量任务统计——此前只有 rounds 一项被前端读过，
        # 且整条统计条从不落库，重开历史任务就凭空消失。
        _sse({"type": "done", "summary": {"rounds": 2, "tool_calls": 2, "tool_errors": 0,
                                          "batch_done": 5, "elapsed_s": 12.34,
                                          "prompt_tokens": 123456, "completion_tokens": 789}}),
    ]
    _drain(_memory_watch(iter(events), "跑月报", {}, conv_id=cid))
    agent = [m for m in conversations.load(cid)["messages"] if m["role"] == "agent"][-1]
    assert agent["content"] == "月报已生成", agent
    kinds = [b["k"] for b in agent["blocks"]]
    assert kinds == ["tool", "tool", "stat", "reason"], kinds    # 两步卡 + 统计条 + 一条推理框
    assert agent["blocks"][0]["step"] == 1 and agent["blocks"][1]["step"] == 2
    assert "form_progress" in agent["blocks"][0]["res"]        # 必填徽章有数据可算
    assert agent["blocks"][1]["path"].endswith("月报.md")      # 产物文件行有路径
    assert agent["blocks"][1]["ok"] is True
    _stat = agent["blocks"][2]
    assert (_stat["rounds"], _stat["tool_calls"], _stat["batch_done"]) == (2, 2, 5)
    assert _stat["elapsed_s"] == 12.3 and _stat["prompt_tokens"] == 123456, _stat
    assert agent["blocks"][-1]["n"] > 0, "推理字数没记下来"


def test_stat_block_ignores_bools_and_junk(tmp_ws):
    """v1.0.650 F2：统计块只收数字。bool 混进来会被前端渲染成「1 次操作」，
    字符串/None 混进来则会在 chip 上原样吐出来——都不许进 blocks。"""
    from routes.chat import _stat_block
    assert _stat_block({"summary": {"rounds": 3, "tool_calls": True, "elapsed_s": "12s",
                                    "prompt_tokens": None}}) == {"k": "stat", "rounds": 3}
    assert _stat_block({"summary": "不是字典"}) is None
    assert _stat_block({}) is None
    assert _stat_block({"summary": {"tool_errors": 0}}) == {"k": "stat", "tool_errors": 0}, \
        "0 是合法值（零失败），不能被当成缺省丢掉"


def test_memory_watch_records_the_dead_ends(tmp_ws, no_side_effects):
    """错误与「已停止」也是版式的一部分——当时气泡下面有一行红字，重开不能什么都没有。"""
    from routes.chat import _memory_watch
    cid = conversations.create("异常")
    _drain(_memory_watch(iter([
        _sse({"type": "tool", "name": "click_wecom_element", "args": {}}),
        _sse({"type": "tool_result", "name": "click_wecom_element", "summary": "失败：元素不可点"}),
        _sse({"type": "error", "text": "模型超时"}),
    ]), "点一下", {}, conv_id=cid))
    agent = [m for m in conversations.load(cid)["messages"] if m["role"] == "agent"][-1]
    assert [b["k"] for b in agent["blocks"]] == ["tool", "err"], agent["blocks"]
    assert agent["blocks"][0]["ok"] is False, "失败态没记下来 → 重开后 ❌ 变 ✅"
    assert agent["blocks"][1]["text"] == "模型超时"

    cid2 = conversations.create("停止")
    _drain(_memory_watch(iter([
        _sse({"type": "token", "text": "已经写了一半"}),
        _sse({"type": "aborted"}),
    ]), "接着跑", {}, conv_id=cid2))
    agent2 = [m for m in conversations.load(cid2)["messages"] if m["role"] == "agent"][-1]
    assert agent2["blocks"][-1]["k"] == "stopped", agent2["blocks"]


def test_capture_ignores_event_shape_but_not_content(tmp_ws, no_side_effects):
    """v1.0.628 的教训在采集层重演一次的代价：真流 yield 的是 SSE **字符串**，
    而历史单测喂的是 dict 假桩——判据只认其中一种，另一种就整轮静默什么都不记。
    `_parse_sse_event` 两种都吃，所以这里两头都钉：字符串要记，dict 也要记，
    而**非事件**（既没 type 又不是 data: 前缀）一律不记。"""
    from routes.chat import _memory_watch
    cid = conversations.create("形态")
    _drain(_memory_watch(iter([{"type": "tool", "name": "x", "args": {}}]), "u", {}, conv_id=cid))
    agent = [m for m in conversations.load(cid)["messages"] if m["role"] == "agent"][-1]
    assert [b["k"] for b in agent["blocks"]] == ["tool"], "dict 假桩形态不再被采——单测会先绿后瞎"

    cid2 = conversations.create("噪声")
    _drain(_memory_watch(iter(["heartbeat\n\n", "data: not-json\n\n",
                                _sse({"type": "meta", "model": "T"})]), "u", {}, conv_id=cid2))
    agent2 = [m for m in conversations.load(cid2)["messages"] if m["role"] == "agent"][-1]
    assert "blocks" not in agent2, "非事件（心跳/坏 JSON/meta）不该产出任何渲染步骤，" \
                                   "更不该在会话里多写一个空键"


# ---------------------------------------------------------------- 预览接口
@pytest.fixture
def client(tmp_ws):
    import backend
    return backend.app.test_client(use_cookies=False)


def _mk(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    io.open(path, "w", encoding="utf-8").write(text)
    return path


def test_preview_reads_text_files_in_and_out_of_the_workspace(client, tmp_ws, monkeypatch):
    from routes import workspace as RW
    home = _desk(tmp_ws)
    monkeypatch.setattr(RW, "_outside_allow_dirs", lambda: [home])
    _mk(os.path.join(tmp_ws, "产出", "月报.md"), "# 一月\n\n- 绿 3 单")
    _mk(os.path.join(home, "付款凭证汇总.md"), "桌面那份")
    for ref in ("产物库/产出/月报.md", "产出/月报.md", os.path.join(home, "付款凭证汇总.md")):
        r = client.get("/api/workspace/file?ref=" + ref)
        d = r.get_json()
        assert r.status_code == 200 and d["ok"], (ref, d)
        assert d["content"].strip(), ref
    # 桌面之外的一律拒绝
    elsewhere = _mk(os.path.join(os.path.dirname(home), "别处", "z.md"), "不该读到")
    assert client.get("/api/workspace/file?ref=" + elsewhere).status_code == 404


def test_preview_refuses_binaries_credentials_and_strays(client, tmp_ws, monkeypatch):
    from routes import workspace as RW
    monkeypatch.setattr(RW, "_outside_allow_dirs", lambda: [_desk(tmp_ws)])
    _mk(os.path.join(tmp_ws, "产出", "x.pdf"), "%PDF-1.7")
    r = client.get("/api/workspace/file?ref=产出/x.pdf")
    assert r.status_code == 415 and r.get_json()["binary"], "PDF 该让位给「📄 打开」，不是给一段乱码"
    # 凭据与"没打算开放"的段：产物库/系统/ 是黑名单挡的，产物库/会话/ 是**预览白名单**挡的
    # （定位只开资源管理器，预览把字节读进界面——会话原文全在 会话/*.json 里）
    for rel in ("系统/api_token.txt", "会话/conv_x.json", "日志/companion.log", "别处/y.md"):
        _mk(os.path.join(tmp_ws, *rel.split("/")), "SECRET-VALUE")
        r = client.get("/api/workspace/file?ref=" + rel)
        assert r.status_code == 404, "%s 不该被预览读到：%s" % (rel, r.get_json())
    r = client.get("/api/workspace/file?ref=产出/不存在.md")
    assert r.status_code == 404


def test_legacy_sub_name_contract_still_works(client, tmp_ws):
    """产物库视图那套调用没改契约——加 ref 分支不能把它挤掉。"""
    _mk(os.path.join(tmp_ws, "产出", "旧调用.md"), "内容")
    r = client.get("/api/workspace/file?sub=产出&name=旧调用.md")
    d = r.get_json()
    assert r.status_code == 200 and d["ok"] and d["content"] == "内容", d
    assert client.get("/api/workspace/file?sub=../../etc&name=passwd").status_code == 400


def test_user_bubble_keeps_what_was_on_screen(tmp_ws):
    """带附件那轮：气泡显示「输入 + 附件引用行」，喂模型的是另一套拼装。
    两个口径都要留——只存喂模型那份，重开就少几行；只存界面那份，上下文里就混进界面文案。"""
    cid = conversations.create("附件轮")
    conversations.append_message(cid, "user", "分析这个",
                                 display="分析这个\n\n📎 附件：产物库/上传/a.pdf")
    m = conversations.load(cid)["messages"][0]
    assert m["display"].startswith("分析这个\n\n📎"), m
    assert m["content"] == "分析这个", m
    h = conversations.history_messages(cid)
    assert h[0]["content"] == "分析这个", "display 漏进了模型上下文"
    conversations.append_message(cid, "user", "无附件的一轮")
    assert "display" not in conversations.load(cid)["messages"][-1], "没差别就别多写一个键"


def test_memory_watch_threads_the_display_text(tmp_ws, no_side_effects):
    from routes.chat import _memory_watch
    cid = conversations.create("透传")
    _drain(_memory_watch(iter([_sse({"type": "token", "text": "【完成】好"})]),
                         "分析这个", {}, conv_id=cid, user_display="分析这个\n\n📎 附件：a.pdf"))
    user = conversations.load(cid)["messages"][0]
    assert user["display"].endswith("📎 附件：a.pdf"), user
    assert user["content"] == "分析这个", user


def test_frontend_sends_and_uses_the_display_text():
    body = _code(_fn(JS10, "_renderStoredMsgs"))
    assert "m.display || m.content" in body, "重开时用户气泡没优先取界面那份文案"
    assert "body.ui_text = uiText" in _code(JS10), "发送时没把界面文案送出去"


# ---------------------------------------------------------------- 前端只有一套渲染器
def _fn(text, name):
    i = text.index("function %s(" % name)
    j = text.find("\nfunction ", i + 10)
    return text[i:j if j > 0 else len(text)]


def test_tool_result_has_a_single_owner():
    """卡片结果怎么画，只许 js/09 一处。js/10 再留一份就是这次 bug 的成因。"""
    js10 = _code(JS10)
    assert "function applyToolResult(" in _code(JS09)
    assert js10.count("applyToolResult(") >= 1, "实时流没走共用函数"
    assert js10.count('querySelector(".tool-st")') == 0, "js/10 还在自己画步骤卡状态图标"
    assert "TOOL_SUMMARY_MAX" not in js10, "摘要上限又出现第二份事实源"


def test_replay_reuses_the_live_builders():
    body = _code(_fn(JS10, "_replayAgentMsg"))
    for helper in ("addToolMsg(", "applyToolResult(", "createReasoningBox(", "addMsg("):
        assert helper in body, "%s 没被重放路径复用——那就是另写了一套渲染器" % helper
    assert "继续" not in body, "重放里不该挂「继续」：断点不随历史会话存档，点了只会报错"


def test_stored_messages_dispatch_on_blocks_and_keep_the_fallback():
    body = _code(_fn(JS10, "_renderStoredMsgs"))
    assert "_replayAgentMsg(" in body
    assert 'addMsg(key, "agent"' in body, "没有 blocks 的老会话必须有兜底渲染，不能变空白"
    assert "linkifyWorkspacePaths(" in body
    assert "m.ts" in body, "恢复历史的时间戳必须取存档值——否则重开一次所有时间都变成" \
                          "「此刻」（v1.0.615 那条口径在这里同样成立）"
    assert "toLocaleTimeString" not in body, "重放里不许现取当前时间"


def test_step_numbers_are_replayed_not_recounted():
    """步骤号是"当时第几步"，重开不能从 1 重新数——用户就是靠它对上当时那条卡。"""
    assert "o.step ||" in _code(_fn(JS09, "addToolMsg")), "opts.step 没被采纳"
    assert "step:b.step" in _code(_fn(JS10, "_replayAgentMsg"))


def test_preview_button_is_offered_only_for_text_files():
    body = _code(_fn(JS09, "_fileRefRow"))
    assert "_PREVIEW_EXT.test(" in body and '"👁 预览"' in body
    assert "data-ref" in body, "预览要拿整句路径回查后端，只留文件名就找不回文件"
    js09 = _code(JS09)
    assert "toggleFilePreview" in js09
    assert "/api/workspace/file?ref=" in js09
    # 内容按不可信处理：md 走 renderRich（内部 escapeHtml），其余走 textContent
    assert "pre.textContent = txt" in js09 or "pre.textContent=txt" in js09


def test_preview_panel_is_scrollable_and_removed_on_collapse():
    """一份几万字的操作手册不能把整条对话顶走：内容区限高内滚；再点一次整块 remove。"""
    css = _code(_src_v645("css", "style.css"), "css")
    blk = css[css.find(".file-preview .fp-body{"):]
    blk = blk[:blk.find("}")]
    assert "max-height" in blk and "overflow:auto" in blk, blk
    body = _code(_fn(JS09, "toggleFilePreview"))
    assert "opened.remove()" in body, "再点一次要整块收起，不能留占位"


# ============ 来自 v1.0.650（用户："全部优化"）——U1-U6 界面债 + 统计条落库 ============

def _v650(*parts):
    return io.open(os.path.join(ROOT, *parts), encoding="utf-8").read()


HTML650 = _v650("index.html")
CSS650 = _v650("css", "style.css")
CORE650 = _v650("js", "01-core.js")
WIN650 = _v650("js", "06-windows.js")
CHAT650 = _v650("js", "10-chat.js")
REND650 = _v650("js", "09-chat-render.js")
WS650 = _v650("js", "11-workspace-kb-study.js")
ASR650 = _v650("js", "15-asr-component.js")
# v1.0.677：聊天输入区（composer）已从 index.html 的两份逐字重复 DOM
# 收敛到 js/17-composer.js 的一份模板——涉及下拉触发钮的断言要跟着换文件。
COMPOSER650 = _v650("js", "17-composer.js")


def test_cardhead_is_one_class_not_inline_flex():
    """U1：卡片头逐字换行是 623 .shothead / 627 .file-ref 同一类病的第三个实例。
    修完必须收进一个类——内联 flex 抄一次漏一次，第三处就是这么冒出来的。"""
    assert ".cardhead { display:flex" in CSS650 and "flex-wrap:wrap" in CSS650
    seg = CSS650[CSS650.index(".cardhead {"):]
    seg = seg[:seg.find("}")]
    assert "flex-wrap:wrap" in seg, seg
    assert "> * { flex:0 0 auto; white-space:nowrap" in CSS650, "子项必须整项不压"
    assert "> .grow" in CSS650, "长说明文字要能显式豁免（benchCard 那句 7 项说明）"
    # 两张卡片头都改走类，不许再留内联 flex 头
    assert 'style="display:flex; align-items:center; gap:10px; margin-bottom:12px"' not in HTML650
    # v1.0.718：benchCard 综合评测面板已改为弹窗（不再占页面卡片位），index.html 的
    # cardhead 减到 1 个（用量卡）；阈值随之从 3 降到 1——只要还有卡片在用该类即可
    assert HTML650.count('<div class="cardhead">') >= 1, HTML650.count('<div class="cardhead">')
    assert 'id="usageRangeLabel">近 14 天' in HTML650   # 被压成 3 行的那颗标签还在原位


def test_window_badge_is_outside_the_ellipsis():
    """U2：徽章以前拼在 .t 里，长标题时整枚「当前/新」被省略号吃掉。"""
    assert '<span class="tt">' in WIN650, "标题段与徽章段没拆开"
    assert '${badge}</div><div class="u">' in WIN650
    seg = CSS650[CSS650.index(".win .t .tt"):]
    seg = seg[:seg.find("}")]
    assert "text-overflow:ellipsis" in seg
    bseg = CSS650[CSS650.index(".win .t .badge"):]
    bseg = bseg[:bseg.find("}")]
    assert "flex:0 0 auto" in bseg, "徽章段必须不参与收缩"
    assert "padding-right:26px" in CSS650[CSS650.index(".win .t"):][:200], "要给右上角 × 让位"


def test_dropdowns_are_keyboard_reachable():
    """U3：三个下拉的选项原来是纯 div（tabIndex=-1/role=null），Tab 进不去。"""
    assert CHAT650.count('role="menuitem" tabindex="0"') >= 3, "三类菜单项都要可聚焦"
    assert CHAT650.count('onkeydown="ddItemKey(event)"') >= 3
    assert 'function ddItemKey(ev)' in CHAT650 and 'ev.currentTarget.click()' in CHAT650
    # v1.0.677：触发钮/菜单本体随 composer 模板挪到 js/17-composer.js（两份面板共用一份模板）
    # —— 模板源码里是**一份**（三处），运行时渲染成两份共六个触发钮/六个菜单。
    assert COMPOSER650.count('aria-haspopup="true"') == 3, "模板里三个下拉触发钮都要有 aria-haspopup"
    assert COMPOSER650.count('role="menu"') == 3, "模板里三个下拉菜单都要有 role=menu"
    assert 'btn.setAttribute("aria-expanded"' in CHAT650, "开合态要同步给读屏"
    assert CHAT650.count('dd.classList.toggle("open", opening);\n  _syncDDAria();') == 3


def test_composer_is_single_source():
    """v1.0.677：工作台与助手对话的输入区曾各写一份逐字重复的 DOM，
    改一处必须同步改两处——现在必须是**一份模板 + 两份配置**。"""
    assert HTML650.count('class="composer"') == 2, "两个面板各一个挂载点"
    assert 'id="composer_op"' in HTML650 and 'id="composer_set"' in HTML650
    # 两份内部 id 不再直接写在 index.html 里
    for _i in ("opInput", "setChatInput", "opModelDD", "setModelDD"):
        assert f'id="{_i}"' not in HTML650, f"{_i} 不该再直接写在 index.html"
    # 模板用 prefix 拼 id——两套前缀都由同一段模板构造
    assert 'prefix:"op"' in COMPOSER650 and 'prefix:"set"' in COMPOSER650
    for _sfx in ("ModelDD", "ModelName", "ModelMenu", "PermDD", "PermName",
                 "PermMenu", "ThinkDD", "ThinkName", "ThinkMenu"):
        assert f"'+p+'{_sfx}" in COMPOSER650, f"模板缺 {sfx} 的 id 构造"
    # 两份配置各自的差异化 id / 回调
    for _i in ("opInput", "setChatInput", "attachStrip_op", "attachStrip_set",
               "micOpBtn", "micSetBtn", "opSendBtn", "setSendBtn"):
        assert _i in COMPOSER650, f"配置缺 {_i}"
    for _fn in ("sendOperate", "sendSetChat"):
        assert _fn in COMPOSER650, f"配置缺发送回调 {_fn}"
    # v1.0.756（P0-3）：加载顺序契约已从 index.html 的 18 个 <script src> 迁到
    # js/_entry.js 的静态 import 表（ESM 规范保证求值顺序 == import 声明顺序）。
    # composer 仍须排在 01-core 之前——输入区 DOM 要先于其余模块加载就位。
    ENTRY650 = _v650("js", "_entry.js")
    assert ENTRY650.index('import "./17-composer.js"') < ENTRY650.index('import "./01-core.js"')


def test_dropdown_close_is_one_function():
    """关菜单原来手抄 7 处；aria-expanded 同步要跟着一起改——收敛成 closeDDs()。"""
    assert CHAT650.count("closeDDs();") >= 7, "调用点没接上单点"
    assert CHAT650.count('querySelectorAll(".model-dd.open")') == 1, "又出现第二处各写各的关闭逻辑"


def test_row_actions_are_not_hover_only():
    """U4：任务行「⋯」与气泡复制钮原来 opacity:0——键盘焦点落在隐形按钮上。"""
    seg = CSS650[CSS650.index(".tr-more {"):]
    seg = seg[:seg.find("}")]
    assert "opacity:0" not in seg, "又改回只在 hover 显形"
    assert ".tr-more:focus-visible" in CSS650 and ".tr-item:focus-within .tr-more" in CSS650
    assert 'document.createElement("button"); cp.type="button"' in REND650, "复制钮还是 span？"
    assert 'aria-label","复制本步骤卡片文本"' in REND650
    cseg = CSS650[CSS650.index(".msg .copy {"):]
    cseg = cseg[:cseg.find("}")]
    assert "min-width:26px" in cseg and "opacity:.45" in cseg


def test_small_targets_and_focus_rings():
    """U5：实测小目标——窗口 × 20px、🌙 只有 title 没有 aria-label、搜索框 focus 只改边框。"""
    seg = CSS650[CSS650.index(".win .winx {"):]
    seg = seg[:seg.find("}")]
    assert "width:26px" in seg and "height:26px" in seg, seg
    seg = CSS650[CSS650.index(".msg-ops button {"):]
    seg = seg[:seg.find("}")]
    assert "min-height:26px" in seg, seg
    assert 'aria-label="切换深色或浅色模式"' in HTML650
    assert ".tr-search input:focus-visible" in CSS650
    assert CSS650.index(".tr-search input:focus-visible") > CSS650.index(".tr-search input:focus {")


def test_status_vocabulary_has_one_source():
    """U6：同一件"装好了"三处三种叫法两种图标——规范写在 css 注释里没法被 JS 引用。"""
    assert "const STATUS_ICON =" in CORE650 and "const STATUS_WORD =" in CORE650
    for k in ("ok", "err", "degraded", "missing", "installing", "unknown", "outdated", "na", "off"):
        assert k + ":" in CORE650[CORE650.index("const STATUS_ICON ="):CORE650.index("const STATUS_WORD =")]
    assert "STATUS_ICON.err + \" \"" in CORE650, "toast 的 err 又回到 ⚠️（规范：错误=❌、⚠️=警告）"
    assert "🟢" not in CHAT650, "跟随中又用回了不在集内的 🟢"
    # 「全部就绪」只许出现在解释性注释里，不许出现在实际拼串的代码行上
    # （按整行 grep 判会把注释自己判红——本仓已踩过两次，这次直接把口径写进锁）。
    _code_lines = [l for l in WS650.splitlines() if not l.strip().startswith(("//", "*", "/*"))]
    assert not [l for l in _code_lines if "全部就绪" in l], "同页汇总行又叫回「全部就绪」"
    assert "STATUS_WORD.ok" in WS650 and "STATUS_ICON.installing" in WS650
    assert "已安装——" not in ASR650 and "STATUS_WORD.ok" in ASR650


def test_run_stat_chip_single_builder():
    """F2 + v645 遗留：统计条以前只活在流式那一刻（前端自己累加 token），
    现在整条由 done 收据生成，且实时与重放共用同一个函数。"""
    assert "function runStatHTML(s, textLen)" in REND650
    assert "function applyRunStat(bubble, s, textLen)" in REND650
    assert "csS.summary" in CHAT650 and "applyRunStat(lastAgentS" in CHAT650
    assert 'else if(b.k==="stat") stat=b;' in CHAT650, "重放没接统计块"
    assert "applyRunStat(el, stat," in CHAT650
    # 前端自计的那份已经删干净（只剩注释里提到过）
    code_lines = [l for l in CHAT650.splitlines()
                  if "__msgStats" in l and not l.strip().startswith("//")]
    assert not code_lines, code_lines
    for f in ("elapsed_s", "tool_calls", "rounds", "prompt_tokens", "completion_tokens",
              "tool_errors", "batch_done"):
        assert f in REND650[REND650.index("function runStatHTML"):], f


def test_run_stat_shows_nothing_it_cannot_replay():
    """服务端没回 usage 时不假装有 token——改显示答案字数（两边都能从同一文本算出来）。"""
    body = REND650[REND650.index("function runStatHTML"):]
    body = body[:body.find("\nfunction applyRunStat")]
    assert "!out && textLen" in body, "没有 usage 时的字数退路被删了"
    assert "__msgStats" not in body and "Date.now()" not in body, "chip 不许再依赖墙上时间"


def test_folded_space_goes_to_the_task_list_not_into_a_dead_band():
    """v1.0.644 遗留的 206px 空白：按用户真实数据规模复测后**不是缺陷**。

    当初那 206px 是在只有几条会话的种子里量出来的。本机 dist 实测 99 个会话文件，
    任务列表本来就超出可视高度在滚——快捷入口折叠让出来的高度会被 .tasksec 整块吃掉
    （多显示几行任务），不会出现空白带。所以这一版不改布局，只把"空间必须归任务列表"
    这条判据钉住：.nav 不许 grow（它自己会滚），.tasksec 必须 grow 且没有高度上限。
    """
    seg = CSS650[CSS650.index(".nav {"):]
    seg = seg[:seg.find("}")]
    assert "flex:0 1 auto" in seg, "导航一 grow 就会把任务列表挤扁"
    t = CSS650[CSS650.index(".tasksec {"):]
    t = t[:t.find("}")]
    assert "flex:1 1 auto" in t, "任务区不 grow = 折叠让出来的空间变成空白带"
    assert "max-height:none" in t, "又给任务区加高度上限 = 空间挪进滚动条而不是列表"
    assert "min-height:140px" in t


# ============================================================ v1.0.692：/assets/ 静态路由（T2 logo 404 事故）
def test_assets_route_serves_logo_svg(app_client):
    """T2 logo 用 CSS mask 引 /assets/logo_fisheep.svg。
    691 实跑发现该路由根本不存在（源码态/冻结态都 404）→ mask 全透明 →
    logo 深浅两态都隐形，而计算样式里 mask 的 url 显示正常，极具迷惑性。
    这条锁住「路由存在 + 能取到文件 + 正确 MIME」。"""
    r = app_client.get("/assets/logo_fisheep.svg")
    assert r.status_code == 200, "logo svg 取不到 = mask 全透明 = logo 隐形"
    assert "svg" in (r.content_type or "").lower()
    assert b"<svg" in r.data


def test_assets_route_blocks_path_traversal(app_client):
    """/assets/ 与 /css /js 同口径：单段文件名，路径穿越一律 404。"""
    for bad in ("/assets/../css/style.css", "/assets/..%2f..%2fconfig.json"):
        assert app_client.get(bad).status_code in (404, 308, 400), bad


def test_spec_datas_includes_assets_dir():
    """冻结态资源靠 spec datas。assets/ 必须进包，否则 _MEIPASS/assets/ 不存在、
    实跑 404（691 的根因之一）。"""
    from core.branding import SPEC_NAME
    spec = os.path.join(ROOT, SPEC_NAME)
    assert os.path.isfile(spec), "spec 文件不存在：" + SPEC_NAME
    txt = io.open(spec, encoding="utf-8").read()
    assert ("'assets', 'assets'" in txt) or ('("assets", "assets")' in txt), \
        "spec datas 未包含 assets 目录 —— 冻结态 logo 会 404"


def test_asset_svgs_are_wellformed_xml():
    """v1.0.694（logo 三轮返工的最后一棒）：assets/ 下的 SVG 是**独立 XML 文档**——
    CSS mask/url() 引用时按 XML 严格解析，任何 invalid token（logo_fisheep.svg 里
    `Fish & Ram` 的裸 `&`）都让整个文档解析失败 → mask 全透明 → 元素隐形，
    而 url 200、计算样式一切正常，肉眼排查极难。
    （内联 HTML 里的 SVG 走 HTML 解析器更宽容，裸 & 不炸——所以本地预览可能骗过你。）"""
    import glob
    import xml.etree.ElementTree as ET
    svg_files = glob.glob(os.path.join(ROOT, "assets", "*.svg"))
    assert svg_files, "assets/*.svg 一个都没有？logo mask 的图源丢了"
    for fp in svg_files:
        try:
            ET.parse(fp)
        except ET.ParseError as e:
            raise AssertionError("SVG 不是良构 XML（进 mask 就是全透明）：%s: %s" % (fp, e))


# ============================================================ v1.0.696：状态点「标签折行 / 点发方」目检打回
def test_sb_status_row_fits_min_sidebar():
    """v1.0.696（695 实跑截图目检打回）：
    ① .sb-dot-item 是 flex item，默认 flex-shrink:1：侧栏可被用户拖到 150px，
       总宽超可用宽时三个 item 被压扁、2 字标签折行成竖排（截图实锤）。
    ② 11px 点 = 5.5px 半径落半像素，角上发方；10px 整数半径才是像素级正圆。
    宽度预算（150px 侧栏）：8×2 页边 + 3×(3+10+3+20+3) item + 5×2 缝 = 143 ≤ 150。"""
    css = io.open(CSS, encoding="utf-8").read()
    seg = css[css.index(".side-foot.sb-status {"):]
    seg = seg[:seg.find("}")]
    assert "gap:5px" in seg and "padding:8px" in seg, "状态行间距漂移，150px 宽度预算不再成立"
    item = css[css.index(".sb-dot-item {"):]
    item = item[:item.find("}")]
    assert "flex:0 0 auto" in item, "flex item 禁止压缩——否则窄侧栏里标签折行"
    lab = css[css.index(".sb-dot-label {"):]
    lab = lab[:lab.find("}")]
    assert "white-space:nowrap" in lab, "2 字标签不许折行"
    dot = css[css.index(".sb-dot-item .dot {"):]
    dot = dot[:dot.find("}")]
    assert "width:10px" in dot and "height:10px" in dot, "10px 整数半径 = 像素级正圆"


# ============================================================ v1.0.697：CSS 顶层游离声明吞规则（点发方真凶）
def test_style_css_has_no_top_level_declarations():
    """v1.0.697：`--dot-off:#c0c4cc;` 曾是顶层游离声明（没包在任何规则里）——
    顶层语句非法，CSS 解析器 resync 跳到下一个 }，恰好吞掉紧随其后的整条
    .dot { width:8px; height:8px; border-radius:50%; ... } 规则：侧栏三点丢圆角
    （尺寸另有规则给 10px，所以看得见但是方的）、主视图行内点连尺寸都没了直接
    隐形、浅色 off 环因 var 未定义而不可见。v1.0.665 起潜伏四轮实跑都没发现——
    解析错误不报警、curl 取文件看着全对，只有 computed 样式露馅（0px）。
    通用锁：顶层（花括号深度 0）禁止出现 `--x:...;` 声明行。"""
    import re
    txt = io.open(CSS, encoding="utf-8").read()
    txt = re.sub(r"/\*.*?\*/", "", txt, flags=re.S)
    depth = 0
    for ln, seg in enumerate(txt.splitlines(), 1):
        if depth == 0 and re.match(r"^\s*--[A-Za-z0-9_-]+\s*:", seg):
            raise AssertionError(
                "顶层游离声明（resync 会吞掉后续规则）第 %d 行: %s" % (ln, seg.strip()))
        depth += seg.count("{") - seg.count("}")
        if depth < 0:
            depth = 0
    # 顺手锁 .dot 基线规则：正圆不许退化（行内点全靠它活）
    m = re.search(r"\.dot\s*\{([^}]*)\}", txt)
    assert m and "border-radius:50%" in m.group(1), \
        ".dot 基线规则丢了 / 圆角丢了——行内点会全部发方或隐形"


# ============================================================ v1.0.698：用户四项反馈（托盘菜单/关闭询问/思考六档/状态点五色）
import ctypes

_WIN = sys.platform.startswith("win")


@pytest.mark.skipif(not _WIN, reason="ctypes.windll 仅 Windows")
def test_setup_prototypes_no_missing_symbols():
    """#8 最深根因（v1.0.682→697 潜伏）：user32 误挂三个 gdi32 函数
    （SetBkMode/SetTextColor/SetBkColor）——user32 不导出它们，_setup_prototypes
    抛 AttributeError → install() 恒返回 None → 关闭拦截从未装上（点 X 直接退出、
    托盘开网页版、08:30 灰色兜底框全是这一个坑），而日志只记「未找到主窗口句柄」
    把排查带偏。直接真跑锁死：错挂任何一个 DLL 符号这行都会 AttributeError。"""
    from desktop import close_guard

    close_guard._setup_prototypes()


def test_install_pid_lookup_before_title():
    """#8 关闭询问失效的根因（11-16 起日志每次「未找到主窗口句柄」）：本机安全软件
    拦 GetWindowTextW → FindWindowW(None, title) 必败。install 必须先走 PID 寻窗
    （EnumWindows + GetWindowThreadProcessId，不碰标题 API），标题法只留兜底。
    源码锁：PID 调用点必须在标题调用点之前。"""
    import inspect
    from desktop import close_guard

    src = inspect.getsource(close_guard.install)
    i_pid = src.find("find_main_hwnd_by_pid()")
    i_title = src.find("find_main_hwnd(title)")
    assert i_pid != -1 and i_title != -1, "PID 寻窗 / 标题兜底 两条路都要在"
    assert i_pid < i_title, "PID 寻窗必须优先（标题法在拦 GetWindowTextW 的机器上恒败）"


@pytest.mark.skipif(not _WIN, reason="Windows-only window API")
def test_find_main_hwnd_by_pid_real_windows():
    """#8 功能测试：在本进程真建两个窗口（一隐藏 + 一可见但屏幕外），
    find_main_hwnd_by_pid 必须找到且多命中时优先 WS_VISIBLE 的那个。
    走真 Win32 路径（RegisterClassExW/CreateWindowExW/EnumWindows），
    不是 mock——标题法在这台机器上被安全软件拦死，这条锁验的就是替代路径本身。
    测试窗口用独立窗口类（DefWindowProcW 原样转发），测完 DestroyWindow 清场。"""
    from desktop import close_guard as cg

    cg._setup_prototypes()
    u32 = cg.user32

    @ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                        ctypes.c_size_t, ctypes.c_ssize_t)
    def _def_proc(hwnd, msg, wp, lp):
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    WC = cg.WNDCLASSEX()
    WC.cbSize = ctypes.sizeof(WC)
    WC.lpfnWndProc = ctypes.cast(_def_proc, ctypes.c_void_p)
    WC.hInstance = 0
    WC.hbrBackground = 0
    WC.lpszClassName = "LingbanPidFindTest"
    u32.RegisterClassExW(ctypes.byref(WC))
    hidden = u32.CreateWindowExW(0, "LingbanPidFindTest", "pid-test-hidden",
                                 0x00C00000 | 0x00080000, -4000, -4000, 200, 120,
                                 None, None, 0, None)
    visible = u32.CreateWindowExW(0, "LingbanPidFindTest", "pid-test-visible",
                                 0x00C00000 | 0x00080000 | 0x10000000,
                                 -4000, -3800, 200, 120, None, None, 0, None)
    try:
        assert hidden and visible, "测试窗口创建失败（Win32 CreateWindowExW 返回空）"
        found = cg.find_main_hwnd_by_pid(retries=2, delay=0.01)
        assert found == visible, \
            "PID 寻窗应命中本进程 WS_VISIBLE 窗口（got %r want %r）" % (found, visible)
    finally:
        for h in (visible, hidden):
            try:
                u32.DestroyWindow(h)
            except Exception:  # noqa: BLE001
                pass  # silent-ok: 测试清场失败不改变断言结果（进程退出时系统自动回收）


def test_activate_existing_has_http_fallback():
    """#8/#7 配套：单实例二次启动时第二实例找第一实例的窗口，标题法同样被安全
    软件拦死且第二实例不知道对方 PID → 改 POST /api/show_window 让第一实例
    用自己的 hwnd 弹窗（绕开一切窗口枚举）。"""
    import inspect
    from desktop import close_guard

    src = inspect.getsource(close_guard.activate_existing)
    assert "/api/show_window" in src and "urllib" in src, \
        "activate_existing 必须保留 HTTP 兜底路径（标题法在拦 GetWindowTextW 的机器上恒败）"


def test_show_window_route_alive(app_client):
    """#8/#7 配套：/api/show_window 路由必须存在（第二实例靠它让运行中实例弹窗）。
    测试进程里没有主窗口句柄 → 409；有句柄 → 200。404 就是回归。
    注意：本文件的 app_client 局部 fixture 直接 yield client（非 (client, cfg) 元组）。"""
    client = app_client
    r = client.post("/api/show_window", json={})
    assert r.status_code != 404, "/api/show_window 路由丢了"
    assert r.status_code in (200, 409), r.status_code
    assert isinstance(r.get_json(), dict) and "ok" in r.get_json()


def test_tray_menu_three_items_default_open_app():
    """#7 用户需求：「默认双击任务栏图标是打开软件，右键可选网页打开还是打开程序」。
    pystray 双击绑定 default=True 菜单项 → 「打开程序」必须 default=True，
    且菜单三件套齐全（顺序：打开程序/网页打开/退出）。"""
    src = io.open(os.path.join(ROOT, "desktop", "tray.py"), encoding="utf-8").read()
    i_open = src.index('MenuItem("打开程序"')
    i_web = src.index('MenuItem("网页打开"')
    i_quit = src.index('MenuItem("退出"')
    assert i_open < i_web < i_quit, "菜单顺序应为 打开程序 → 网页打开 → 退出"
    assert "default=True" in src[i_open:i_web], "双击必须绑定「打开程序」（default=True）"
    assert "on_web" in src[i_web:i_quit] and "on_open" in src[i_open:i_web]


def test_effort_six_levels_whitelist():
    """#9 用户需求：思考挡位 = 自动/低/中/高/超高/极致（自动=空值不落档）。
    锁四层：b_models 白名单元组、llm_client 两个启发式元组、index.html 下拉与
    复选框、js/07 probe 展示映射——任何一层漏了 xhigh/max 都会在某处被静默丢档。"""
    from routes import b_models as bm
    from llm_client import _THINKING_LEVELS, _REASONING_EFFORT_LEVELS

    five = ("low", "medium", "high", "xhigh", "max")
    assert bm._EFFORT_LEVELS == five
    assert bm._VALID_LEVELS == bm._EFFORT_LEVELS, "档位白名单必须同源"
    for lv in five:
        assert lv in _THINKING_LEVELS and lv in _REASONING_EFFORT_LEVELS, \
            "llm_client 启发式档位缺 %s（probe/回填会丢档）" % lv

    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    _i0 = html.index('<select id="m_effort">')
    sel = html[_i0:html.index("</select>", _i0)]
    assert 'value=""' in sel, "「自动（使用请求层默认值）」=空值，不许丢"
    for lv, lbl in (("low", "低"), ("medium", "中"), ("high", "高"),
                    ("xhigh", "超高"), ("max", "极致")):
        assert 'value="%s"' % lv in sel and lbl in sel, "下拉缺 %s" % lbl
    cbs = re.findall(r'class="m_lv" value="(\w+)"', html)
    assert cbs == list(five), "支持档位复选框必须是五档且同序，实际 %s" % cbs

    js = io.open(os.path.join(ROOT, "js", "07-usage-models.js"), encoding="utf-8").read()
    for lv, lbl in (("xhigh", "超高"), ("max", "极致")):
        assert '%s:"%s"' % (lv, lbl) in js, "probe 展示标签映射缺 %s" % lbl


def test_effort_xhigh_max_persist_via_api(app_client):
    """#9 功能测试（比源锁更硬）：POST /api/models 带 xhigh/max 必须原样落盘，
    非法值仍被丢弃成 None——白名单扩了档、校验逻辑没变。"""
    client = app_client
    body = [{
        "id": "m698", "name": "六档锁", "base_url": "http://127.0.0.1:59998/v1",
        "api_key": "", "model": "t", "enabled": True, "is_default": True,
        "reasoning_effort": "xhigh",
        "default_thinking_effort": "max",
        "thinking_supported_levels": ["low", "high", "xhigh", "max"],
    }]
    r = client.post("/api/models", json=body)
    assert r.status_code == 200, r.get_data(as_text=True)[:200]
    out = r.get_json()[0]
    assert out["reasoning_effort"] == "xhigh", "xhigh 被白名单丢了（回归三档时代）"
    assert out["default_thinking_effort"] == "max", "max 被白名单丢了"
    assert out["thinking_supported_levels"] == ["low", "high", "xhigh", "max"]
    body[0]["reasoning_effort"] = "bogus"
    r2 = client.post("/api/models", json=body)
    assert r2.status_code == 200
    assert r2.get_json()[0]["reasoning_effort"] is None, "非法值必须丢弃成 None"


def test_status_dot_five_states():
    """#10 用户需求：左下角状态点 = 已连接白 / 未连接灰 / 模型可达绿 /
    模型不可达红 / 未配置黑。锁 CSS 五态 + js 状态机映射（侧栏与主视图行内点同语义）。"""
    css = io.open(CSS, encoding="utf-8").read()
    on = css[css.index(".sb-dot-item.on .dot {"):css.index(".sb-dot-item.on .dot {") + 200]
    assert "background:#fff" in on, "已连接必须白芯（浅侧栏下靠 border-strong 细环保底）"
    ok_seg = css[css.index(".sb-dot-item.ok .dot {"):css.index(".sb-dot-item.ok .dot {") + 220]
    assert "background:var(--ok)" in ok_seg, "模型可达必须绿芯"
    none_seg = css[css.index(".sb-dot-item.none .dot {"):css.index(".sb-dot-item.none .dot {") + 160]
    assert "background:#000" in none_seg, "未配置模型必须黑芯"
    assert ".dot.ok {" in css and ".dot.none {" in css, \
        "主视图行内点也要有 ok/none 态（与侧栏同语义）"

    js = io.open(os.path.join(ROOT, "js", "05-connectors-status.js"), encoding="utf-8").read()
    sb = js[js.index("function sbDot"):js.index("// v1.0.660")]
    assert '"ok") ? "ok"' in sb and '"none") ? "none"' in sb, "sbDot 缺 ok/none 态"
    assert 'modelOn = "none"' in js and 'modelOn = "ok"' in js, \
        "侧栏模型点映射：未配置=none / 可达=ok"
    assert 'mdDot = "none"' in js and 'mdDot = "ok"' in js, \
        "主视图模型点映射：未配置=none / 可达=ok"


# ============================================================ v1.0.699（设置导航细分组 + 帮助图标线稿化）

def _read_699(rel):
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


def test_settings_nav_fine_groups():
    """用户需求：「设置右侧导航栏类别做的稍微再细一些」。
    5 个粗组拆成 12 个细组——右侧导航由 .set-group 自动生成
    （js/11 initSettingsSideNav，分组即导航项），组名变=导航变。
    顺序断言：拆组若漏一个/乱序，滚动高亮（IO 按 DOM 序）就错位。
    v1.0.797（用户："版本管理放进系统栏 + 设置排序理一理"）：12 → 11 组，
    版本管理卡并入「系统」组（不再单独成组）；按 功能→安全→界面→连接→维护
    重排（自我修复/数据归档与系统同处尾部维护区）。"""
    html = _read_699("index.html")
    i = html.index('id="view-settings"')
    j = html.index('<section class="view" id="view-workspace"', i)
    body = html[i:j]
    groups = re.findall(r'<div class="set-group">([^<]+)</div>', body)
    # v1.0.723：「企微绑定」组更名为「CDP 绑定」（多目标：企微/Edge/Chrome/自定义）
    # v1.0.797：「版本管理」并入「系统」；重排为 功能(1-3) 安全(4-5) 界面(6-7)
    # 连接(8) 维护(9-11)，尾部维护区＝自我修复/数据归档/系统
    want = ["能力开关", "个人信息", "后台任务", "安全中心", "审批自动化",
            "界面偏好", "语音组件", "CDP 绑定", "自我修复", "数据归档", "系统"]
    assert groups == want, "设置分组清单/顺序回归：%s" % groups
    for coarse in ("个人信息 · 后台任务", "维护 · 数据 · 版本 · 安全", "安全与自动化", "偏好与系统"):
        assert coarse not in groups, "粗组名残留（拆组不完整）：%s" % coarse


def test_help_summaries_use_nav_line_icons():
    """用户需求：「帮助里的所有图标保持和左侧导航的风格一致」。
    帮助每个条目的首位图标必须是 <span data-ic="…"> 占位（与导航同一图标库
    IC_PATHS，icHydrate 统一换成 24 网格/1.6 描边线稿 SVG），不再留 emoji 首字；
    名字拼写错时 icon() 返回空串 → 条目头无图标，所以逐一对账 IC_PATHS 键。"""
    html = _read_699("index.html")
    icons_js = _read_699("js/16-icons.js")
    # IC_PATHS 键：每行 `  name: '<svg...'`（EMOJI_IC_MAP 的键带引号，不会误中）
    keys = set(re.findall(r"^\s{2}(\w+):\s*'", icons_js, flags=re.M))
    assert len(keys) >= 60, "IC_PATHS 解析过少，对账无意义：%d" % len(keys)
    i = html.index('id="view-help"')
    j = html.index("</section>", i)
    body = html[i:j]
    summaries = re.findall(r"<summary>(.*?)</summary>", body, flags=re.S)
    assert len(summaries) >= 20, "帮助视图 summary 过少（视图结构回归？）：%d" % len(summaries)
    for s in summaries:
        assert s.startswith('<span data-ic="'), \
            "帮助条目首位图标不是线稿占位（emoji 残留？）：%s" % s[:40]
        m = re.match(r'<span data-ic="(\w+)"', s)
        assert m and m.group(1) in keys, "图标名不在 IC_PATHS（渲染成空白）：%s" % s[:40]


# ============================================================ v1.0.700（关闭询问根治：.NET 句柄重建后自动重挂钩子）
# 用户报「设置里关闭选项选了每次询问，点击关闭还是直接关了」：
# install 挂钩的 WNDPROC 绑在当时的句柄上，.NET WinForms 在 DPI/首显阶段重建表单
# 句柄 → 旧 WNDPROC 随旧句柄死掉 → 点 X 直达 .NET 处理器退出（无 pending、无降级
# 日志，11-17 13:12/13:15 两次实跑 + PostMessage 探针实锤）。v1.0.700 加句柄重建
# 守护：探测被挂钩窗口死亡 → 对新主窗重跑 attach 并留痕。


def test_rehook_watchdog_architecture():
    """源码锁：守护必须真正装进 install（重挂闭包 + 死窗探测 + 托盘句柄同步）。
    少任何一环都会回到「第一次句柄重建即静默失守」的老病。"""
    import inspect
    from desktop import close_guard as cg

    src_install = inspect.getsource(cg.install)
    assert "def attach(hwnd)" in src_install, "install 必须有可重挂的 attach 闭包"
    i_attach = src_install.find("def attach(hwnd)")
    i_setproc = src_install.find("SetWindowLongPtrW", i_attach)
    assert i_attach < i_setproc, "attach 闭包内必须 SetWindowLongPtrW 挂钩"
    assert "_rehook_watchdog(state, attach)" in src_install, "install 必须启动句柄重建守护"

    src_watch = inspect.getsource(cg._rehook_watchdog)
    i_alive = src_watch.find("user32.IsWindow")
    i_rehook = src_watch.find("attach(cur)")
    assert i_alive != -1 and i_alive < i_rehook, \
        "守护必须先确认被挂钩窗已死（IsWindow）才重挂——否则托盘隐藏态会被误重挂"
    assert "_sync_tray_hwnd(cur)" in src_watch, \
        "重挂后必须同步 shell._TRAY_SHOW（托盘打开程序/单实例弹窗都走这个句柄）"

    mod_src = io.open(os.path.join(ROOT, "desktop", "close_guard.py"),
                      encoding="utf-8").read()
    assert "user32.IsWindow.argtypes" in mod_src and \
        "user32.GetWindowRect.argtypes" in mod_src, "守护所需原型必须在 _setup_prototypes 里配好"


def _pump_until(cg, cond, timeout=8.0):
    """非阻塞泵消息队列直到 cond() 为真或超时（返回 cond 结果）。
    测试窗口没有自己的消息循环，PostMessage 的消息必须靠这里手动 Dispatch。
    用 PeekMessageW（非阻塞）而非 GetMessageW——cond 永不为真时绝不得卡死 pytest。"""
    import time as _t
    deadline = _t.time() + timeout
    while _t.time() < deadline:
        if cond():
            return True
        m = cg.MSG()
        while cg.user32.PeekMessageW(ctypes.byref(m), 0, 0, 0, 0x00000001):  # PM_REMOVE
            cg.user32.TranslateMessage(ctypes.byref(m))
            cg.user32.DispatchMessageW(ctypes.byref(m))
        _t.sleep(0.02)
    return cond()


@pytest.mark.skipif(not _WIN, reason="Windows-only window API")
def test_rehook_watchdog_real_handle_recreation():
    """功能锁（真 Win32，非 mock）：模拟 .NET 句柄重建全链路——
    建可见窗 W1 → install 挂钩 → 毁 W1 建 W2（= 旧句柄死、新句柄生）→
    守护必须把钩子搬到 W2 → 对 W2 PostMessage WM_CLOSE 必须被吞（pending 出现，
    进程不退）→ apply_web_choice 选最小化，钩子回放必须把 W2 藏掉。
    任何一环断掉，用户侧就是「点 X 直接退」。测完 stop 守护 + 清场，
    防止守护线程挂钩到同一 pytest 会话里的其它测试窗口。"""
    from desktop import close_guard as cg

    cg._setup_prototypes()
    u32 = cg.user32
    cg.stop_rehook_watchdog()   # 先停任何残留守护（前序用例的 install 遗留）

    @ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                        ctypes.c_size_t, ctypes.c_ssize_t)
    def _def_proc(hwnd, msg, wp, lp):
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    WC = cg.WNDCLASSEX()
    WC.cbSize = ctypes.sizeof(WC)
    WC.lpfnWndProc = ctypes.cast(_def_proc, ctypes.c_void_p)
    WC.hInstance = 0
    WC.hbrBackground = 0
    WC.lpszClassName = "LingbanRehookTest"
    u32.RegisterClassExW(ctypes.byref(WC))
    w1 = u32.CreateWindowExW(0, "LingbanRehookTest", "rehook-w1",
                             0x00C00000 | 0x00080000 | 0x10000000,
                             -4000, -3900, 300, 200, None, None, 0, None)
    try:
        assert w1, "测试窗口 W1 创建失败"
        h = cg.install("rehook-test", on_minimize=lambda: None)
        assert h == w1, "install 必须挂到本进程可见主窗（got %r want %r）" % (h, w1)

        # —— 模拟 .NET 句柄重建：旧窗 Destroy、新窗 Create ——
        u32.DestroyWindow(w1)
        w2 = u32.CreateWindowExW(0, "LingbanRehookTest", "rehook-w2",
                                 0x00C00000 | 0x00080000 | 0x10000000,
                                 -4000, -3700, 300, 200, None, None, 0, None)
        assert w2, "测试窗口 W2 创建失败"
        try:
            proc0 = u32.GetWindowLongPtrW(w2, cg.GWLP_WNDPROC)
            ok = _pump_until(
                cg, lambda: u32.GetWindowLongPtrW(w2, cg.GWLP_WNDPROC) != proc0,
                timeout=8.0)
            assert ok, "8s 内守护未把钩子重挂到新句柄 W2（.NET 重建句柄场景失守）"

            # —— 钩子必须在 W2 上活着：PostMessage WM_CLOSE 必须被吞 ——
            u32.PostMessageW(ctypes.c_void_p(w2), 0x0010, 0, 0)   # WM_CLOSE
            ok = _pump_until(cg, cg.close_ask_pending, timeout=4.0)
            assert ok, "WM_CLOSE 未被吞（pending 未出现）——钩子不在 W2 上"
            # —— 前端选择「最小化到托盘」：钩子回放必须把 W2 藏掉 ——
            cg.apply_web_choice(True, False)
            ok = _pump_until(
                cg, lambda: not u32.IsWindowVisible(w2), timeout=4.0)
            assert ok, "once 回放未执行最小化（W2 仍可见）"
            assert cg.close_ask_pending() is False, "回放后 pending 必须清空"
        finally:
            try:
                u32.DestroyWindow(w2)
            except Exception:  # noqa: BLE001
                pass  # silent-ok: 测试清场失败不改变断言结果（进程退出时系统自动回收）
    finally:
        cg.stop_rehook_watchdog()


# ============================================================ v1.0.701（隐藏挂点重挂：install 挂到 .NET 辅助窗、可见主窗晚到）
# 700 打包后探针 11-17 14:23 实锤第二层根因：install 跑得太早，PID 寻窗命中的是
# **隐藏**辅助窗 0x6b0e50，可见主窗 0x800968 随后才以另一句柄创建。辅助窗一直活着
# → 700 守护只探「句柄死亡」恒不触发 → 点 X 秒退（探针 RESULT B）。701 两层修：
# ① find_main_hwnd_by_pid 命中全隐藏时继续等约 10s 让可见主窗出现，始终没出现
#    （托盘启动态）才挂第一个命中窗；② 守护新增触发器：被挂钩窗不可见且本进程
#    另有可见窗 → 重挂到可见窗。托盘隐藏态主窗不可见但无其它可见窗 → 不误触。


def test_701_hidden_hangpoint_architecture():
    """源码锁：守护必须有「隐藏挂点」触发器（读可见性 + 独立留痕），
    寻窗法必须对「全隐藏命中」等待可见窗而不是立即返回。"""
    import inspect
    from desktop import close_guard as cg

    src_watch = inspect.getsource(cg._rehook_watchdog)
    assert "GetWindowLongPtrW" in src_watch and "_WS_VISIBLE" in src_watch, \
        "v1.0.701：守护必须读被挂钩窗可见性风格（隐藏挂点触发器）"
    assert "挂钩点为隐藏窗" in src_watch, \
        "v1.0.701：隐藏挂点重挂必须留独立痕迹日志（与句柄死亡重挂区分）"
    src_find = inspect.getsource(cg.find_main_hwnd_by_pid)
    assert "hidden_streak" in src_find, \
        "v1.0.701：寻窗命中全隐藏窗时必须等可见主窗（不能立即返回隐藏窗）"


@pytest.mark.skipif(not _WIN, reason="Windows-only window API")
def test_701_watchdog_rehooks_when_visible_window_appears():
    """功能锁（真 Win32，非 mock）：挂点=隐藏窗 W_h，可见窗 W_v 约 2.5s 后才出现
    （install 挂 .NET 辅助窗、真主窗晚到的探针实锤场景）→ 守护必须在 W_v 出现后
    约 3s 内把钩子重挂到 W_v（attach 收到 W_v 句柄）。前置负例：W_v 未出现前
    2.5s（=托盘隐藏态，无其它可见窗）绝不得触发重挂。
    重挂后 WNDPROC 实际拦截能力由 700 的 real_handle_recreation 锁覆盖。"""
    import time as _t
    from desktop import close_guard as cg

    cg._setup_prototypes()
    u32 = cg.user32
    cg.stop_rehook_watchdog()   # 先停任何残留守护（防跨用例串扰）

    @ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                        ctypes.c_size_t, ctypes.c_ssize_t)
    def _def_proc(hwnd, msg, wp, lp):
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    WC = cg.WNDCLASSEX()
    WC.cbSize = ctypes.sizeof(WC)
    WC.lpfnWndProc = ctypes.cast(_def_proc, ctypes.c_void_p)
    WC.hInstance = 0
    WC.hbrBackground = 0
    WC.lpszClassName = "LingbanHiddenHang701"
    u32.RegisterClassExW(ctypes.byref(WC))

    def _own_visible(exclude):
        out = []

        @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_ssize_t)
        def _cb(h, _u):
            pid = ctypes.c_ulong()
            try:
                u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if pid.value == os.getpid() and h != exclude:
                    style = u32.GetWindowLongPtrW(h, -16)
                    if style & 0x10000000:
                        out.append(h)
            except Exception:  # noqa: BLE001
                pass  # silent-ok: 单窗查询失败不影响枚举
            return 1

        u32.EnumWindows(_cb, 0)
        return out

    w_h = u32.CreateWindowExW(0, "LingbanHiddenHang701", "hidden-hang",
                               0x00C00000 | 0x00080000,
                               -4000, -3900, 300, 200, None, None, 0, None)
    assert w_h, "隐藏测试窗 W_h 创建失败"
    state_t = {"hwnd": w_h, "prev": None, "prev_fn": None, "on_min": None}
    calls = []

    def _attach(h):
        calls.append(h)
        return True

    th, stop = cg._rehook_watchdog(state_t, _attach)
    w_v = 0
    try:
        pre_vis = _own_visible(w_h)
        if not pre_vis:
            # 负例：托盘隐藏态（本进程无其它可见窗）绝不得误触重挂
            _t.sleep(2.5)
            assert not calls, "无其它可见窗（托盘隐藏态）不得触发重挂"
        # 正例：可见主窗 W_v 晚到 → 守护必须重挂到它
        w_v = u32.CreateWindowExW(0, "LingbanHiddenHang701", "visible-main-701",
                                  0x00C00000 | 0x00080000 | 0x10000000,
                                  -4000, -3700, 300, 200, None, None, 0, None)
        assert w_v, "可见测试窗 W_v 创建失败"
        deadline = _t.time() + 6.0
        while _t.time() < deadline and not any(c == w_v for c in calls):
            _t.sleep(0.1)
        assert any(c == w_v for c in calls), \
            "W_v 出现后 6s 内守护未重挂（701 隐藏挂点触发器失效）"
    finally:
        stop.set()
        th.join(2)
        if w_v:
            try:
                u32.DestroyWindow(w_v)
            except Exception:  # noqa: BLE001
                pass  # silent-ok: 测试清场失败不改变断言结果
        try:
            u32.DestroyWindow(w_h)
        except Exception:  # noqa: BLE001
            pass  # silent-ok: 测试清场失败不改变断言结果


# ============================================================ v1.0.710：相似任务固化弹窗不得默认外露
def test_skill_suggest_overlay_hidden_on_load():
    """用户报障：刚打开软件、还没操作就弹「检测到重复执行的相似任务」，
    内容是 HTML 默认占位（count=3、空标题）。根因：v1.0.606 弹窗样式统一时
    #skillSuggestOverlay 被收进 display:flex 组选择器，而它没有任何初始隐藏
    规则（不像 .overlay 有 display:none、#closeAskOverlay 有内联隐藏）——每次
    页面加载默认外露。锁三层：
    ① css 必须有 #skillSuggestOverlay{display:none}（内联 style 棘轮基线 7
       不允许加第 8 处，隐藏态只能走类规则）；
    ② 该规则必须在 display:flex 组规则之后（同特异性后写才覆盖生效）；
    ③ ssCount 不得带硬编码默认值（露出时不该显示假的「3 次」）。"""
    h = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    assert re.search(r'<div id="skillSuggestOverlay"[^>]*>', h), "skillSuggestOverlay 节点丢失"
    css = io.open(os.path.join(ROOT, "css", "style.css"), encoding="utf-8").read()
    m = re.search(r"#skillSuggestOverlay\s*{[^}]*display\s*:\s*none[^}]*}", css)
    assert m, "css 缺 #skillSuggestOverlay{display:none}——页面加载即外露（v1.0.710 报障复现）"
    assert m.start() > css.find("#closeAskOverlay, #skillSuggestOverlay"), \
        "隐藏规则在 display:flex 组规则之前——同特异性下不生效"
    mc = re.search(r'<b id="ssCount">([^<]*)</b>', h)
    assert mc and mc.group(1) == "", \
        f"ssCount 带默认值 {mc.group(1)!r}——外露时显示假次数"


# ---- v1.0.711 帮助模块去技术化 ----

def test_help_view_contains_no_jargon():
    """v1.0.711（用户要求）：帮助页只讲"怎么用"，不许再冒内部实现黑话。
    锁 view-help 区块不出现内部机制词（CDP/DPAPI/Flask/WebView2/工具函数名/
    内部路径/注册表/计划任务/源码快照等）。产品名（Ollama/LM Studio）、
    UI 字段（Base URL 类配置词除外——已从帮助页移除）、用户可见功能名
    （熔断/UAC/正则/Token 用量）不在黑名单。"""
    h = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    m = re.search(r'<section[^>]*view-help[^>]*>.*?</section>', h, re.S)
    assert m, "view-help 区块丢失"
    s = m.group(0)
    banned = [
        "CDP", "DPAPI", "Flask", "WebView2", "ask_judge", "save_experience",
        "run_audit_flow", "WinError", "think:false", "agent/loop.py",
        "wecom_archive", "vLLM", "harness", "iframe", "注册表", "HKLM",
        "首字延迟", "tok/s", "Cache/File", "WeDrive", "MEMORY.md",
        "create_excel", "create_docx", "create_pptx", "pc_run", "DOM",
        "计划任务", "源码快照", "明文文件存储", "Base URL",
    ]
    hits = [w for w in banned if w in s]
    assert not hits, f"帮助页出现技术黑话: {hits}"


def test_core_top_level_lets_are_all_bridged():
    """v1.0.802（模板页整页加载失败「templates is not defined」）：ESM 顶层 let 只在
    声明模块作用域内，其它模块裸名读写会 ReferenceError——跨模块共享变量必须经
    window 桥接块（models 先例）。v1.0.756 ESM 全量迁移漏了 templates：08-templates
    裸赋值在 strict 模式下必炸，而 smoke 只加载模块不调 loadTemplates，一直没炸出来。
    本锁解析 01-core 全部顶层 let 声明，断言每一个都挂进 Object.defineProperties(window)
    ——今后新增共享变量忘桥接直接红。"""
    core = io.open(os.path.join(ROOT, "js", "01-core.js"), encoding="utf-8").read()
    lets = []
    for m in re.finditer(r"^let ([^;]+);", core, re.M):
        for name in m.group(1).split(","):
            name = name.strip().split("=")[0].strip()
            if re.fullmatch(r"[A-Za-z_$][\w$]*", name):
                lets.append(name)
    assert lets, "01-core 顶层 let 解析为空——声明形式变了，需同步更新本锁"
    mb = re.search(r"Object\.defineProperties\(window,\s*\{", core)
    assert mb, "01-core 的 window 桥接块丢失"
    keys = set(re.findall(r"^\s{2}([A-Za-z_$][\w$]*):\s*\{", core[mb.start():], re.M))
    missing = [n for n in lets if n not in keys]
    assert not missing, f"顶层 let 未挂 window 桥接（跨模块裸引用必炸 ReferenceError）：{missing}"


def test_help_toc_matches_summaries():
    """v1.0.803：帮助页顶部目录串（view-head sub）列出的节名必须都能在 view-help
    的实际 <summary> 里找到——历史漂移实证：「软件总览/多窗口跟随/文件交付/
    自我修复与版本回滚」4 个目录名与实际节名对不上（加了节忘同步目录、或改了
    节名忘同步目录）。新增/改名帮助节时，sub 目录串必须同步更新。"""
    h = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    m = re.search(r'<section[^>]*view-help[^>]*>.*?</section>', h, re.S)
    assert m, "view-help 区块丢失"
    s = m.group(0)
    msub = re.search(r'<p class="sub">使用方式速查：(.+?)</p>', s, re.S)
    assert msub, "帮助目录串（使用方式速查 sub）丢失"
    names = []
    for part in msub.group(1).rstrip("。").split("、"):
        part = part.strip()
        if ":" in part:
            part = part.split(":", 1)[1].strip()
        part = part.split("（")[0].strip()   # 去括号注释（数据四件套（…）等）
        if part:
            names.append(part)
    assert len(names) >= 15, f"目录串解析过少（{len(names)}）——解析口径与文案形态不匹配，更新本锁"
    sums_text = " || ".join(re.sub(r"<[^>]+>", "", x) for x in re.findall(r"<summary>(.*?)</summary>", s, re.S))
    orphan = [n for n in names if n not in sums_text]
    assert not orphan, f"目录串提到但帮助页没有对应节（summary）：{orphan}"


# ============================================================ P0-7 / P1-9（2026-12-01，fix-frontend）
# 行为锁：restoreHistory 幂等（P0-7 切回「助手对话」整段历史重复追加）+
# hist_* 停写 / 服务端数据源 / lsSet 配额告警 / 打包纪元语义 / 删除清存量（P1-9）。
# 复用 tools/esm_verify.js 基建：vm.SourceTextModule（真实 ESM 语义）在 mock window 上
# 求值 _entry.js 清单里的全部功能模块（12-init 排除——其初始化链在 mock DOM 下死循环，
# 与 esm_verify 同口径；模块数从 _entry.js 动态读，拆分后自动跟随），桥接块把符号写回
# window 后驱动真实函数做行为断言。harness 以字符串内嵌、
# 写入 tmp 由 node 子进程执行（与 test_esm_migration.py 同一模式，不新增 tools/ 文件）。
# 每个场景独立 boot（新 context + 全新模块求值），互不串状态。

_P0P1_HARNESS_JS = r"""/* P0-7/P1-9 行为锁 harness —— 由 tests/contract/test_frontend_render.py 生成并执行，勿手改。
 * 八个场景：
 *   restore_idempotent       P0-7：连续两次进 chat 视图 → 容器 .msg 数恒定（N 不是 N×k）
 *   conv_write_stopped_scratch_kept
 *                           P1-9（验收后口径）：conv_* pushHistory 不写（存量键值不变）；
 *                           scratch/助手对话 pushHistory 仍本地写（带 t 时间戳），偏好键仍正常写
 *   ls_set_quota             P1-9：lsSet 配额失败 → warn 恰一次、不抛、后续写仍尝试
 *   restore_from_server      P1-9：具名会话恢复走服务端会话接口（本地 2 条 vs 服务端 4 条 → 渲染 4）
 *   restore_server_fallback P1-9：服务端 500 → 本地 hist_conv_* 存量只读兜底，缓存值不被写回
 *   epoch_sync               P1-9：syncChatEpoch 在 n=0 时也清已渲染屏、清 dataset.loaded、助手空态保留
 *   delete_conv_cleans_hist  P1-9：删会话清本地 hist_conv_<id> 存量，其它 hist 不受影响
 *   scratch_budget_trim      P1-9（验收后口径）：scratch 本地写保留预算语义——超 4MB 按条丢最旧、
 *                            单条 200000 字符截断；与恢复路径共存不冲突
 *   api_timeout              P2-5：api() 统一超时——挂起 250ms 的端点必须抛 timeout 错误；
 *                            快速端点不受影响；调用方自带 signal 时不叠加超时、原样透传 AbortError
 *   reduced_motion           P2-5：matchMedia(reduced-motion)=match → __tw_set 立即整段渲染
 *                            （无 match 的对照：no-op 定时器下不吐任何字）
 *   modal_focus_management  P2-5：弹窗打开 → focusInto(veil)+trapFocus(veil, 触发元素)；
 *                            经按钮关闭 → veil 移除 + 焦点归位到触发元素
 * stdout 单行 JSON verdict。
 */
'use strict';
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(process.env.FISHEEP_ESM_ROOT || path.resolve(__dirname, '..'));

function makeMock(name) {
  const f = function () {};
  return new Proxy(f, {
    get(t, p) {
      if (p === Symbol.toPrimitive) return () => '';
      if (p === 'then') return undefined;
      if (p === Symbol.iterator) return function* () {};
      if (p === 'length') return 0;
      if (p === 'firstChild' || p === 'lastChild' || p === 'nextSibling' || p === 'previousSibling') return null;
      if (p === 'children' || p === 'childNodes') return [];
      if (p === 'name') return name;
      if (p === 'prototype') return t[p];
      if (p === Symbol.toStringTag) return 'Mock';
      return makeMock(name + '.' + String(p));
    },
    apply() { return makeMock(name + '()'); },
    construct() { return makeMock('new ' + name); },
    set() { return true; },
    has() { return true; },
    defineProperty() { return true; },
    ownKeys() { return []; },
    getOwnPropertyDescriptor() { return { configurable: true, enumerable: false, value: undefined, writable: true }; },
  });
}

// ---------- 假 DOM：只覆盖场景代码路径用到的面；未支持的选择器返回中性值、不抛 ----------

class FakeEl {
  constructor(doc, tag) {
    this._doc = doc;
    this.tagName = String(tag || 'div').toUpperCase();
    this.nodeType = 1;
    this.children = [];
    this._classes = new Set();
    this.dataset = {};
    this.style = {};
    this._innerHTML = '';
    this._text = '';
    this._parent = null;
    this._id = '';
    this.type = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.title = '';
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
    this.offsetParent = null;
  }
  set id(v) { this._id = String(v); if (this._doc && this._id) this._doc._byId.set(this._id, this); }
  get id() { return this._id; }
  get classList() {
    const s = this._classes;
    return {
      add: (...cs) => cs.forEach(c => c && s.add(String(c))),
      remove: (...cs) => cs.forEach(c => s.delete(String(c))),
      toggle: (c, force) => { if (force === undefined) force = !s.has(c); force ? s.add(c) : s.delete(c); return force; },
      contains: (c) => s.has(String(c)),
    };
  }
  set className(v) { this._classes = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get className() { return [...this._classes].join(' '); }
  set innerHTML(v) {
    this._innerHTML = String(v);
    this.children.forEach(c => { c._parent = null; });
    this.children.length = 0;
    const m = /class="([^"]+)"/.exec(String(v));
    if (m) { const c = this._doc.createElement('div'); c.className = m[1]; this.appendChild(c); }
  }
  get innerHTML() { return this._innerHTML; }
  set textContent(v) { this._text = String(v); }
  get textContent() { return this._text; }
  get firstChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children[this.children.length - 1] || null; }
  get nextElementSibling() { return null; }
  get parentNode() { return this._parent; }
  get parentElement() { return this._parent; }
  get isConnected() { return !!this._parent; }
  appendChild(c) { this.children.push(c); c._parent = this; return c; }
  append(c) { this.appendChild(c); }
  prepend(c) { this.children.unshift(c); c._parent = this; }
  removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) { this.children.splice(i, 1); c._parent = null; } return c; }
  replaceChildren() { this.children.forEach(c => { c._parent = null; }); this.children.length = 0; }
  insertBefore(c, ref) { const i = ref ? this.children.indexOf(ref) : -1; if (i >= 0) { this.children.splice(i, 0, c); } else { this.appendChild(c); } c._parent = this; return c; }
  remove() { if (this._parent) this._parent.removeChild(this); }
  querySelectorAll(sel) { return _selMatch(this.children, sel); }
  querySelector(sel) { const a = _selMatch(this.children, sel); return a.length ? a[0] : null; }
  addEventListener() {}
  removeEventListener() {}
  dispatchEvent() { return true; }
  setAttribute(n, v) { this[n] = v; }
  getAttribute(n) { return this[n] === undefined ? null : this[n]; }
  removeAttribute(n) { this[n] = null; }
  insertAdjacentHTML() {}
  insertAdjacentElement() {}
  matches() { return false; }
  focus() {}
  blur() {}
  select() {}
  setSelectionRange() {}
  scrollIntoView() {}
  scrollTo() {}
  animate() { return { finished: Promise.resolve() }; }
  contains(o) { let p = o; while (p) { if (p === this) return true; p = p._parent; } return false; }
  getBoundingClientRect() { return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  cloneNode() { return new FakeEl(this._doc, this.tagName); }
}

// 只支持 ".a" / ".a.b" / "#id" 简单选择器；复合/属性/:scope 一律返回空（场景断言只用简单选择器）
function _simpleSel(sel) {
  sel = String(sel).trim();
  if (/^\.([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)$/.test(sel)) return sel.slice(1).split('.');
  if (/^#[A-Za-z0-9_-]+$/.test(sel)) return { id: sel.slice(1) };
  return null;
}
function _selMatch(elements, sel) {
  const simple = _simpleSel(sel);
  if (!simple) return [];
  return elements.filter(e => Array.isArray(simple) ? simple.every(c => e._classes && e._classes.has(c)) : e._id === simple.id);
}

function makeDocument() {
  const byId = new Map();
  const doc = {
    _byId: byId,
    _noAuto: new Set(),
    _events: [],
    scrollingElement: null,
    createElement(tag) { return new FakeEl(doc, tag); },
    createTextNode(t) { const e = new FakeEl(doc, '#text'); e._text = String(t); return e; },
    getElementById(id) {
      id = String(id);
      if (doc._noAuto.has(id)) return null;
      if (!byId.has(id)) { const e = new FakeEl(doc, 'div'); e.id = id; byId.set(id, e); }
      return byId.get(id);
    },
    querySelectorAll(sel) { return _selMatch([...byId.values()], sel); },
    querySelector(sel) { const a = doc.querySelectorAll(sel); return a.length ? a[0] : null; },
    dispatchEvent(ev) { doc._events.push(ev); return true; },
    addEventListener() {},
    removeEventListener() {},
  };
  doc.body = new FakeEl(doc, 'body');
  doc.documentElement = new FakeEl(doc, 'html');
  doc.head = new FakeEl(doc, 'head');
  return doc;
}

// 假 localStorage：Map 实现；_fail 打开后 setItem 抛 QuotaExceededError（配额场景用）
function makeLS() {
  const m = new Map();
  const ls = {
    _fail: false,
    setItem(k, v) { if (ls._fail) { const e = new Error('QuotaExceededError'); e.name = 'QuotaExceededError'; throw e; } m.set(String(k), String(v)); },
    getItem(k) { return m.has(String(k)) ? m.get(String(k)) : null; },
    removeItem(k) { m.delete(String(k)); },
    key(i) { const ks = [...m.keys()]; return i < ks.length ? ks[i] : null; },
    clear() { m.clear(); },
    get length() { return m.size; },
  };
  return ls;
}

// 假 fetch：按前缀路由（注册顺序即匹配顺序），记录全部 URL
function makeFetch() {
  const log = [];
  const routes = new Map();
  const resp = (r) => ({ ok: r.status < 400, status: r.status, json: async () => r.body, text: async () => JSON.stringify(r.body) });
  const fn = (url, opts) => {
    log.push(String(url));
    for (const [pat, h] of routes) {
      if (String(url).startsWith(pat)) return Promise.resolve(resp(h(String(url), opts) || { status: 200, body: { ok: true } }));
    }
    return Promise.resolve(resp({ status: 200, body: { ok: true } }));
  };
  return { fn, log, routes };
}

function makeContext() {
  const store = Object.create(null);
  const P = new Proxy(store, {
    has() { return true; },
    get(t, p) {
      if (p === Symbol.toPrimitive) return () => '';
      if (p === 'then') return undefined;
      const k = String(p);
      if (p in t) return t[p];
      if (k in globalThis) return globalThis[k];
      return makeMock(k);
    },
    set(t, p, v) { t[p] = v; return true; },
    defineProperty(t, p, d) { Object.defineProperty(t, p, d); return true; },
    ownKeys(t) { return Reflect.ownKeys(t); },
    getOwnPropertyDescriptor(t, p) { return Reflect.getOwnPropertyDescriptor(t, p); },
  });
  store.window = P; store.globalThis = P; store.self = P; store.top = P; store.parent = P;

  const doc = makeDocument();
  store.document = doc;
  store.navigator = { clipboard: { writeText: async () => {} }, userAgent: 'p0p1-harness', platform: 'win32', onLine: true, language: 'zh-CN' };
  store.location = { href: 'http://localhost/', protocol: 'http:', host: 'localhost', origin: 'http://localhost', reload() {}, assign() {}, replace() {} };
  store.localStorage = makeLS();
  store.sessionStorage = makeLS();
  const logs = { log: [], warn: [], error: [], info: [], debug: [] };
  store.console = {
    log: (...a) => logs.log.push(a.map(String).join(' ')),
    warn: (...a) => logs.warn.push(a.map(String).join(' ')),
    error: (...a) => logs.error.push(a.map(String).join(' ')),
    info: (...a) => logs.info.push(a.map(String).join(' ')),
    debug: (...a) => logs.debug.push(a.map(String).join(' ')),
  };
  store.setTimeout = () => 0;
  store.setInterval = () => 0;
  store.clearTimeout = () => {};
  store.clearInterval = () => {};
  store.requestAnimationFrame = () => 0;
  store.cancelAnimationFrame = () => {};
  store.requestIdleCallback = () => 0;
  store.cancelIdleCallback = () => {};
  store.getComputedStyle = () => ({ overflowY: 'visible', overflow: 'visible', getPropertyValue: () => '' });
  store.matchMedia = () => ({ matches: false, media: '', onchange: null, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {}, dispatchEvent() { return false; } });
  const f = makeFetch();
  store.fetch = f.fn;
  store.alert = () => {};
  store.confirm = () => true;
  store.prompt = () => '';
  store.scrollTo = () => {};
  store.focus = () => {};
  store.blur = () => {};
  store.print = () => {};
  store.open = () => null;
  store.close = () => {};
  store.innerWidth = 1920;
  store.innerHeight = 1080;
  store.devicePixelRatio = 1;
  store.screen = { width: 1920, height: 1080 };
  store.history = { length: 1, state: null, pushState() {}, replaceState() {}, back() {}, forward() {} };
  class _CE { constructor(type, opt) { this.type = type; this.detail = opt && opt.detail; } }
  class _Ev { constructor(type, opt) { this.type = type; Object.assign(this, opt || {}); } }
  store.CustomEvent = _CE;
  store.Event = _Ev;
  class _Obs { constructor() {} observe() {} unobserve() {} disconnect() {} }
  store.MutationObserver = _Obs;
  store.ResizeObserver = _Obs;
  store.IntersectionObserver = _Obs;
  store.EventSource = function () { this.close = () => {}; };
  store.WebSocket = function () { this.close = () => {}; };
  store.XMLHttpRequest = function () { this.open = () => {}; this.send = () => {}; this.setRequestHeader = () => {}; };
  store.Notification = { requestPermission: async () => 'denied' };
  store.Image = function () {};
  store.Option = function () {};
  store.AbortController = globalThis.AbortController;
  store.TextDecoder = globalThis.TextDecoder;
  store.TextEncoder = globalThis.TextEncoder;
  store.performance = globalThis.performance || { now: () => 0 };
  store.crypto = globalThis.crypto || {};
  vm.createContext(P, { name: 'p0p1-harness' });
  return { ctx: P, store, doc, logs, fetch: f, ls: store.localStorage };
}

function readEntryOrder() {
  const src = fs.readFileSync(path.join(ROOT, 'js', '_entry.js'), 'utf8');
  const out = [];
  for (const m of src.matchAll(/^\s*import\s+["']([^"']+)["']\s*;?\s*$/gm)) out.push('js/' + m[1].replace(/^\.\//, ''));
  return out.filter(r => r !== 'js/12-init.js');
}

async function boot() {
  const env = makeContext();
  env.evalErrors = {};
  // v1.0.800（P1-8③ 拆分试点配套）：linker 从「见 import 即 throw」改为真实解析
  // js/ 下相对导入（支持模块间 import 与循环 import——ESM 实例化语义下安全）。
  // 10b 拆分落地前无任何模块带 import，此 linker 与旧行为完全等价。
  const cache = new Map();
  const loader = (spec, parentRel) => {
    if (!/^\.\//.test(spec)) throw new Error('不允许的 import：' + spec + '（' + parentRel + '）');
    const rel = 'js/' + spec.replace(/^\.\//, '');   // 入口模块全在 js/ 根，相对路径直接拼
    if (!cache.has(rel)) {
      const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
      cache.set(rel, new vm.SourceTextModule(src, {
        context: env.ctx, identifier: rel,
        initializeImportMeta(meta) { meta.url = 'file:///' + rel; },
      }));
    }
    return cache.get(rel);
  };
  for (const rel of readEntryOrder()) {
    if (!cache.has(rel)) {
      const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
      cache.set(rel, new vm.SourceTextModule(src, {
        context: env.ctx, identifier: rel,
        initializeImportMeta(meta) { meta.url = 'file:///' + rel; },
      }));
    }
    const mod = cache.get(rel);
    // v1.0.800（P1-8③ 循环 import）：模块可能已作为「更早模块的依赖」被 link/evaluate，
    // 再 link() 会抛「Module status must be unlinked」。按 mod.status 幂等（与
    // tools/esm_verify.js 同口径；.linked 判据在已 evaluate 的模块上不可靠，改用 status）：
    // 已 link 的只补 evaluate，已 evaluate 的跳过。
    if (mod.status === 'unlinked') {
      await mod.link((spec) => loader(spec, rel));
    }
    if (mod.status === 'linked') {
      try { await mod.evaluate(); } catch (e) { env.evalErrors[rel] = String(e.message || e).slice(0, 300); }
    }
  }
  return env;
}

const msgCount = (el) => el.children.filter(c => c.classList && c.classList.contains('msg')).length;
const histDump = (ls) => { const o = {}; for (let i = 0; i < ls.length; i++) { const k = ls.key(i); if (k && k.indexOf('hist_') === 0) o[k] = ls.getItem(k); } return o; };
async function spin(n) { for (let i = 0; i < (n || 30); i++) await Promise.resolve(); }

async function s1_restore_idempotent(env) {
  const { store, doc, ls } = env;
  ls.setItem('hist_setChatPane', JSON.stringify([
    { role: 'user', text: 'first' }, { role: 'agent', text: 'second' }, { role: 'user', text: 'third' }
  ]));
  store.openView('chat');   // 非 conv 路径全同步：返回时 DOM 已渲染
  const sp = doc.getElementById('setChatPane');
  const n1 = msgCount(sp), t1 = sp.children.length;
  store.openView('chat');   // 第二次进入（P0-7 的复现路径）
  const n2 = msgCount(sp), t2 = sp.children.length;
  const ok = n1 === 3 && n2 === 3 && t1 === t2;
  return { pass: ok, detail: '第一次进入 ' + n1 + ' 条 msg / ' + t1 + ' 子节点；第二次 ' + n2 + ' 条 msg / ' + t2 + ' 子节点（应恒定 3 条）' };
}

async function s2_conv_write_stopped_scratch_kept(env) {
  const { store, ls } = env;
  // conv_* 停写：老存量键值不被碰（conv_* 服务端权威，本地不再生第二份）
  ls.setItem('hist_conv_abc', '[]');
  store.pushHistory('conv_abc', { role: 'user', text: 'm1' });
  store.pushHistory('conv_abc', { role: 'agent', text: 'm2' });
  const convUntouched = ls.getItem('hist_conv_abc') === '[]';
  // scratch/助手对话无服务端落点：仍本地写（主视图 UX 依赖跨重启持久，4MB 预算有界）
  store.pushHistory('setChatPane', { role: 'user', text: 'a' });
  let sp = null; try { sp = JSON.parse(ls.getItem('hist_setChatPane') || 'null'); } catch (e) {}
  const spOk = sp && sp.length === 1 && sp[0].text === 'a' && typeof sp[0].t === 'string';
  store.pushHistory('opPane', { role: 'user', text: 'b' });
  let op = null; try { op = JSON.parse(ls.getItem('hist_opPane') || 'null'); } catch (e) {}
  const opOk = op && op.length === 1 && op[0].text === 'b';
  // 偏好键走同一 lsSet 通道，不受 hist 口径影响
  ls.setItem('taskRailFold', '0');
  store.lsSet('taskRailFold', '1');
  const prefOk = ls.getItem('taskRailFold') === '1';
  const ok = convUntouched && spOk && opOk && prefOk;
  return { pass: ok, detail: 'conv_abc 存量不变=' + convUntouched + '；setChatPane 写入=' + !!spOk + '（t=' + (sp && sp[0] && sp[0].t) + '）；opPane 写入=' + !!opOk + '；偏好写入=' + prefOk };
}

async function s3_ls_set_quota(env) {
  const { store, ls, logs } = env;
  ls._fail = true;
  let threw = false;
  try { store.lsSet('taskRailFold', '1'); } catch (e) { threw = true; }
  const w1 = logs.warn.length;
  store.lsSet('otherPref', '2');
  const w2 = logs.warn.length;
  ls._fail = false;
  store.lsSet('taskRailFold', '1');
  const stored = ls.getItem('taskRailFold') === '1';
  const ok = !threw && w1 === 1 && w2 === 1 && stored && /taskRailFold/.test(logs.warn[0] || '');
  return { pass: ok, detail: '抛出=' + threw + '；warn 次数 ' + w1 + '→' + w2 + '（应恰 1）；失败后恢复仍写入=' + stored };
}

async function s4_restore_from_server(env) {
  const { store, doc, ls, fetch: fb } = env;
  fb.routes.set('/api/conversations/messages', (url) => {
    if (url.indexOf('id=xyz') < 0) return { status: 404, body: { error: 'not found' } };
    return { status: 200, body: { ok: true, id: 'xyz', title: 'T', archived: false, messages: [
      { role: 'user', content: 'q1', ts: '10:00' }, { role: 'agent', content: 'a1', ts: '10:01' },
      { role: 'user', content: 'q2', ts: '10:02' }, { role: 'agent', content: 'a2', ts: '10:03' }
    ] } };
  });
  ls.setItem('hist_conv_xyz', JSON.stringify([{ role: 'user', text: 'old1' }, { role: 'agent', text: 'old2' }]));
  await store.restoreHistory('conv_xyz');
  const cv = doc.getElementById('cv_conv_xyz');
  const n = msgCount(cv);
  const loaded = cv.dataset.loaded === '1';
  const fetched = fb.log.some(u => u === '/api/conversations/messages?id=xyz');
  const localUntouched = (ls.getItem('hist_conv_xyz') || '').length > 0;
  const ok = n === 4 && loaded && fetched && localUntouched;
  return { pass: ok, detail: '服务端 4 条 vs 本地 2 条 → 渲染 ' + n + ' 条 msg；loaded=' + cv.dataset.loaded + '；fetch 命中=' + fetched + '；本地缓存未动=' + localUntouched };
}

async function s5_server_fallback(env) {
  const { store, doc, ls, fetch: fb } = env;
  fb.routes.set('/api/conversations/messages', () => ({ status: 500, body: { error: 'boom' } }));
  ls.setItem('hist_conv_xyz', JSON.stringify([{ role: 'user', text: 'old1' }, { role: 'agent', text: 'old2' }]));
  const before = ls.getItem('hist_conv_xyz');
  await store.restoreHistory('conv_xyz');
  const cv = doc.getElementById('cv_conv_xyz');
  const n = msgCount(cv);
  const notLoaded = !cv.dataset.loaded;
  const untouched = ls.getItem('hist_conv_xyz') === before;
  const ok = n === 2 && notLoaded && untouched;
  return { pass: ok, detail: '服务端 500 → 本地兜底渲染 ' + n + ' 条（应 2）；loaded 未置=' + notLoaded + '；缓存未写回=' + untouched };
}

async function s6_epoch_sync(env) {
  const { store, doc, ls } = env;
  ls.setItem('hist_opPane', '["a"]');
  ls.setItem('hist_setChatPane', '["b"]');
  ls.setItem('hist_conv_aaa', '["c"]');
  ls.setItem('chatEpoch', '1');
  const host = doc.getElementById('opPane');
  const mkCv = (id) => { const cv = doc.createElement('div'); cv.className = 'chatpane conv-view'; cv.id = id; cv.dataset.loaded = '1'; const m = doc.createElement('div'); m.className = 'msg agent'; cv.appendChild(m); host.appendChild(cv); return cv; };
  const cvA = mkCv('cv_conv_aaa');
  const cvS = mkCv('cv_scratch');
  const sp = doc.getElementById('setChatPane');
  const mSp = doc.createElement('div'); mSp.className = 'msg user'; sp.appendChild(mSp);
  const r1 = store.syncChatEpoch(2);
  const histGone = Object.keys(histDump(ls)).length === 0;
  const epoch = ls.getItem('chatEpoch') === '2';
  const cleared = msgCount(cvA) === 0 && msgCount(cvS) === 0 && msgCount(sp) === 0;
  const loadedCleared = cvA.dataset.loaded === '';
  const r2 = store.syncChatEpoch(2);
  // n=0 子例：本地 hist_* 一条都没有时，服务端渲染出来的屏仍必须被清（新数据源下的纪元语义）
  const cvB = mkCv('cv_conv_bbb');
  const r3 = store.syncChatEpoch(3);
  const bbbCleared = msgCount(cvB) === 0 && cvB.dataset.loaded === '';
  // 助手对话无真实气泡时保留静态空态占位
  const emptyEl = doc.createElement('div'); emptyEl.className = 'empty'; sp.appendChild(emptyEl);
  const r4 = store.syncChatEpoch(4);
  const kept = sp.children.length === 1 && sp.children[0].classList.contains('empty');
  const ok = r1 === true && histGone && epoch && cleared && loadedCleared && r2 === false && r3 === true && bbbCleared && r4 === true && kept;
  return { pass: ok, detail: 'r1=' + r1 + ' histGone=' + histGone + ' epoch=' + epoch + ' 屏清空=' + cleared + ' loaded清空=' + loadedCleared + ' r2=' + r2 + ' r3=' + r3 + ' bbbCleared=' + bbbCleared + ' 空态保留=' + kept };
}

async function s7_delete_conv(env) {
  const { store, doc, ls, fetch: fb } = env;
  ls.setItem('hist_conv_xyz', '["old"]');
  ls.setItem('hist_setChatPane', '["keep"]');
  fb.routes.set('/api/conversations/delete', () => ({ status: 200, body: { ok: true } }));
  fb.routes.set('/api/conversations', () => ({ status: 200, body: { ok: true, conversations: [] } }));
  doc._noAuto.add('confirmTitle');   // 弹层缺失 → confirmAsk 兜底直通 onOk（08-templates:443）
  await store.deleteConversation('xyz');
  await spin();
  const gone = ls.getItem('hist_conv_xyz') === null;
  const kept = ls.getItem('hist_setChatPane') === '["keep"]';
  const called = fb.log.some(u => u === '/api/conversations/delete');
  const ok = gone && kept && called;
  return { pass: ok, detail: 'hist_conv_xyz 已清=' + gone + '；其它 hist 未误伤=' + kept + '；删除接口已调用=' + called };
}

async function s8_scratch_budget_trim(env) {
  const { store, ls } = env;
  // 预算语义保留：3×1.5MB 存量（≈4.5MB）+ 1 条新消息 > 4MB 预算 → 按条丢最旧，裁到 3 条
  const seed = [
    { role: 'user', text: 'x'.repeat(1500000), t: '10:00' },
    { role: 'agent', text: 'y'.repeat(1500000), t: '10:01' },
    { role: 'user', text: 'z'.repeat(1500000), t: '10:02' },
  ];
  ls.setItem('hist_opPane', JSON.stringify(seed));
  store.pushHistory('opPane', { role: 'user', text: 'newest' });
  let h = null; try { h = JSON.parse(ls.getItem('hist_opPane') || 'null'); } catch (e) {}
  const trimmed = h && h.length === 3 && h[0].text === seed[1].text && h[1].text === seed[2].text && h[2].text === 'newest';
  // 单条 200000 字符截断（超长文本不撑爆配额）；截断后 2×1.5MB+200KB 未超预算，不再裁
  store.pushHistory('opPane', { role: 'user', text: 'y'.repeat(300000) });
  let h2 = null; try { h2 = JSON.parse(ls.getItem('hist_opPane') || 'null'); } catch (e) {}
  const expectCut = 'y'.repeat(200000) + '…（内容过长已截断）';
  const cutOk = h2 && h2.length === 4 && h2[3].text === expectCut;
  const ok = trimmed && cutOk;
  return { pass: ok, detail: '超 4MB 预算丢最旧=' + !!trimmed + '（剩 ' + (h && h.length) + ' 条，最旧已丢）；200000 截断=' + !!cutOk };
}

// P2-5：api() 统一超时。harness 默认定时器是 no-op，这里换上真定时器；
// fetch 换成「挂起直到被 abort」的假实现（快速端点照常秒回，证明超时不误伤）。
async function s9_api_timeout(env) {
  const { store } = env;
  store.setTimeout = (fn, ms) => globalThis.setTimeout(fn, ms);
  store.clearTimeout = (id) => globalThis.clearTimeout(id);
  const abortErr = () => { const e = new Error('signal is aborted without reason'); e.name = 'AbortError'; return e; };
  store.fetch = (url, opts) => {
    const sig = opts && opts.signal;
    if (sig && sig.aborted) return Promise.reject(abortErr());
    if (String(url).indexOf('/api/hang') === 0) {
      return new Promise((_resolve, reject) => {
        sig.addEventListener('abort', () => reject(abortErr()));
      });
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true, fast: true }) });
  };
  let failed = false, err = null, fastOk = false, ownSig = false;
  store.api.TIMEOUT_MS = 250;   // 函数属性覆写（v1.0.800 统一超时的可调口）
  try { await store.api('/api/hang'); } catch (e) { failed = true; err = e; }
  const timedOut = failed && /timeout/i.test(String((err && err.message) || ''));
  try { const d = await store.api('/api/fast'); fastOk = !!(d && d.fast); } catch (e) {}
  // 调用方自带 signal（已 abort）→ 不叠加统一超时，AbortError 原样上抛（message 不是 timeout 话术）
  const ac = new globalThis.AbortController(); ac.abort();
  try { await store.api('/api/fast', { signal: ac.signal }); }
  catch (e) { ownSig = !!(e && e.name === 'AbortError' && !/timeout/i.test(String(e.message || ''))); }
  const ok = timedOut && fastOk && ownSig;
  return { pass: ok, detail: '挂起 250ms→timeout 错误=' + !!timedOut + '（' + String((err && err.message) || '').slice(0, 60) + '）；快速端点不受影响=' + fastOk + '；自带 signal 透传 AbortError=' + ownSig };
}

// P2-5：prefers-reduced-motion → 打字机跳过逐字动画、整段立即渲染。
// 对照：harness 的 setInterval 是 no-op（定时器永远不 tick）——未开启 reduced-motion
// 时 __tw_set 只建定时器不吐字；开启后必须一次到位。
async function s10_reduced_motion(env) {
  const { store, doc } = env;
  const mkMsg = () => { const el = doc.createElement('div'); el.className = 'msg agent streaming'; const mc = doc.createElement('div'); mc.className = 'mc'; el.appendChild(mc); return { el, mc }; };
  const a = mkMsg();
  store.__tw_set('rmA', a.el, 'CONTROL-TEXT');
  await spin(5);
  const controlEmpty = a.mc.innerHTML.indexOf('CONTROL-TEXT') < 0;   // 定时器没 tick → 未吐字
  store.matchMedia = (q) => ({
    matches: String(q).indexOf('prefers-reduced-motion') >= 0, media: q,
    addListener() {}, addEventListener() {}, removeListener() {}, removeEventListener() {},
    dispatchEvent() { return false; },
  });
  const b = mkMsg();
  store.__tw_set('rmB', b.el, 'FULL-TEXT-VISIBLE');
  await spin(5);
  const instant = b.mc.innerHTML.indexOf('FULL-TEXT-VISIBLE') >= 0;
  const ok = controlEmpty && instant;
  return { pass: ok, detail: '对照（未 reduced-motion）无即时吐字=' + controlEmpty + '；reduced-motion 整段立现=' + instant + '（innerHTML 前 40：' + b.mc.innerHTML.slice(0, 40) + '）' };
}

// P2-5：弹窗焦点管理最小集——打开时 focusInto(veil)+trapFocus(veil, 触发元素)，
// 经按钮关闭时 veil 移除且焦点归位。trapFocus/focusInto 原语在 12-init（harness
// 不加载 12-init），这里用记录型 stub 占位，锁的是「真实弹窗代码路径确实接线」。
async function s11_modal_focus_management(env) {
  const { store, doc } = env;
  const calls = { focusInto: [], trap: [], released: [] };
  store.focusInto = (root) => { calls.focusInto.push(root && root.id); };
  store.trapFocus = (veil, prev) => {
    calls.trap.push([veil && veil.id, prev && prev.id]);
    return function cleanup() { calls.released.push(veil && veil.id); if (prev && prev.focus) prev.focus(); };
  };
  const focusLog = [];
  const trigger = doc.createElement('button'); trigger.id = 'triggerBtn';
  trigger.focus = () => focusLog.push('trigger');
  doc.activeElement = trigger;
  doc._noAuto.add('askUserModal');   // 弹层未开过 → modalBusy 的 getElementById 探测必须为 null（同 s7 的 _noAuto 口径）
  store.runStream = async () => {};   // 桩掉流式执行（bridge setter 改模块绑定），弹窗关闭路径只测焦点
  await store.showAskUserModal('scratch', { question: 'q', options: ['a', 'b'], allow_text: false });
  doc._noAuto.delete('askUserModal');   // 已开过 → 解除短路，按 id 找回真 veil
  const veiled = doc.getElementById('askUserModal');
  const focusIn = calls.focusInto.length === 1 && calls.focusInto[0] === 'askUserModal';
  const trapped = calls.trap.length === 1 && calls.trap[0][0] === 'askUserModal' && calls.trap[0][1] === 'triggerBtn';
  const skipBtn = doc.getElementById('askSkip');
  let closed = false;
  if (skipBtn && typeof skipBtn.onclick === 'function') { skipBtn.onclick(); closed = true; }
  const gone = closed && veiled.parentNode === null;
  const released = calls.released.length === 1 && calls.released[0] === 'askUserModal';
  const focusBack = focusLog.length === 1 && focusLog[0] === 'trigger';
  const ok = focusIn && trapped && gone && released && focusBack;
  return { pass: ok, detail: 'focusInto→' + JSON.stringify(calls.focusInto) + '；trap(veil,prev)=' + JSON.stringify(calls.trap) + '；关闭后 released=' + JSON.stringify(calls.released) + '；焦点归位=' + JSON.stringify(focusLog) + '；veil 已移除=' + gone };
}

async function main() {
  const scenarios = {
    restore_idempotent: s1_restore_idempotent,
    conv_write_stopped_scratch_kept: s2_conv_write_stopped_scratch_kept,
    ls_set_quota: s3_ls_set_quota,
    restore_from_server: s4_restore_from_server,
    restore_server_fallback: s5_server_fallback,
    epoch_sync: s6_epoch_sync,
    delete_conv_cleans_hist: s7_delete_conv,
    scratch_budget_trim: s8_scratch_budget_trim,
    api_timeout: s9_api_timeout,
    reduced_motion: s10_reduced_motion,
    modal_focus_management: s11_modal_focus_management,
  };
  const out = { ok: false, errors: [], scenarios: {} };
  for (const [name, fn] of Object.entries(scenarios)) {
    let res;
    try {
      const env = await boot();
      if (Object.keys(env.evalErrors).length) throw new Error('模块求值异常 ' + JSON.stringify(env.evalErrors));
      res = await fn(env);
    } catch (e) {
      res = { pass: false, detail: '异常：' + String(e && e.stack || e).slice(0, 400) };
    }
    out.scenarios[name] = res;
    if (!res.pass) out.errors.push(name + ': ' + res.detail);
  }
  out.ok = out.errors.length === 0;
  console.log(JSON.stringify(out));
}

main().catch(e => {
  console.log(JSON.stringify({ ok: false, errors: ['fatal: ' + String(e && e.stack || e).slice(0, 600)] }));
  process.exit(1);
});
"""


def _p0p1_node():
    try:
        from core import portable
        return portable.find_node()
    except Exception:
        return None


def _run_p0p1_harness(mutate=None):
    """跑 P0-7/P1-9 harness；mutate(tmp_proj_dir) 给变异锁在项目副本上动刀。"""
    import shutil
    import tempfile

    node = _p0p1_node()
    if not node:
        pytest.skip("无 node：P0-7/P1-9 行为锁跳过（环境性红不进基线）")
    proj = ROOT
    tmpd = None
    if mutate:
        tmpd = tempfile.mkdtemp(prefix="fisheep_p0p1_")
        proj = os.path.join(tmpd, "proj")
        os.makedirs(os.path.join(proj, "js"))
        shutil.copyfile(os.path.join(ROOT, "index.html"), os.path.join(proj, "index.html"))
        for fn in sorted(os.listdir(os.path.join(ROOT, "js"))):
            if fn.endswith(".js"):
                shutil.copyfile(os.path.join(ROOT, "js", fn), os.path.join(proj, "js", fn))
        mutate(proj)
    td = tempfile.mkdtemp(prefix="fisheep_p0p1h_")
    try:
        script = os.path.join(td, "harness.js")
        with io.open(script, "w", encoding="utf-8") as f:
            f.write(_P0P1_HARNESS_JS)
        env = dict(os.environ)
        env["FISHEEP_ESM_ROOT"] = str(proj)
        r = subprocess.run([node, "--experimental-vm-modules", script],
                          capture_output=True, text=True, encoding="utf-8",
                          env=env, timeout=180, cwd=proj)
        lines = [x for x in (r.stdout or "").strip().splitlines() if x.startswith("{")]
        assert lines, (r.returncode, (r.stdout or "")[-500:], (r.stderr or "")[-500:])
        return json.loads(lines[-1])
    finally:
        shutil.rmtree(td, ignore_errors=True)
        if tmpd:
            shutil.rmtree(tmpd, ignore_errors=True)


def test_p0p1_history_behavior_locks():
    """主锁：八场景全绿。逐场景明细：
    ① 连续两次进 chat 视图 → 容器 .msg 数恒定（P0-7，N 不是 N×k）；
    ② conv_* pushHistory 停写（老存量键值不变，服务端权威）；scratch/助手对话 pushHistory
       仍本地写（主视图 UX 依赖跨重启持久，带 t 时间戳）；偏好键（taskRailFold）仍正常写；
    ③ lsSet 配额失败（mock 抛 QuotaExceededError）→ warn 恰一次、不抛、恢复后仍尝试写；
    ④ 具名会话恢复走服务端 /api/conversations/messages（本地 2 条 vs 服务端 4 条 → 渲染 4，
       且置 dataset.loaded 与 switchConv 守卫对齐）；
    ⑤ 服务端 500 → 本地 hist_conv_* 老存量只读兜底渲染 2 条，缓存值不被写回；
    ⑥ syncChatEpoch：hist_* 全清 + 已渲染屏清空（含 n=0 时服务端渲染的屏）+ 清 dataset.loaded
       + 助手对话无真实气泡时保留空态 + 二次同纪元返回 False；
    ⑦ 删除会话连带清本地 hist_conv_<id> 存量，其它 hist 不受影响；
    ⑧ scratch 本地写保留预算语义（验收后口径）：超 4MB 按条丢最旧、单条 200000 字符截断，
       与恢复路径共存不冲突；
    ⑨ api() 统一超时（v1.0.800 P2-5）：挂起端点 250ms 抛 timeout、快速端点不误伤、
       调用方自带 signal 时不叠加超时且 AbortError 原样透传；
    ⑩ prefers-reduced-motion 匹配 → 打字机整段立现（未匹配的对照在 no-op 定时器下不吐字）；
    ⑪ 弹窗焦点管理最小集：打开 → focusInto(veil)+trapFocus(veil,触发元素)；
       按钮关闭 → veil 移除 + 焦点归位（trapFocus/focusInto 原语在 12-init，用记录型 stub 锁接线）。"""
    d = _run_p0p1_harness()
    assert d.get("ok") is True, d.get("errors")
    for name, res in d["scenarios"].items():
        assert res.get("pass") is True, (name, res)
    need = {"restore_idempotent", "conv_write_stopped_scratch_kept", "ls_set_quota",
            "restore_from_server", "restore_server_fallback", "epoch_sync",
            "delete_conv_cleans_hist", "scratch_budget_trim",
            "api_timeout", "reduced_motion", "modal_focus_management"}
    assert need <= set(d["scenarios"]), sorted(d["scenarios"])


def test_p0p1_guard_overreach_makes_lock_fail(tmp_path):
    """变异锁①：幂等守卫被改成「一律视为已渲染」→ 首进即跳过恢复、容器恒空，
    restore_idempotent 必须变红（防止有人把守卫『优化』过头）。"""
    def _mut(proj):
        p = os.path.join(proj, "js", "10-chat.js")
        s = io.open(p, encoding="utf-8").read()
        needle = "if(rendered) return;"
        assert s.count(needle) == 1, "幂等守卫行已变动，变异点需同步更新"
        io.open(p, "w", encoding="utf-8").write(s.replace(needle, "if(true) return;", 1))
    d = _run_p0p1_harness(_mut)
    assert d.get("ok") is False, d
    assert d["scenarios"].get("restore_idempotent", {}).get("pass") is False


def test_p0p1_write_resume_makes_lock_fail(tmp_path):
    """变异锁②：任意 pane 复活无条件写点（回退到旧实现「一切 pane 都写」的形态）→
    conv_write_stopped_scratch_kept 必须变红（conv_* 被写回第二份冗余副本）。
    防的是『顺手把 conv_* 守卫删掉』悄悄破坏双份冗余修复。"""
    def _mut(proj):
        p = os.path.join(proj, "js", "10-chat.js")
        s = io.open(p, encoding="utf-8").read()
        needle = "function pushHistory(paneId,item){"
        assert needle in s, "pushHistory 签名已变动，变异点需同步更新"
        i = s.index(needle) + len(needle)
        inj = '\n  lsSet("hist_"+_histKey(paneId), JSON.stringify([{role:"user",text:"MUT"}]));\n'
        io.open(p, "w", encoding="utf-8").write(s[:i] + inj + s[i:])
    d = _run_p0p1_harness(_mut)
    assert d.get("ok") is False, d
    assert d["scenarios"].get("conv_write_stopped_scratch_kept", {}).get("pass") is False
