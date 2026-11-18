# Day 15 · 候选与已有知识比对（2026-11-18）

> 目标：判断一条候选知识相对**已验证经验**是 `new` / `update` / `conflict`，填上 Day 14 特意留空的
> `relation` 与 `target_experience_id`。本日只做**纯比对逻辑**，不写库、不接线（接线是 Day 17 图 2）。

---

## 1. 产出清单

| 文件 | 说明 |
|---|---|
| `app/experiences/compare.py` | 比对逻辑：`experience_text` / `ContentVerdict` / `derive_relation` / `compare_against` / `compare_candidate` / `fetch_verified` / `COMPARE_VERSION` |
| `tests/test_compare.py` | 19 个用例（假嵌入 + 假 LLM，完全离线） |
| `scripts/check_compare.py` | 15 组样本，真实 LLM，`--repeat N`，输出混淆矩阵 |
| `app/config.py` | 新增 `compare_tau_low=0.5`、`compare_candidate_k=3` |
| `docs/devlog/day15.md` | 本文件 |

`correct.py` **没有改**：接线会多一次 LLM 调用、纠正接口延迟翻倍，留给 Day 17。

---

## 2. 三种关系的定义（写死，评审第 1 条）

| 关系 | 定义 | 后续处理（§4.5） |
|---|---|---|
| `new` | 主体、属性、适用条件**任一不同**，或根本不相关 | 新增一条经验 |
| `update` | **同一事项**，新候选与旧经验**不矛盾**（完全重复，或补充、细化） | 更新经验条目，旧条目置 Deprecated |
| `conflict` | **同一事项**，事实**互相矛盾**（数值、期限、审批层级、条件不同） | 人工裁决后保留其一 |

**为什么「内容完全一致」也算 update 而不是跳过**：文本上分不清「制度改了」和「有人说错了」，
也没有必要为「完全重复」单开一条关系。统一按「替换旧条目」处理，代价小、语义简单。

**为什么数值不同一律 conflict**：同上——分不清是政策更新还是用户说错，交人工裁决。
这是 Day 15 能做到的上限。

---

## 3. 关键设计决策

### 3.1 LLM 只回答事实问题，relation 由代码推导（评审第 3 条）

```python
class ContentVerdict(BaseModel):
    same_item: bool                                  # 主体/属性/适用条件是否一致
    content_relation: Literal["一致或补充", "矛盾"]   # 仅 same_item=true 时有意义
    reason: str

def derive_relation(verdict) -> str:
    if not verdict.same_item:            return "new"
    if verdict.content_relation == "矛盾": return "conflict"
    return "update"
```

好处：映射是纯函数、可单测、可复现。直接让模型输出 `update`/`conflict` 这类带业务语义的标签，
稳定性差且无法验证内部一致性。

调用仍用 `with_structured_output(..., method="function_calling")`（DeepSeek 默认 `json_schema` 400）。

### 3.2 scope 必须进比对文本（评审第 2 条）

```python
def experience_text(title, scope, content) -> str:
    return f"标题：{title}\n适用范围：{scope}\n内容：{content}"
```

只比 `content` 会让「本科实习 150」与「硕士实习 200」判成**矛盾**——实际是不同适用对象，
应为 **new**。实测：N2 相似度 **0.9729**，模型靠 scope 正确判成 `same_item=false`。

这个函数也是 **Day 26 回灌时生成经验向量的唯一入口**，两边必须用同一份文本，否则
「比对时算的向量」和「回灌后存的向量」不是同一个东西。

### 3.3 独立阈值，不复用 `dedup_tau_low`（评审第 4 条）

| 配置 | 值 | 理由 |
|---|---|---|
| `compare_tau_low` | **0.5** | Day 12 的 0.65 是「问题对问题」在 40 对上定的；这里比的是「陈述句对陈述句」，分布不同。**宁可偏低**：漏掉相关经验 → 误判 new → 冲突被放过，这是最坏的错；多送几条给 LLM 只是少量调用 |
| `compare_candidate_k` | **3** | 送 LLM 的候选上限 |

实测佐证：N3（远程补贴 vs 出差餐饮）相似度只有 **0.6532**，若沿用 0.65 会**擦边被排除**；
0.5 下正常送进 LLM 并判成 new。

### 3.4 聚合规则：冲突优先，且「命中不停」（评审第 4 条）

与 Day 12 缺口去重**相反**：那边命中即停，这边**全部判完再聚合**。

```python
_PRIORITY = {"new": 0, "update": 1, "conflict": 2}
key = (_PRIORITY[relation], similarity)   # 取最大
```

- `conflict > update > new`：冲突必须优先暴露给人工
- 同优先级取相似度最高者作 `target_experience_id`
- 实测 C5（带干扰项：一条 conflict + 一条不相关的 new）正确取到 conflict 那条，且 2 条都送判

### 3.5 失败不猜 new（评审第 5 条）

嵌入或 LLM 抛异常 → `relation=None` + `compare_failed=True`，**不返回 new**。
原因：默认 new 会让 conflict 判断退化成「总是 new」，Day 14 评审包 §1 已警告过。
候选本身照常保存（那是用户的纠正，不能因比对失败而丢）；Day 17/25 把 `relation=None` 当「待人工判断」。

### 3.6 只比 verified，内存版检索（评审第 6/7 条）

- 只取同一 `kb_id` 下 `status='verified'` 的经验（候选 / 驳回 / 过时不参与）——`fetch_verified()`
- 从 SQLite 现算相似度，不查经验集合：符合「SQLite 是唯一事实源」，且经验集合 Day 26 才有数据
- 嵌入用 `get_vector_store().embeddings`（共享实例），**不调 `get_embeddings()`**（每次都重新加载模型）
- 容器为空时**直接判 new，不加载嵌入模型**（冷加载 40–50 秒），有测试锁住

---

## 4. 返回结构（Day 17 往 evidence 里写）

```python
{
  "relation": "new" | "update" | "conflict" | None,
  "target_experience_id": str | None,   # new / 失败时为 None
  "similarity": float | None,
  "reason": str,
  "compare_version": "compare-v1:xxxxxxxx",
  "compare_failed": bool,
  "matches": [                          # 每条被 LLM 判过的候选（留痕，Day 19 trace 用）
    {"experience_id", "similarity", "relation", "same_item", "content_relation", "reason"}
  ],
}
```

---

## 5. 验收结果

### 5.1 单测

```
uv run pytest -q tests/test_compare.py   → 19 passed
uv run ruff check .                      → All checks passed!
```

覆盖：映射三分支 + `same_item=false` 时忽略 `content_relation`、`experience_text` 带 scope、
粗筛低于阈值不调 LLM、`function_calling` 锁定、三种结果与 target 取值、冲突优先级、
同级取高相似度、`k` 限制调用次数、嵌入失败 / LLM 失败 → `None + compare_failed`、
`fetch_verified` 只返回本库 verified。

### 5.2 15 组样本（`--repeat 3`，真实 LLM）

```
样本 15 组 × 每条 3 次（缓存已关）  compare_tau_low=0.5  k=3

混淆矩阵（期望 → 实际，首次运行）
期望\实际            new   update   conflict    None
new                    5        0          0       0
update                 0        5          0       0
conflict               0        0          5       0

总计：45/45 次正确（100%；标准：每条 3/3 全过）
不稳定样本：无
```

**难样本的实际判据**（确认不是碰巧）：

| 样本 | 相似度 | 实际 | LLM 理由 |
|---|---|---|---|
| N1 员工级 vs 总监级住宿 | 0.8704 | new | 「适用对象不同（总监级 vs 员工级），主体不一致」 |
| N2 本科 vs 硕士实习补贴 | **0.9729** | new | 「适用对象不同，属不同条款，不构成同一事实的比较」 |
| N3 远程补贴 vs 出差餐饮 | 0.6532 | new | 「属不同条款，主体与属性均不同」 |
| N4 周末 vs 法定假日加班 | — | new | 不同条款 |
| C5 差旅审批（带干扰项） | 0.9908 | conflict | 「适用金额区间完全一致，但审批层级不同」 |

### 5.3 结论的适用范围（重要）

- **15/15 是冒烟测试，不是指标**；样本由我设计，偏向「可判」，100% 不代表线上准确率
- 15 条全部能判对，说明**映射逻辑与 scope 设计是通的**，但样本量太小
- 真正的指标要等 Day 21 的标注数据集（按 kp_id 划分调参 / 留存）
- 一个未覆盖的风险：**用户纠正本身是错的**（Day 21 的「错误纠正」），此时 conflict 判对了也不能直接采信——这正是自动预审（Day 22–24）要解决的

---

## 6. 与设计文档 / 计划的对应

| 文档要求 | 实现 |
|---|---|
| §4.3 候选 embedding → 与 Verified 比对 → new/update/conflict | ✅ |
| §4.3 相似度 ≥ τ_low 后再用 LLM 区分 update / conflict | ✅ `compare_tau_low=0.5` |
| 计划 Day 15「15 组样本，至少 12 组判断正确」 | ✅ 15/15（3 次重复） |
| 计划 Day 15 降级方案「update/conflict 分不开 → 只分 new 与『相关』」 | 未触发，不实施 |
| §4.3 `relation` 由比对步骤填写 | ✅ 本日产出 relation；Day 17 写入库 |

---

## 7. 明天第一件事

- Day 16：生命周期状态机服务（`transition()` + `status_changes`），迁移白名单
  `candidate → verified/rejected`、`verified → deprecated`，同一事务里更新状态并留痕。

## 8. 未做 / 已知限制

| 项 | 说明 |
|---|---|
| 不写库 | 有意：接线是 Day 17 图 2；现在接进 `correct.py` 会让纠正接口多一次 LLM 调用 |
| 不做经验集合检索 | 经验集合 Day 26 才有数据；当前从 SQLite 现算 |
| 15 条不足以调阈值 | `compare_tau_low=0.5` 是按「宁可偏低」+ N3 的 0.6532 定的，未做扫描 |
| 未测「候选本身错误」 | 属 Day 21–24（错误纠正 + 自动预审）范围 |
