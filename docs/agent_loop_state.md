# `_agent_loop_core` 状态清单（v1.0.793 第二批拆分前置）

> 依据 `docs/agent_loop_拆分方案.md` 4.2：第二批（`_RoundState` 状态对象化）的前提
> 是把全部局部变量按「跨轮持久 / 单轮临时 / 只读上下文」三类归属列清。
> 本清单由 AST 扫描生成（v1.0.793 第一批拆分后实测），人工归类。

## 一、实测结构（v1.0.793 第一批后）

```
_agent_loop_core: L587-L1848 = 1,262 行
  初始化段        L587-L929   约 340 行（参数归一/断点恢复/状态初始化）
  while 主循环    L931-L1685  755 行
    ├ 轮首预算     （已抽 _round_head_budget / _soft_budget_tail）
    ├ LLM 流式请求  约 110 行（含重试/降级/超长闭环，错误分类已抽 _classify_stream_error）
    ├ 无调用确认    （拼装已抽 _no_call_confirm_msgs / _no_call_finish_notice）
    └ 工具批次 for  L1191-L1666 = 476 行 ← 第二批主战场
  收尾段          L1687-L1848  162 行 ← 第三批
```

赋值过的局部名 140 个（下划线 110 / 非下划线 30）。
工具批次 for 外部依赖 57 名、for 内赋值 67 名。

## 二、三类归属

### A. 跨轮持久状态（`_RoundState` 候选字段）

任务全程可变、跨 while 轮次读写的状态。**第二批收进 `_RoundState`**：

| 变量 | 初值 | 语义 |
|---|---|---|
| `current_round` | 0（carry_rounds 时 = resumed_from） | 已耗轮数（预算扣减） |
| `no_call_rounds` | 0 | 连续无工具调用轮数（完成确认机制） |
| `tail_started` | False | 已进入自动收尾续跑段 |
| `finished` | False | 任务完成标志 |
| `final_answer` | "" | 最终答复（finish 工具或直接作答） |
| `_aborted` | False | 用户主动停止 |
| `_answer_truncated` | False | finish_reason=length 半截答复 |
| `_final_text_streamed` | False | 正文已作为 token 推给前端 |
| `_goal_blocked` | False | judge 复核判「目标受阻」 |
| `_compress_fail_streak` | 0 | 上下文压缩连续失败次数 |
| `_goal_rounds_warn80` | False | 轮次预算 80% 一次性预警已发 |
| `_budget_warn80` | False | 软预算 80% 一次性预警已发 |
| `_tail_rounds_used` | 0 | 无限模式收尾段已用轮数 |
| `_ctx_overflow_retries` | 0 | 上下文超长重试计数（上限 3） |
| `_prompt_chars_total` | 0 | 累计 prompt 字符（token 估算） |
| `_msgs_chars` | 初始上下文字符数 | 上下文增量字符计数 |
| `_guard` | LoopGuard() | 死循环熔断状态机 |
| `_usage_sum` | {prompt_tokens:0, completion_tokens:0} | 服务端 usage 累计 |
| `_produced_files` | [] | 产出文件清单 |
| `_finish_guard_fp` | None | 最近 read 的 form_progress |
| `_finish_guard_exam` | None | 最近 read 的答题进度 |
| `_finish_reject_streak` | 0 | finish 连续被拒次数 |
| `_read_ok_ever` | False | 发生过成功的页面读取 |
| `_page_op_seen` | False | 发生过页面操作 |
| `_tool_err_notified` | False | 工具失败提示已发 |
| `_judge_fail_n` | 0 | judge 升级失败计数 |
| `_last_links` | None | 最近 read 的 links |
| `_last_read_hash` | "" | 最近读取内容哈希（重复读熔断） |
| `_progress_done` | 0 | append_progress 成功次数 |
| `_tool_n` | 0 | 工具调用总次数 |
| `_tool_err_n` | 0 | 工具失败次数 |
| `_tool_err_n_real` | 0 | 不含 finish 拒绝的失败次数 |
| `_pending_approvals` | 0 | 进入审批队列条数 |
| `_tool_names` | [] | 已调用工具名（去重） |
| `_batch_meta` | None | 批量任务元信息 |
| `_prefetch` | None | 预取状态 |

### B. 单轮临时（每轮 while 体重置，不进状态对象）

`round_no` / `round_text` / `round_start` / `calls` / `got_done` /
`first_token_sent` / `_interrupt_reason` / `_finish_reason` /
`_round_text_extra` / `_ctx_retry` / `asst` / `asst_idx` / `_read_calls` /
`_head_sse` / `_notice` / `_truncated` / `_need_save` / `_a` / `_u` /
for 内 67 个临时名（`_act` / `_gate` / `_jv` / `_jd` / `_rej` …）

### C. 只读上下文（任务全程不变，构造一次传引用）

`cfg` / `model` / `model_id` / `judge` / `judge_escalated` / `pane_id` /
`readonly` / `permission_level` / `unlimited` / `max_rounds` / `total_rounds` /
`_rounds_display` / `_meta_max` / `_base_chars` / `_goal_text` / `tools` /
`_hub_hint` / `state`（断点数据，恢复后不再变） / `resumed_from` /
`_stop_requested`（闭包） / `loop_msgs`（消息列表本体——**可变但语义是
"上下文"而非"计数器"，保持原位传递，不收进状态对象**）

## 三、第二批迁移顺序（每步全量 pytest）

1. **定义 `_RoundState`**（`__slots__` + `__init__`），字段 = A 类 36 个。
   初始化段逐字段搬入，主循环引用改 `st.xxx`。**纯机械替换，零行为变更**。
2. **工具批次 for 拆 `_dispatch_one_tool`**：单工具调度（审批闸门/读写判定/
   dispatch 调用/结果截断），入参 `(st, call, ctx)`，返回 `ToolOutcome`。
3. **结果回填拆 `_apply_tool_outcome`**：finish 预提交校验/judge 升级/护栏
   计数/产出文件登记/loop_msgs 回填。
4. 每步跑：py_compile → 全量 pytest → check_giant_functions。

## 四、第三批（收尾段 L1687-1848）

abort / 预算耗尽 / 正常完成三分支 + Toast 通知 + 宏序列 + done 事件 +
`_task_summary` 拼装。抽 `_finalize_task(st, ctx) -> sse_events`。
依赖 A 类状态（读多写少）+ C 类上下文——状态对象化后天然可传。

## 五、验收（方案第五节）

1. py_compile + 全量 pytest 0 failed
2. `check_giant_functions` 巨型函数数**下降**（30 → 29：`_agent_loop_core` < 100 行）
3. 每个新函数 < 100 行
4. 新函数有行为锁（改回旧写法必红）
5. `git show --stat` 只动 agent/loop.py + 测试
