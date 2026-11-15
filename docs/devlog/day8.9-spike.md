# Day 8.9 · 补 Day 3 技术 spike（2026-11-15）

> `day7.5.md` 遗留清单第 3 条。结构化输出要到 Day 14 才用，RAGAS 要到 Day 23，LangGraph 要到 Day 11——都在 Day 9 之后，但不确定性越晚暴露代价越大，所以趁现在花半天验证。
> 详细结论、版本、踩坑见 `docs/adr/0001-技术选型验证.md`；这里只记过程。

## 完成

新增依赖 `ragas`（`langgraph` 本来就是 `langchain` 的间接依赖）。五个独立可重跑的脚本，结果落 `experiments/results/`：

| 脚本 | 验证什么 | 结果 |
|---|---|---|
| `spike_structured_output.py` | DeepSeek 结构化输出：默认方法 / `function_calling` / `json_mode`，各 20 个不同输入 × 2 个 schema | 默认方法 **0/6 全部 400**；另两种都 40/40 |
| `spike_ragas.py` | ragas 0.4.4 接 DeepSeek，3 条样本验证分数方向 | 一次跑通（`mode=TOOLS strictness=3`），无需降级 |
| `spike_langgraph.py` | 两节点 + 条件边、reducer、无 checkpointer、异常传出 | 10/10 |
| `spike_cache.py` | 缓存对结构化输出是否生效且不串 | 1136ms → 16ms，换 prompt / 换方法都不串 |
| `spike_embedding.py` | 嵌入维度、归一化、相似度量级 | 512 维、已归一化；**同义与相近但不同的相似度严重重叠** |

## 三个值得记住的发现

**1. 默认的结构化输出方法在 DeepSeek 上直接 400。** LangChain 默认 `json_schema`，DeepSeek 报 `response_format type is unavailable`。不显式指定 `method`，Day 14 第一次调用就会失败。→ 统一用 `method="function_calling"`。

**2. Day 12 的聚类阈值方案要改。** 同义问法相似度 0.570–0.888，「相近但不同」0.723–0.892，**范围重叠**，不存在一个阈值能把前者并起来、后者分开。计划里「0.75–0.95 扫阈值、F1 ≥ 0.85」大概率达不到，且扫描下限 0.75 已经排除了一半同义问法。→ 建议直接做两阶段：向量 < 0.5 视为不同（无关最高 0.411），≥ 0.5 再交给 LLM 结构化判重。样本只有 11 对，量级可信、数字不可信，Day 12 用 40 对标注数据再定。

**3. 评审清单第 7 条（每次请求重新加载嵌入模型）的代价有数了。** ~~冷加载 48 秒，等于每次请求 48 秒~~ **（更正：这是一次性的冷启动成本，不是每请求成本。同一进程里第一次 38–48 秒，之后每次 0.7–4.4 秒，详见 ADR 0001 的更正说明。）** 旧代码的真实代价是首个请求卡 40+ 秒、之后每个请求白多花 1–4 秒。已在 `day8.10-qa-page.md` 修复。

## 过程中的问题

- **`uv add ragas` 悄悄把 `openai` 从 3.50.0 降到 3.3.0**（`jiter`、`rich` 同降）。加完立刻对比了 LangChain 相关包版本（没变）、跑了测试（183 通过），并且所有 spike 都是在降级后的版本上跑的，所以「降级后真实调用正常」是实测的，不是推断
- **ragas 0.4 的接口和旧文档完全不同**：`ragas.metrics` 顶层只剩基类，指标在 `ragas.metrics.collections`；`AnswerRelevancy` 明确拒绝旧式 LangChain 包装器。我没有凭旧文档猜，先用 `inspect` 把签名和 docstring 读出来再写脚本
- 结构化输出 spike 必须**关掉缓存**：否则 20 个相同输入全命中缓存，成功率虚高。这里用 20 个互不相同的输入，并显式 `settings.llm_cache_enabled = False`

## 验收结果

```
ruff: All checks passed     pytest: 183 passed（spike 脚本不进 pytest，需要联网，单独跑）
```

计划里 Day 3 的验收是「7 项全部有运行记录；结构化输出成功率 ≥ 95%」——本次：结构化输出 100%（40/40），RAGAS / LangGraph / 缓存 / 嵌入均有运行记录，Chroma 余弦距离 Day 6 已验证，DeepSeek 普通调用早已在用。

## 局限

- 结构化输出每个 schema 只有 20 个输入，结论是「20/20」，不是「100% 可靠」
- 冲突判断的 20 对是我写的简单样例，**不能**当作预审在真实纠正上的表现（要等 Day 24 的留存集）
- RAGAS 只测了 3 条样本、没测重复运行的稳定性；Day 23 不要对分数设硬阈值

## 决策

- ★ 结构化输出一律 `method="function_calling"`，永远不用默认方法
- ★ RAGAS 按计划使用，不降级为自写评判
- ★ Day 12 聚类改成「向量粗筛 + LLM 判重」两阶段（待 Day 12 用标注数据验证）

## 仍未处理

- 第 7 条：每次请求重建 `RAGEngine`；`upload_document` 是 `async def` 却做同步重活 → **已处理，见 `day8.10-qa-page.md`**
- 第 10 条：设计文档 §6.2、embedding 选型未同步，需补 ADR
- Day 8 的 Streamlit 问答页 → **已处理，见 `day8.10-qa-page.md`**

## 知识点

- **`with_structured_output` 的默认方法取决于 LangChain 版本，而不是模型**：换了模型或升级库，行为可能悄悄变，所以要显式指定并有测试 / spike 兜底
- **「不同相似度分布重叠」说明纯向量阈值不是正确工具**：嵌入模型衡量的是「话题相近」，不是「问的是不是同一件事」；后者需要读懂语义的模型来判
- **加依赖前后对比关键包版本**：传递依赖的版本约束会悄悄降级你已经在用的包
