# -*- coding: utf-8 -*-
"""routes/b_schedules — 定时任务 CRUD + 任务轨迹查询（v1.0.832 自 b_admin.py 拆出）

/schedules* 五端点（v1.0.647 自 routes/schedule.py 并入 b_admin，现再拆为独立
文件——与 services/scheduler.py 一一对应）+ /runs 两端点（v1.0.755 任务轨迹）。
蓝图对象复用 b_admin 的 mgmt_admin（同蓝图注册，URL 与 endpoint 名不变；
test_run_trace 的 from routes.b_admin import _RUN_ID_RE 由 b_admin 尾部转发保住）。
"""
import re

from flask import request, jsonify

from core.logging import log_event
from core.config_store import load_config
from .b_admin import bp  # 共享 mgmt_admin 蓝图对象（v1.0.832 拆分：路由注册不换蓝图）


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

