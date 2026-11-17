# Day 14 · 用户纠正接口与候选提取（2026-11-17）

## 完成

- `app/experiences/extract.py`：`CorrectionCandidate`（title/content/scope/evidence）+ 防编造 prompt + `extract_candidate()`（`with_structured_output(method="function_calling")`）+ `extract_version`。
- `app/api/correct.py`：`POST /api/ask/{record_id}/correct` → 候选知识（source=correction）。
  - related_chunks 取 `retrieved`（全部 top-k），**不取 citations**
  - gap_id 按 `qa_record_id == 本条` 查（0 或 1 条）；full 回答被纠正时 gap_id=None，不拒绝
  - 幂等：同一条 qa_record 已有 correction 候选 → 返回第一次的（created=False）
  - 失败不留半条：LLM 提取失败 → 整条不写、返回 500
  - relation 不在本日填（Day 15 比对后才定）
- `Experience` 加 `qa_record_id` 字段 + 迁移 `e14f0a1b2c3d`（幂等基础）。
- `/api/ask` 响应补 `record_id`（纠正接口要用；原设计文档漏了）。
- `ui/client.py` 加 `submit_correction()`；`ui/pages/1_问答.py` 接线「答错了」按钮（弹输入框 → 提交 → 显示「已提交，待审核」）。

## 验收结果

- `uv run pytest -q`：**321 passed**（新增 `test_correct.py` 7 个 + `test_ui_qa_page.py` 补提交流程）
- `uv run ruff check .`：clean
- `uv run python scripts/check_correct.py`（10 条样本：5 条 heldout 真实条款 + 5 条陷阱）：

```
10 条 content 全部无编造：
- 5 条正确纠正：准确、不多不少
- 5 条陷阱：没补「经理级」「硕士」「每月上限」「法定假日」「现金补偿门槛」
scope 也精确（如「一线城市员工级」「本科实习生」，而非一律「全员」）
```

## 决策

- ★ **related_chunks 取 retrieved 不取 citations**：citations 只含答案实际引用的 1–3 条，用户纠正的常是没被引用的那条；Day 29 过时判断靠它命中，取少了会漏。
- **relation 不在 Day 14 填**：那是 Day 15 比对后的结论，这里猜 new 会让 conflict 判断退化成「总是 new」。
- **gap_id 允许 null**：用户可能纠正一个被判 full 的回答（系统自以为对，实际错），此时无缺口记录，是合法的。
- **幂等 + 失败不留半条**：同 qa_record 重复纠正返回第一次结果；LLM 失败整条不写，避免污染审核台。
- **extract_version**：提取结果打版本（存 evidence），Day 21 造数据集时能区分哪版 prompt 产的候选。

## 明天第一件事

- Day 15 候选与已有知识比对：候选 embedding → 与 Verified 经验比对 → new / update / conflict（relation 在此填）。

## 收尾待办

- git commit（`day14: 用户纠正接口与候选提取`）
