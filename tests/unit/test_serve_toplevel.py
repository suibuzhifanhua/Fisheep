"""v1.0.800（P2-25）：backend._serve 顶层兜底行为锁。

背景：_serve 原形态无顶层 try——waitress serve() 绑定端口后抛错 → 回退
app.run 绑不到同端口 → 异常逃逸 → API 线程静默死亡、界面整体假死且无痕。
修复后两条承载路径都失败时：_serve 不抛异常（线程被接住）+ 原生通知被发出
（用户可见"服务停了"）。

行为锁判据（不 grep 源码文本）：
1. waitress.serve 与 app.run 双双抛错 → B._serve() 正常返回（旧形态此处直接抛）；
2. native_toast 恰被调用一次（通知尝试发生；不断言文案——文案可变）；
3. 正常路径（waitress serve 阻塞返回后 return）不受顶层 try 影响。
"""
import backend as B  # noqa: F401（确保 app 组装完成，与 test_audit_batch 同款惯例）
import waitress


def test_serve_both_paths_fail_is_caught_and_toasted(monkeypatch):
    """双失败：_serve 不抛 + 恰好一次原生通知（旧形态 = 该用例直接红）。"""
    toasts = []
    monkeypatch.setattr("core.notify.native_toast",
                        lambda *a, **k: toasts.append((a, k)))

    def _boom_waitress(*a, **k):
        raise RuntimeError("waitress boom")

    def _boom_werkzeug(*a, **k):
        raise RuntimeError("werkzeug boom")

    monkeypatch.setattr(waitress, "serve", _boom_waitress)
    monkeypatch.setattr(B.app, "run", _boom_werkzeug)

    # 旧形态：此行抛 RuntimeError（线程死亡）；新形态：顶层接住，正常返回
    B._serve()

    assert len(toasts) == 1, "服务异常死亡必须发一次原生通知"


def test_serve_waitress_ok_path_still_short_circuits(monkeypatch):
    """waitress 路径正常（阻塞后返回）→ 走 return，app.run 不得被调用。"""
    ran = {"werkzeug": 0, "toasts": 0}
    monkeypatch.setattr(
        "core.notify.native_toast",
        lambda *a, **k: ran.__setitem__("toasts", ran["toasts"] + 1))

    def _ok_waitress(*a, **k):
        # 模拟 serve 阻塞结束（进程退出前正常返回）
        return None

    def _boom_werkzeug(*a, **k):
        ran["werkzeug"] += 1
        raise AssertionError("waitress 正常时不得回退 app.run")

    monkeypatch.setattr(waitress, "serve", _ok_waitress)
    monkeypatch.setattr(B.app, "run", _boom_werkzeug)

    B._serve()

    assert ran["werkzeug"] == 0
    assert ran["toasts"] == 0, "正常路径不得发 FATAL 通知"
