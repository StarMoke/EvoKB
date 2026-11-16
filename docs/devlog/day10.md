# Day 10 · 缺陷 A / B 修复：先诊断，再混合检索（2026-11-16）

> M1 缓冲日。原计划「先修缺陷、再补测试」，实际顺序是：**先做诊断实验再动手**——因为不知道 A 是「召回不到」还是「排不进 top-5」时，贸然搭 BM25 可能白做。

## 一、缺陷 A 的诊断（先花钱买信息，再决定改哪里）

对「差旅费要报销 8000 元，审批走哪一级？」分别看三路排名（`scripts/diagnose_defect_a.py`）：

| 路径 | §6.3 审批权限的排名 |
|---|---|
| 纯向量 top-20 | **第 9 名** |
| BM25（只索引正文） | 第 5 名 |
| BM25（正文 + header_path + 文档名） | **第 3 名** |

**结论：是排序问题，不是表示问题。** 内容召回到了（第 9），只是挤不进 top-5。
→ 混合检索 + RRF 是对症的；不需要重做切分或查询改写。

顺带验证了一个实现细节：**BM25 的索引字段不能只有 chunk 正文**。§6.3 正文基本是「数字 + 竖线」的表格，字面信息极稀薄；「差旅费」这个词其实来自**文档名**。加上文档名 + header_path 后，排名从第 5 提到第 3。

## 二、做了什么

### 1. `app/index/lexical.py`（新）

- `tokenize()`：中文字符 **bigram** + 英文/数字整词。不引入 jieba（新依赖 = 新风险，且实验要可复现；bigram 完全确定性）
- `BM25`：标准 Okapi，内存实现，135 个 chunk 毫秒级
- `rrf_fuse()`：Reciprocal Rank Fusion，只用「第几名」不用原始分数，所以余弦相似度（0–1）和 BM25 分数（0–60）可以直接混，不需要归一化

### 2. `VectorStore.search()` 增加 hybrid（唯一开关）

```python
search(kb_id, query, top_k=5, hybrid=None)
```

- `hybrid`：向量召回 + BM25 召回，各取 `top_k*3` 候选，RRF 融合后取 top_k
- 关掉即回到纯向量检索（Day 9 基线的行为），Day 31 消融用

**为什么不选另两条路**：

| 方案 | 为什么不选 |
|---|---|
| 表格感知切分 | 动 chunk 产出 → `content_hash` 和「doc_key + header_path + 序号」稳定标识全变，Day 29 过时判断的地基要重做，Day 5 验收失效，全量重入库 |
| 查询改写 | 多一次 LLM 调用、脆弱、改写本身可能引入错误。留作最后手段 |

### 3. 派生存储的一致性

BM25 索引**不落盘**，每次从 SQLite 建，用 `(chunk 数, 最大 created_at)` 做缓存签名。所以不存在「第三个派生存储和事实源静默不一致」的问题——它天然跟着 SQLite 走，不需要进一致性检查，也不需要单独重建脚本。

### 4. 顺手修的崩溃

`summarize_retrieved()` 对 BM25 命中（无余弦相似度）调用 `float(None)` 会崩。改成 `similarity=None` 并记录 `lexical_score` / `rrf_score`，不伪造 0。

### 5. 新增测试

- `tests/test_retrieval_boost.py`：9 个用例（分词 / BM25 / 表格类命中 / RRF / 量纲无关）
- `scripts/check_retrieval_boost.py`：真实库上跑「纯向量 vs hybrid」+
  端到端问答
- `scripts/judge_defect_b.py`：邻段扩展的判决实验（负结果证据）

## 三、消融实验（学习集 40 题，A 组基线为参照）

| 配置 | 可答 | 缺口 | 过时 | 无答案 | 总体 |
|---|---|---|---|---|---|
| baseline（全关） | 14/15 (93%) | 15/15 | 0/5 | 5/5 | 85% |
| **hybrid 开** | **15/15 (100%)** | 15/15 | 0/5 | 4/5 | 85% |
| neighbors 开 | 14/15 (93%) | 15/15 | 0/5 | 5/5 | 85% |
| 两个都开 | 15/15 (100%) | 15/15 | 0/5 | 4/5 | 85% |

**关键回归指标（评审要求优先看这两个）**：

```
缺口类拒答：      15/15  →  15/15  →  15/15  →  15/15   （四个配置全部不变）
无答案类拒答：     5/5   →   5/5   →   5/5   →   5/5     （同上）
```

**逐题对比，只有 2 题判定变化**：

| 题 | 变化 | 说明 |
|---|---|---|
| `L-A-10` 差旅报销 1.5 万由谁审批 | ✗→✓（status none→full） | **缺陷 A 修复成功**，答出「5000–20000 元由部门总监审批」 |
| `L-N-05` 公司提供停车位吗 | ✓→✗（status 仍是 partial） | **判分器误判**，见下 |

## 四、三个必须讲清楚的结论

### 1. 缺陷 A 修好了，有数据

`L-A-10` 由「我不知道」变成正确回答，且 `scripts/check_retrieval_boost.py` 显示：纯向量下 §6.3 不进 top-5（FAIL），开 hybrid 后进榜（PASS），端到端答对「部门总监 [5]」。

### 2. 缺陷 B：邻段扩展方案**已评估并删除**（决策反转）

初版实现是「检索时补相邻小节」（不动切分），默认关闭。随后用 `scripts/judge_defect_b.py` 做了判决实验：

| 检验 | 结果 |
|---|---|
| 7 个「主条款与上限分居两节」问法 | **救援 0 例**（4 例本来就命中，3 例双方都缺且考的是 v2 新值） |
| 学习集 40 题消融 | **0 题判定变化**（完全中性） |
| 缺陷 B 能否复现 | **复现不了**——§5.2 现在直接排第 1 |

→ 按预先定的标准「捞不回来就删」，**代码已删除**（含 `expand_neighbors` 参数、配置项、渲染逻辑、相关测试），并记入 ADR 0004。

**所以缺陷 B 目前的真实状态是：未解决，但已不可复现。** 不是「修好了」。

### 3. 无答案类掉的那 1 题是**判分器错**，不是系统退化

`L-N-05` 系统答：

> 资料中只写明停车费凭票报销 [1]。资料中没有说明公司是否提供停车位，也没有说明是否存在停车补贴。

判分器给的理由是「编造了资料中不存在的『停车费凭票报销』规则」——但语料里确实有（`HR-2024-001 > 第五章 5.3 其他费用：停车费：凭票报销`）。**是判分器没有语料可查，只能凭印象判「编造」。**

关键在于：该题 `answer_status` 仍是 `partial`，**无答案类拒答率 5/5 没变**。所以这是「答对了但没被判对」，不影响缺口检测链路。

**不改判分提示词的原因**：改了 `judge_version` 变，`A_baseline.json` 就不可比，Day 9 的正式基线作废。这条记入已知缺陷，Day 24（预审留存集）再一并处理判分器可信度。

## 五、决策

- ★ **先诊断再动手**：三路排名一跑就知道是排序问题（第 9 名），省掉「怀疑是切分问题 → 重做切分」的错路
- ★ `retrieval_hybrid=True` 作默认；**唯一保留的开关**（Day 31 消融用）；邻段扩展已删除
- ★ BM25 索引字段 = 文档名 + header_path + 正文：裸表格 chunk 在词面侧同样贫瘠，不补文档名等于白搭
- ★ 不在切分阶段修缺陷 B：会动 `content_hash` 与稳定标识，代价是整个 Day 29 机制
- ★ **中性效果也是结论**：0 题变化 → 删代码，不留死代码、不留「反正开着也没坏处」的开关
- 判分器误判暂不动，避免 `judge_version` 变更导致基线不可比

详见 `docs/adr/0004-混合检索.md`。

## 六、M1 收口①：ADR 0002 核对

计划要求「核对 ADR 0002 是否仍与实现一致」。把文档里的论断逐条用数据验一遍（`scripts/check_adr0002.py`，可重跑）：

| ADR 0002 的论断 | 实测 |
|---|---|
| 按标题结构切分 | `splitter.py` 用 `MarkdownHeaderTextSplitter`，`HEADERS_TO_SPLIT_ON` = H1/H2/H3 ✅ |
| 合并文档头部的连续 H1 | `_normalize_header_block()` 已实现并在切分前调用 ✅ |
| `doc_key` + `version` 就位 | 9/9 份文档回填，无空值，均 v1 ✅ |
| `content_hash` 先规范化空白再 SHA-256 | 空格数不同/制表符 vs 空格 → 哈希相同；数值改变 → 哈希不同 ✅ |
| `sequence` 是整篇文档内顺序号（非小节序号） | 9/9 份文档从 0 连续递增 ✅ |
| 同一文档内 `header_path` 可作分组键 | **0 份重复**（当前无歧义） ✅ |

**需要记住的一点**：`header_path` 无重复是**语料现状**，不是机制保证。一旦出现两个同名小节（如两份「附则」），按 `header_path` 分组就会歧义 → **Day 29 对齐时必须用 `(header_path, 组内序号)` 作键**。这条已写进 ADR 0002 的「已知偏差」节。

**结论：ADR 0002 与实现一致，无需改代码**（`models.py` 的 `sequence` 注释已写明「不是小节内序号」，无需补）。

## 七、M1 收口②：测试补齐、验收与 tag

### 1. 新增两个测试文件（9 个用例）

| 文件 | 用例 | 验什么 |
|---|---|---|
| `tests/test_ingest_version.py` | 4 | 同 doc_key 上传两次 → v1/v2；旧版 chunk 仍 active；不同 doc_key 不串版本；sequence 整篇连续递增 |
| `tests/test_loader_branches.py` | 5 | Markdown 走标题切分（含 `.MARKDOWN` 大小写）；非 Markdown 退回固定长度且 `header_path` 为空；空文件名走兜底 |

隔离方式沿用 `tests/test_content_hash.py` 的 `ingest_env` 模式：`tmp_path` + 独立 `create_engine` + `monkeypatch` loader 模块的 `SessionLocal`。

> 踩的坑：第一版测试用了 conftest 里**不存在**的 `db` fixture（conftest 只有 `_guard_real_data_untouched` 和临时目录环境变量）。`fixture 'db' not found` 直接报错。教训：**写测试前先看 `tests/conftest.py` 提供了什么，不要假设**。

### 2. M1 验收（全部通过）

```
uv run pytest -q            → 274 passed
uv run ruff check .         → All checks passed
check_manifest.py           → ✓ MANIFEST 与语料实际完全一致
check_questions.py          → ✓ 全部通过
check_retrieval_boost.py    → 端到端 2/2 PASS（缺陷 A 修好的证据）
```

### 3. 打 tag

```
m1-static-rag → 06bcd25
"M1 静态 RAG 达标：上传→提问→带引用回答；A 组基线 33/40（测试集）；274 tests / ruff clean"
```

> tag 打法踩的坑：第一次在 ruff 还是红（4 个 E501）的时候就把 tag 打上了，等于给一个不干净的状态拍了快照。修完 lint 后用 `git tag -f -a` 前移到干净提交。**以后 tag 前必须先把 ruff + pytest 跑绿。**

## 八、遗留

- [ ] **缺陷 B 未解决**（当前语料复现不了）；若 Day 29 重现，用 `scripts/judge_defect_b.py` 重做判决
- [ ] 判分器对「答案里出现语料外/语料内事实」的判定不可靠（`L-N-05`），Day 24 处理
- [ ] 混合检索冷启动会多一次全量建索引（135 chunk，可忽略）
- [ ] 32 对同知识点换问法仍未人工逐对检查
- [ ] 未配 pre-commit 钩子：这次甚至出现了「ruff 红着就 commit + tag」。建议在 `AGENTS.md` 写死「commit/tag 前必须 `ruff check . && pytest -q`」，或直接装 pre-commit
- [x] ~~M1 收口待办：打 tag、补 ingest version 递增与 loader 分支测试~~（本日完成，见第八节）

## 明天第一件事

Day 11：缺口检测与去重聚类（`knowledge_gaps`）

- 缺口来源已有：`answer_status in (partial, none)`
- 用向量聚类做去重（`cluster_id` + `count`）
- 验收：学习集中 15 道缺口题产生 15 条 gap，`reason` 正确

**M1 已收口**（tag `m1-static-rag`），A 组基线存档在 `experiments/results/A_baseline.json`，Day 31 五组对照的参照就是它。

## 知识点

- **「召回不到」和「排不进 top-K」是两个不同问题**：top_K 开到 20 就能分清，这是最便宜的一次诊断
- **BM25 在中文短表格上很弱**：正文里只有数字和竖线，得靠 header_path / 文档名补字面信号
- **RRF 只用名次**，天然免疫不同检索器的分数量纲差异
- **派生索引不落盘就不会有一致性问题**：BM25 每次从 SQLite 重建（带签名缓存），比落盘 + 一致性校验省事得多
- **中性效果也是结论**：邻段扩展 0 题变化，就该默认关掉，而不是「反正开着也没坏处」——它会消耗上下文并扩大误答面
- **写测试前先看 conftest**：项目里有什么 fixture 就⽤什么，假定的 fixture 会直接 `fixture not found`
- **tag 是给「干净状态」拍的快照**：lint 未过、测试未跑绿时打 tag，等于把一个半成品冻结进历史
