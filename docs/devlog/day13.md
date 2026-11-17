# Day 13 · 缺口接口与页面（M2 收尾）（2026-11-17）

## 完成

- `app/api/gaps.py`：`GET /api/gaps`（按簇聚合 + 分页）+ `POST /api/gaps/{cluster_id}/resolve`（人工关闭）。
  - count = `COUNT(*) GROUP BY cluster_id`，**不读 count 列**（那一列恒 1）
  - 代表问题 = 簇内 `created_at` 最小（同时间按 id），不是最新
  - reason 分布 = `{"none": n, "partial": m}` 字典
  - 默认只出 open，`status` 参数预留 resolved
  - 排序稳定：`count DESC → created_at ASC → cluster_id ASC`
- `main.py` 注册 gaps 路由。
- `ui/client.py`：`get_gaps()` / `resolve_gap()`（只走 HTTP）。
- `ui/view.py`：`reason_distribution_label()` / `gap_status_label()`。
- `ui/pages/2_知识缺口.py`：按 count 降序展示簇、reason 分布、状态，支持「标记已解决」。
- `tests/test_api_gaps.py`（9）、`tests/test_ui_gaps_page.py`（6）、`scripts/check_gaps_api.py`（验收）。

## 验收结果

- `uv run pytest -q`：**313 passed**（新增 15）
- `uv run ruff check .`：clean
- `uv run python scripts/check_gaps_api.py`（20 问题跑图 1 → GET /api/gaps）：**8 簇全对齐，count/代表问题正确** ✓

## 遇到的问题与解决

- 问题：验收脚本首跑返回 20 个簇（未合并），查 dedup_evidence 全是 `dedup_failed`。
- 原因：**DeepSeek 余额不足（402 Insufficient Balance）**——LLM 判重抛异常，走 Day 12 的失败降级分支（当新簇 + dedup_failed）。不是代码 bug，反而验证了降级逻辑正常工作。
- 解决：验收脚本改用「黄金判重」（按 gold 簇返回 same/不同，不调真实 LLM）。LLM 判重效果 Day 12 已用真实调用验证（40 对 F1=0.974、20 簇 F1=1.0），本脚本要验的是「图 1 写入 → API 聚合」链路，避开 LLM 余额波动。

- 问题：验收脚本首跑「代表问题 count=None」。
- 原因：数据库存的 question 是规范化后（去问号）的，gold 里是原始带问号，直接字符串比较匹配不上。
- 解决：对齐时两边都 `normalize_question`。

## 决策

- ★ 代表问题选**最早**而非最新：最新常是口语化问法，难读，且 Day 26 拿代表问题重问更稳。
- reason 分布是字典（不取第一条）：同一簇不同问法检索结果可能不同（none vs partial）。
- 排序必须有稳定次级键（count DESC → created_at ASC → cluster_id ASC），否则同 count 顺序不定、页面刷新会跳。
- 缺口页只给必要字段，**不透传 dedup_evidence**（LLM 理由原文太长，给 Day 19 trace 用）。

## 明天第一件事

- Day 14 用户纠正接口 + 候选提取（`POST /api/ask/{record_id}/correct` → 结构化候选，source=correction）。
- ⚠️ **DeepSeek 余额已耗尽，Day 14 起全部需要 LLM，先充值再开工。**

## 收尾待办

- 打 tag `m2-gaps`
- git commit
