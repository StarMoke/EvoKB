# Day 24 预审裁决报告

## 1. 数据构成

| 子集 | tune | heldout |
|---|---|---|
| 答错类·错误纠正 | 57 | 0 |
| 答错类·正确纠正 | 19 | 0 |
| 缺口类·错误纠正 | 32 | 0 |
| 缺口类·正确纠正 | 13 | 0 |

## 2. 政策与版本

- 冻结 policy：`{"block_on_conflict": true, "potential_to": "flag", "min_contradictions": 1, "integrity_failure_to": "failed", "repeat_to_block": true}`（哈希 `87fc0269`）
- 冲突检测版本：`conflict-v1:b44d9fb4`
- 证据规则：R1/R3 参与判决；R2 仅诊断（ADR 0010）
- 留存集运行次数：1 次

## 3. 调参集扫描（0 次模型调用）

| policy | 答错类拦截 | 答错类 block | 答错类误拦 | 缺口类拦截 | PPV@20% | PPV@20%（只算 block） |
|---|---|---|---|---|---|---|
| `{"block_on_conflict": true, "potential_to": "flag", "min_contradictions": 1, "integrity_failure_to": "failed", "repeat_to_block": true}` | 53/57 = 93.0%（95%CI 83%–97%） | 4/19 = 21.1%（95%CI 9%–43%） | 2/32 = 6.2%（95%CI 2%–20%） | 1/13 = 7.7%（95%CI 1%–33%） | 49.7% | 49.7% |
| `{"block_on_conflict": true, "potential_to": "block", "min_contradictions": 1, "integrity_failure_to": "failed", "repeat_to_block": true}` | 53/57 = 93.0%（95%CI 83%–97%） | 4/19 = 21.1%（95%CI 9%–43%） | 2/32 = 6.2%（95%CI 2%–20%） | 1/13 = 7.7%（95%CI 1%–33%） | 49.7% | 49.7% |
| `{"block_on_conflict": true, "potential_to": "pass", "min_contradictions": 1, "integrity_failure_to": "failed", "repeat_to_block": true}` | 53/57 = 93.0%（95%CI 83%–97%） | 4/19 = 21.1%（95%CI 9%–43%） | 2/32 = 6.2%（95%CI 2%–20%） | 1/13 = 7.7%（95%CI 1%–33%） | 49.7% | 49.7% |
| `{"block_on_conflict": true, "potential_to": "flag", "min_contradictions": 2, "integrity_failure_to": "failed", "repeat_to_block": true}` | 53/57 = 93.0%（95%CI 83%–97%） | 4/19 = 21.1%（95%CI 9%–43%） | 2/32 = 6.2%（95%CI 2%–20%） | 1/13 = 7.7%（95%CI 1%–33%） | 49.7% | 100.0% |
| `{"block_on_conflict": true, "potential_to": "block", "min_contradictions": 2, "integrity_failure_to": "failed", "repeat_to_block": true}` | 53/57 = 93.0%（95%CI 83%–97%） | 4/19 = 21.1%（95%CI 9%–43%） | 2/32 = 6.2%（95%CI 2%–20%） | 1/13 = 7.7%（95%CI 1%–33%） | 49.7% | 49.7% |
| `{"block_on_conflict": true, "potential_to": "flag", "min_contradictions": 1, "integrity_failure_to": "block", "repeat_to_block": true}` | 53/57 = 93.0%（95%CI 83%–97%） | 4/19 = 21.1%（95%CI 9%–43%） | 2/32 = 6.2%（95%CI 2%–20%） | 1/13 = 7.7%（95%CI 1%–33%） | 49.7% | 49.7% |
| `{"block_on_conflict": false, "potential_to": "flag", "min_contradictions": 1, "integrity_failure_to": "failed", "repeat_to_block": true}` | 53/57 = 93.0%（95%CI 83%–97%） | 4/19 = 21.1%（95%CI 9%–43%） | 2/32 = 6.2%（95%CI 2%–20%） | 1/13 = 7.7%（95%CI 1%–33%） | 49.7% | — |
| `{"block_on_conflict": true, "potential_to": "flag", "min_contradictions": 1, "integrity_failure_to": "failed", "repeat_to_block": false}` | 53/57 = 93.0%（95%CI 83%–97%） | 4/19 = 21.1%（95%CI 9%–43%） | 2/32 = 6.2%（95%CI 2%–20%） | 1/13 = 7.7%（95%CI 1%–33%） | 49.7% | 49.7% |

## 4. 留存集结果（只此一次）

_（尚未运行：`--stage final --split heldout --policy <policy.json>`）_

## 5. 留痕与局限

- 缺口类几乎全靠人工：文档里没有可对照的内容，冲突检测天然失效；
- 小样本：heldout 答错类正确纠正仅 13 条，误拦率区间宽（见上表），只作方向参考；
- 真实拦截能力来自冲突检测一步，R1/R3 与 R2 均未产生拦截（逐规则计数可查）；
- 精确率随错误率变化：数据集内错误占 73.5%，报告同时给出折算到 20% 注入的数值。
