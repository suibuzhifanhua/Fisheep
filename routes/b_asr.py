# -*- coding: utf-8 -*-
"""routes.b_asr — 语音组件三端点（v1.0.832 自 b_admin.py 拆出，域内聚拢）

status / install / transcribe 全部只依赖 services.asr，与 b_admin 其余管理域
零共享。蓝图对象复用 b_admin 的 mgmt_admin（同蓝图注册，URL 前缀与 endpoint
名全部不变——test_route_map / test_contract_b_admin 的锁不受影响）。
"""
from flask import request, jsonify

from .b_admin import bp  # 共享 mgmt_admin 蓝图对象（v1.0.832 拆分：路由注册不换蓝图）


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


