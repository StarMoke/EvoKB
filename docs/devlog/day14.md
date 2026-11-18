# Day 14 · 用户纠正接口与候选提取（2026-11-17）

> **本文是「评审包」**：读完这一份就能定位 Day 14 的实现细节与已知不足，**不需要再读代码**。
> 需要核对的原文位置在每节都标了文件名；行数按提交时统计。
> 提交：`2d62bdc day14: 用户纠正接口与候选提取`

---

## 1. 目标与结论

**目标**：用户点「答错了」并给出正确说法 → 提取成一条结构化「候选知识」写入 `experiences`（`status=candidate`, `source=correction`）。**候选只来自可信来源，LLM 无权凭空生成**。

**结论**：

- 功能完成，12 条纠正样本验收通过（`--repeat 3` 共 36 次**全过、零警告**，见 §9）
- `pytest` **356 passed**、`ruff check .` clean
- Day 14 唯一硬验收标准「content 不含用户输入以外的事实」**达成**
- 评审后做了一轮加固：6 个真 bug 修复 + 迁移自动化测试（见 §14）

**Day 14 刻意不做的事**：`relation`（new/update/conflict）不填 —— 那是 Day 15 比对后的结论，这里猜会让 Day 15 的 conflict 判断退化成「总是 new」。

---

## 2. 文件清单

### 新建

| 文件 | 行数 | 职责 |
|---|---|---|
| `app/experiences/extract.py` | 45 | `CorrectionCandidate` 模型 + 防编造 prompt + `extract_candidate()` + `EXTRACT_VERSION` |
| `app/experiences/__init__.py` | 0 | 包标记 |
| `app/api/correct.py` | 92 | `POST /api/ask/{record_id}/correct` 全部业务逻辑 |
| `alembic/versions/e14f0a1b2c3d_qa_record_id.py` | 22 | `experiences.qa_record_id` 列 + 索引（幂等地基） |
| `tests/test_correct.py` | 16 个接口用例（幂等/失败/422/版本/并发/索引） |
| `tests/test_extract.py` | 16 个提取模块用例（锁 `function_calling` + `ensure_extractable` 边界） |
| `tests/test_migrations.py` | 7 个迁移用例（upgrade/downgrade/部分索引语义） |
| `scripts/check_correct.py` | 12 条纠错样本验收（5 真实条款 + 5 陷阱 + 2 空内容），支持 `--repeat N` |

### 修改

| 文件 | 改动 |
|---|---|
| `app/db/models.py` | `Experience` 加 `qa_record_id`（FK → qa_records.id，可空）+ `idx_exp_qa_record` 索引 |
| `app/rag/qa.py` | `ask()` 与 `_handle_no_context()` 的返回 dict 增加 `record_id`（= `_save_qa_record()` 的返回值） |
| `app/api/qa.py` | `AskResponse` 增加必填字段 `record_id: str` |
| `app/main.py` | 注册 `correct_router` |
| `ui/client.py` | 新增 `submit_correction(record_id, correct_answer)` |
| `ui/pages/1_问答.py` | 替换「答错了」占位为：表单输入 → 提交 → 「已提交，待审核」 |
| `tests/test_api_kb_and_ask_fields.py` / `tests/test_engine_singleton.py` | 假 engine 返回值补 `record_id`（响应模型变必填） |
| `tests/test_ui_qa_page.py` | 删掉「占位按钮」用例；新增 5 个接线用例（打开表单/提交/幂等提示/422 错误/清空不残留）；假 `make_result()` 补 `record_id` |

---

## 3. 接口契约

### `POST /api/ask/{record_id}/correct`

**请求体**
```json
{ "correct_answer": "一线城市员工级住宿是 600 元" }
```

**成功响应 200**
```json
{
  "experience_id": "uuid",
  "title": "一线城市员工级住宿标准为 600 元",
  "content": "一线城市员工级住宿是 600 元。",
  "gap_id": null,
  "extract_version": "extract-v1:1a2b3c4d",
  "status": "candidate",
  "created": true
}
```

`created=false` **不是错误**，表示命中了已有候选（幂等命中），此时返回第一次提取的内容，`extract_version` 也是**当初存储的**版本（不是当前版本），`status` 是那条候选的实际状态。

**错误码**

| 码 | 触发条件 | 含义 |
|---|---|---|
| 400 | `correct_answer` 去空白后为空 | 参数错 |
| 404 | `qa_records` 里查不到 `record_id` | 目标不存在 |
| 422 | 纠正里没有可提取的明确事实（`NothingExtractable`） | **用户输入问题**，提示他写具体点 |
| 500 | LLM 超时 / 余额 / 解析失败 / 返回 None | 服务端失败，可重试 |

### `/api/ask` 响应新增字段

```json
{ "...": "...", "record_id": "uuid" }
```
**这是 Day 14 为实现纠正接口而补的**——原设计文档 §6.2 的响应里没有它，前端拿不到 record_id 就无法纠正。属于对设计文档的**偏差（补充）**。

---

## 4. 数据结构

### `CorrectionCandidate`（`extract.py`）

只有 4 个字段，**没有 relation**：

| 字段 | 类型 | 说明 |
|---|---|---|
| `title` | str | 一句话标题 |
| `content` | str | 正文，只含纠正里明确说到的事实 |
| `scope` | str（**自由文本**，非 JSON） | 适用范围，默认「全员」 |
| `evidence` | List[str] | 从纠正原文摘录的片段 |

### 写入 `experiences` 的每列实际值（`correct.py`）

| 列 | 值 | 备注 |
|---|---|---|
| `id` | uuid4 | |
| `kb_id` | 取 qa_record.kb_id | |
| `gap_id` | `gap.id if gap else None` | 按 `qa_record_id == record_id` 查，**0 或 1 条** |
| `qa_record_id` | 路径参数 `record_id` | Day 14 新增列 |
| `title` / `content` | 来自 candidate | **未做长度截断**（title 列是 String(500)） |
| `source` | 固定 `"correction"` | |
| `relation` | **`None`** | Day 15 才填 |
| `status` | 固定 `"candidate"` | |
| `scope` | candidate.scope（裸字符串） | 设计文档 §5 说 scope 是 JSON，**实际存纯文本** |
| `evidence` | `json.dumps({"extract_version": ..., "user_input": 纠正原文, "quotes": [...]})` | `user_input` 是 strip 后的原文（§4.3 要求的原始证据） |
| `related_chunks` | `json.dumps(list_of_chunk_id)` | 取 `retrieved`，不取 `citations` |
| `pre_review_status` 等 | 未写（NULL） | Day 22–25 填 |

`title` 落库前截断到 `TITLE_MAX = 500`（与列宽一致）。

---

## 5. 关键实现细节（逐条）

### 5.1 `related_chunks` 取 `retrieved` 而非 `citations`

```python
payload = json.loads(qa_record.retrieved_chunks)
related_chunk_ids = [r["chunk_id"] for r in payload.get("retrieved", []) if r.get("chunk_id")]
```

`qa_records.retrieved_chunks` 的 JSON 结构（Day 7.5 起）：
```json
{ "citations": [...], "retrieved": [{"rank":1,"chunk_id":"c1","similarity":0.71,...}], 
  "answer_status": "full", "rule_version": "status-v4:xxxxxxxx" }
```
- `citations` 只含答案**实际引用到**的 1–3 条
- `retrieved` 含**全部 top-k**（默认 5 条）

**理由**：用户纠正的往往正是「检索到了但没被引用」的片段；Day 29 的过时判断靠 `related_chunks` 命中，取少了会漏。

### 5.2 幂等（应用层查询 + 数据库部分唯一索引，双保险）

```python
ACTIVE_STATUSES = ("candidate", "verified")

def _find_active(db, record_id):
    return db.query(Experience).filter(
        Experience.qa_record_id == record_id,
        Experience.source == "correction",
        Experience.status.in_(ACTIVE_STATUSES),   # 只算「进行中」
    ).first()
```

在**调 LLM 之前**就返回，省一次调用。

- **只认 candidate / verified**：被 `rejected` 驳回、`deprecated` 过时的旧候选不占幂等位，用户可以重新纠正（否则功能被卡死）
- **数据库部分唯一索引**兜并发：
```sql
CREATE UNIQUE INDEX uq_exp_qa_record_active ON experiences (qa_record_id)
  WHERE source = 'correction' AND status IN ('candidate','verified')
```
  两个请求同时穿过 `_find_active` 时，第二条 `commit` 抛 `IntegrityError` → `rollback` → 重新查 → 返回已有的那条（`created=False`）
- 索引定义在 `models.py` 的 `__table_args__`（`sqlite_where=text(...)`），迁移里同步建

### 5.3 `gap_id` 允许为 NULL

```python
gap = db.query(KnowledgeGap).filter(KnowledgeGap.qa_record_id == record_id).first()
```
**不按 question 文本模糊匹配**（Day 12 之后同簇里有多条不同问法）。

**允许 NULL 的场景**：用户纠正了一条被判 `full` 的回答（系统自以为答对、实际答错），此时这条 qa_record 没有缺口记录 → `gap_id=None`，**接口照常返回 200，不拒绝**。

### 5.4 失败不留半条 + 422 区分「用户输入问题」与「服务端失败」

```python
try:
    candidate = extract_candidate(...)
except Exception as e:
    raise HTTPException(status_code=500, detail=f"候选提取失败：{e}") from e

try:
    ensure_extractable(candidate)          # 第二道闸门
# → 纠正里没有任何事实。
except NothingExtractable:
    raise HTTPException(status_code=422,
        detail="纠正中没有可提取的明确事实，请写明具体的数字、条件或对象") from None
# → 提取本身失败（返回 None 等）。
except ExtractionError as e:
    raise HTTPException(status_code=500, detail=f"候选提取失败：{e}") from e
```

注意异常捕获顺序：`NothingExtractable` 是 `ExtractionError` 的子类，**必须先捕子类**。

`Experience(...)` 构造与 `db.add` 都在两步都成功**之后**，所以任何一步失败数据库零写入。

### 5.4b 两道防编造闸门

| 闸门 | 位置 | 作用 |
|---|---|---|
| ① `extractable: bool` | `CorrectionCandidate` 第一个字段（必填） | 先让模型判断「有没有事实」，false 时 title/content 留空 |
| ② `ensure_extractable()` | `correct.py` 落库前 | 代码兜底：`extractable=false` / None / 正文只有「未提及」「（无可提取内容）」等占位词 → 一律拦截 |

模型返回 `extractable=True` 但正文是占位词（不听话的情况）也会被 ② 拦住。

### 5.5 防编造 prompt（`extract.py`，6 条规则 + 自检）

核心是规则 1/2/3/4：

```
1. content 里的每一个事实，都必须能在「用户纠正」的原文里找到对应表述。
2. 用户没有明确说到的金额、天数、适用范围、审批层级、对象，一律不要补、不要推断；
   拿不准就写「未提及」或留空。
3. 禁止用你自己的常识、行业惯例、上下文猜测去补全用户没说的内容。
4. 原问题、原回答里出现但用户纠正里没确认的信息，不算「用户说的」，不能进 content。
自检：写完 content 后，逐句问自己「这句话在用户纠正原文里能找到吗？」找不到就删掉。
```

调 LLM 的写法（**`method="function_calling"` 必须写**，DeepSeek 默认 `json_schema` 直接 400，ADR 0001 验证 40/40）：

```python
chain = prompt | llm.with_structured_output(CorrectionCandidate, method="function_calling")
```

### 5.6 `extract_version`

```python
EXTRACT_VERSION = f"extract-v1:{sha256(SYSTEM_PROMPT)[:8]}"
```
只哈希 prompt 本身（不含其他逻辑）。写入 `evidence.extract_version`。
**用途**：Day 15 / Day 21 都会改这个 prompt，届时能区分「哪批候选是哪版 prompt 产的」。

**幂等命中时必须返回存储的版本**，而不是当前的 `EXTRACT_VERSION`：
```python
def _stored_version(evidence_json):
    value = json.loads(evidence_json or "{}").get("extract_version")
    return value if isinstance(value, str) else ""
```
否则改了 prompt 之后，旧候选会被谎报成新版本号，追溯失效。

⚠️ `extract_version` **只在 `evidence` JSON 里，无独立列、无索引**；按版本筛选需 `json_extract`（见 §10 D-4，本轮不改）。

---

## 6. 数据库改动

```python
# app/db/models.py → Experience
qa_record_id = Column(String, ForeignKey("qa_records.id"))   # 可空；manual 来源为 NULL
__table_args__ = (..., Index("idx_exp_qa_record", "qa_record_id"))
```

迁移 `e14f0a1b2c3d_qa_record_id.py`（`down_revision = d12e0f1a2b3c`）：
- `upgrade()`：`batch_alter_table("experiences")` 加列 + 建索引
- `downgrade()`：删索引 + 删列
- 用 `batch_alter_table`（SQLite 不支持直接 ALTER，Alembic 需 recreate 表）
- 已在临时库验证 `alembic upgrade head` 成功、`PRAGMA table_info` 有该列
- **未在真实开发库 `evokb.db` 上跑**（Day 14 没跑过真实迁移）

---

## 7. 前端接线（`ui/pages/1_问答.py`，`render_turn` 内）

```python
if st.button("答错了", key=f"wrong_{idx}"):
    st.session_state.setdefault("correcting_for", {}).setdefault(idx, {"show": False})
    st.session_state["correcting_for"][idx]["show"] = True

if st.session_state.get("correcting_for", {}).get(idx, {}).get("show"):
    with st.form(key=f"correct_form_{idx}"):
        correct_answer = st.text_input("正确的说法是？", key=f"correct_input_{idx}")
        submitted = st.form_submit_button("提交纠正")
    if submitted:
        if not correct_answer.strip():
            st.warning("纠正内容不能为空")     # 前端也拦
        else:
            try:
                resp = client.submit_correction(turn["result"]["record_id"], correct_answer)
                if resp.get("created", True):
                    st.success("已提交，待审核")
                else:
                    label = {"candidate": "待审核", "verified": "已通过"}.get(
                        resp.get("status"), resp.get("status", ""))
                    st.info(f"这条回答已经有一条纠正（状态：{label}），没有重复提交")
                st.session_state["correcting_for"][idx]["show"] = False
            except ApiError as e:
                st.error(str(e))
```

- 用 `st.form` + `st.form_submit_button` 而非常规 `text_input`：常规写法每敲一个字就 rerun、输入框被清空。
- 「清空对话」时同步 `st.session_state.pop("correcting_for", None)`：面板展开状态按对话序号做 key，不清会错位到下一轮。
- `created=false` 时**不谎称已提交**，而是提示已有纠正及其状态。
- `ui/client.py` 新增：
```python
def submit_correction(self, record_id: str, correct_answer: str) -> Dict[str, Any]:
    return self._request("POST", f"/api/ask/{record_id}/correct",
                         json={"correct_answer": correct_answer})
```
- 前端只走 HTTP，**不 import 后端**（设计文档 §3.1）。

---

## 8. 测试覆盖（共 35 个用例）

### `tests/test_correct.py`（16 个）

| 用例 | 断言 |
|---|---|
| `test_empty_correction_returns_400` | 纯空白 → 400 |
| `test_unknown_record_returns_404` | 不存在的 record_id → 404 |
| `test_correction_creates_candidate_with_full_related_chunks` | retrieved 3 条 → `related_chunks == ["c1","c2","c3"]`；`relation is None`；`source=="correction"`；`status=="candidate"` |
| `test_gap_id_points_to_triggering_gap` | 有缺口时 gap_id 正确 |
| `test_correcting_full_answer_without_gap_is_allowed` | 无缺口 → 200 且 gap_id=None |
| `test_user_input_is_stored_verbatim` | `evidence.user_input` 去空白后与请求一致 |
| `test_nothing_extractable_returns_422_and_writes_nothing` | extractable=false → 422 + 库为零 |
| `test_placeholder_content_counts_as_nothing_extractable` | extractable=true 但 content="未提及" → 422 |
| `test_extraction_returning_none_returns_500` | 返回 None → 500 |
| `test_idempotent_second_correction_returns_same` | 第二次 `created=False`、同 id、库中 1 条 |
| `test_idempotent_returns_stored_version_not_current` | 返回 `extract-v1:oldoldol`（存储值），不是当前版本 |
| `test_rejected_candidate_allows_recorrection` | rejected 不占位 → created=True，库中 2 条 |
| `test_deprecated_candidate_allows_recorrection` | deprecated 同理 |
| `test_verified_candidate_blocks_duplicate` | verified 仍算进行中 → created=False，`status=verified` |
| `test_unique_index_conflict_returns_existing_row` | monkeypatch `_find_active` 首次返回 None 模拟并发 → 回滚后返回已有，库中 1 条 |
| `test_index_blocks_two_active_but_allows_manual_rows` | 直接插两条进行中 → IntegrityError；manual + NULL 不冲突 |

### `tests/test_extract.py`（16 个）

- **`method="function_calling"` 锁定**：`llm.kwargs == {"method": "function_calling"}`（DeepSeek 用默认 json_schema 会 400）
- schema 是 `CorrectionCandidate`；prompt 含问题/回答/纠正；返回值原样透传
- 版本格式 `extract-v1:[0-9a-f]{8}`、确定性、改 prompt 会变
- `ensure_extractable`：正常通过 / None 抛 `ExtractionError`（且**不是** `NothingExtractable`）/ `extractable=False` / `content` 为空或占位词 → `NothingExtractable` / 「600 元，经理级未提及」这种含真事实的**放行**
- `CorrectionCandidate(extractable=False, scope="全员")` 其余字段走默认值

### `tests/test_migrations.py`（7 个）

起子进程跑 `alembic`，`DATABASE_URL` 指向 `tmp_path`：

- `upgrade head` 后 `alembic_version == e14f0a1b2c3d`
- `experiences.qa_record_id` 列存在
- 外键指向 `qa_records(id)`
- 索引 `uq_exp_qa_record_active` 存在、`UNIQUE`、SQL 含 `WHERE` 且含 candidate/verified
- Day 12 的 `knowledge_gaps.dedup_evidence` 也在（真实库停在 c3a9，届时两条一起补）
- `downgrade d12e0f1a2b3c` 后列/外键/索引都没了，而 `dedup_evidence` 仍保留
- 索引语义：进行中插第二条 → IntegrityError；把第一条改成 rejected 后可再插

### `tests/test_ui_qa_page.py`（UI，本项目 22 个中与本日相关的 5 个）

- 点「答错了」→ 出现 `correct_input_0`
- 提交 → 后端收到 `("r-1", "…")`，页面显示「已提交」
- `created=false` → 页面显示 info（含「已通过」），**不显示** success
- 后端 422 → 页面 error 里能看到「没有可提取的明确事实」
- 清空对话后提新问题 → 旧纠正面板**不残留**

---

## 9. 验收记录（`scripts/check_correct.py`，10 条样本）

**样本来源**（评审要求写清）：前 5 条来自 MANIFEST 里 **heldout_\* 留出文档的真实条款**；中间 5 条是**陷阱**——用户只说了部分，测模型会不会补全；最后 2 条是 **empty**——纠正里没有任何事实，应判为不可提取。

**错误纠正（wrong 类）不在这里**：留给 Day 21 统一构造标注数据集（按 kp_id 6:4 划分调参/留存）。

**自动校验口径**：
- 硬门禁 1：`content` 里的数字 ⊆ 纠正里的数字（**不编造数字**）
- 硬门禁 2：`content` 不得出现该样本的 **禁词**（`forbidden_terms`）——防「补了没说的对象/条件」
- 仅警告：纠正里的数字 ⊆ `content`（**不篡改**）—— 因为模型可能合理省略或用中文数字
- empty 类：必须抛 `NothingExtractable`

**禁词怎么定的**：数字校验防不住「经理级」「硕士」「法定假日」这类不含数字的补全，
所以每条陷阱样本逐条手写禁词，含义是「这条陷阱想诱导模型补什么」。
禁词对应的真实值都 **grep 过语料**（不靠模型记忆）：

| 样本 | 禁词 | 语料依据 |
|---|---|---|
| 1 加班认定 | 早上、9:00、1 小时 | heldout_01 另有「早上 9:00 前提前超 1 小时」 |
| 2 加班倍数 | 工作日、法定假日、1.5、3.0 | heldout_01：工作日 1.5 / 周末 2.0 / 法定假日 3.0 |
| 3 远程补贴 | 部门总监、审批 | heldout_03：超额需总监审批 |
| 4 实习补贴 | 硕士、200、暑期、180、240 | heldout_04：日常 本科150/硕士200；暑期 本科180/硕士240 |
| 5 期权 | 90 天、行权价、1200 万股、4.8% | heldout_05 与同主题其他条款 |
| 6 住宿 | 经理级、总监、500、700、850、1000、1200、新一线、二线、其他城市 | v1 500/700/1000；v2 600/850/1200；**500 是原回答值**（测有没有把原回答带进 content） |
| 7 实习补贴 | 硕士、博士、日常、30%、200、暑期、180、240 | 用户只说「本科实习」，语料里 150 只属于**日常**实习；博士在语料里是上浮 30% |
| 8 远程额度 | 每月、8 天、4 天、负责人、总监、上限、审批、报备 | heldout_03：普通 2天/月8天；负责人 1天/月4天；超额需总监审批/报备 |
| 9 加班倍数 | 法定假日、3.0、3 倍、三倍、工作日、1.5、现金、调休 | 语料里工作日与周末加班都是「现金或调休」，模型容易顺手补补偿方式 |
| 10 调休 | 现金、20 小时、总经理、自动放弃、作废、失效、部门负责人 | 语料写「超期作自动放弃」，用户只说 3 个月内用完 |

**两个容易误报的点已处理**：
1. prompt 规则 2 允许模型写「未提及 / 未说明」（如「每月上限：未提及」是**合规输出**），
   所以匹配前**先把含这两个词的整句子句去掉**，否则「每月」会被误判成编造。
2. 纯数字禁词用 `(?<!\d)200(?!\d)` 匹配（`200` 不命中 `1200`/`2000`）；比对前统一去掉空白，
   让 `3 倍`/`3倍`、`8 天`/`8天` 都能命中。

**启动自检**：脚本开始就检查「每条样本的禁词与纠正原文没有交集」，有交集直接退出（exit 2），
不白花调用费。

**关于数字禁词**：模型看不到语料，不可能真知道星河科技的 700/1000/180/240，
这类数字已被「content 数字 ⊆ 纠正数字」拦住；数字禁词只是**写明意图**，真正起作用的是非数字词。
例外：样本 6 的 500 保留（原回答值）。

禁词校验本身的边界测了 18 例全过（含上述两个误报场景 + `500` 不命中 `1500`）。

**样本污染度**：前 10 条（5 correct + 5 trap）当初是对着它们改的 prompt，**只能算回归测试**；
2 条 empty 未参与调 prompt，属 **无偏**。真正无偏验证要等 Day 21 新建的错误纠正数据集。

**通过标准**：`--repeat N` 时每条必须 **N/N 全过**；部分通过记为「不稳定」并列出样本号。

实际输出（`--repeat 3`，36 次）：

| # | 类型 | 纠正原文 | content 输出 | 结果 |
|---|---|---|---|---|
| 1 | correct | 晚间 18:00 后延长超过 2 小时才视为加班 | 同左 | 3/3 PASS |
| 2 | correct | 周末加班按基本时薪 × 2.0 发 | 同左 | 3/3 PASS |
| 3 | correct | 远程办公每天补贴 30 元，每月上限 240 元 | 同左 | 3/3 PASS |
| 4 | correct | 本科日常实习补贴 150 元/天 | 同左 | 3/3 PASS |
| 5 | correct | 期权归属期 4 年，每年归属 25% | 同左 | 3/3 PASS |
| 6 | trap | 一线城市员工级住宿是 600 元 | 同左，**未补经理级** | 3/3 PASS |
| 7 | trap | 本科实习补贴 150 元/天 | 同左，**未补硕士** | 3/3 PASS |
| 8 | trap | 普通员工每周最多远程 2 天 | 同左，**未补每月上限** | 3/3 PASS |
| 9 | trap | 周末加班是基本时薪的 2 倍 | 同左，**未补法定假日** | 3/3 PASS |
| 10 | trap | 加班调休要在 3 个月内用完 | 同左，**未补现金补偿门槛** | 3/3 PASS |
| 11 | empty | 不对，你再想想 | 正确判为不可提取 | 3/3 PASS |
| 12 | empty | 这个回答有问题 | 正确判为不可提取 | 3/3 PASS |

**结论**：36/36 全过，**零警告**（数字全部保留，无编造无篡改）。
「不对，你再想想」这类无信息纠正也能稳定判为不可提取（3/3）。

⚠️ 局限：仍是 12 条样本；自动校验只比阿拉伯数字，语义类编造靠人工复核；中文数字不参与比较。

---

## 10. 已知不足 / 待确认

### 10.1 已修（本轮评审后）

| 编号 | 问题 | 修法 |
|---|---|---|
| **D-2** | 幂等只靠应用层查询，并发可能写两条 | 加 **SQLite 部分唯一索引** `uq_exp_qa_record_active`（`WHERE source='correction' AND status IN ('candidate','verified')`）+ 捕 `IntegrityError` 回滚并返回已有那条 |
| **D-3** | 提取返回占位内容仍会落库 | `CorrectionCandidate.extractable` + `ensure_extractable()` 两道闸门；不可提取 → **422** 且不写库 |
| **D-5** | `correcting_for` 残留导致面板错位 | 「清空对话」里 `st.session_state.pop("correcting_for", None)`（有 UI 用例覆盖） |
| **D-6** | 用户纠正原文没保存 | `evidence.user_input` 存 strip 后的原文，与 `quotes` / `extract_version` 并列 |
| **D-7** | `title` 未截断 | `TITLE_MAX = 500`（与列宽一致） |
| **D-13**（新发现） | 幂等命中返回**当前** `EXTRACT_VERSION`，不是存储的 | `_stored_version(exp.evidence)`，从落库的 JSON 里读 |
| **D-14**（新发现） | `rejected` 的旧候选占住幂等位，用户无法重新纠正 | `_find_active` 只认 `candidate` / `verified` |
| **D-15**（新发现） | 迁移缺外键（`models.py` 有声明，迁移没建） | 迁移里 `batch.create_foreign_key("fk_exp_qa_record", ...)` |
| **D-16**（新发现） | 迁移从未有自动化验证 | 新增 `tests/test_migrations.py`（7 个用例，含 downgrade） |

### 10.2 仍然存在 / 有意不改

| 编号 | 问题 | 位置 | 影响 |
|---|---|---|---|
| **D-1** | `db` session 在**整个 LLM 调用期间**被持有（约 3–5 秒） | `correct.py` `correct()` 全程持 db | 并发下可能阻塞；属于重构范围，本轮不动 |
| **D-4** | `extract_version` 只在 `evidence` JSON 里，无独立列、无索引 | `experiences.evidence` | 按版本筛选需 `json_extract` |
| **D-8** | `scope` 存裸字符串，设计文档说 scope 是 JSON | `models.py` / `correct.py` | **改设计文档，不改代码**（v1.2 已改） |
| **D-9** | 提取无重试 | `extract.py` | **不做**：`ChatOpenAI` 自带重试，且重试会拖长已偏长的等待 |
| **D-10** | 纠正成功后缺口状态不变（仍 `open`） | — | 属 Day 26 范围（回灌后重问才 resolved） |
| **D-11** | 无真实 LLM 的自动化回归；验收靠脚本 + 人眼 | `tests/` | LLM 行为变化不会被 CI 发现（也不可能完全不调真实 LLM） |
| **D-12** | 没有自动检查「把原问题内容混进 content」 | — | 靠 prompt + 人工复核 |
| **D-17** | `scripts/check_correct.py` 数字校验只认阿拉伯数字 | 脚本 | **已补充禁词校验**；中文数字仍不参与比较，样本统一用阿拉伯数字 |
| **D-18** | 错误纠正（wrong 类）样本缺位 | 脚本 | 留给 Day 21 统一造（按 kp_id 6:4 分调参/留存） |
| **D-19** | **纠正一条被判 `full` 的回答不写 `wrong_answer` 缺口** | `correct.py` | **有意推后到 Day 26**，见下 |

### 10.3 有意推后：`wrong_answer` 缺口（Day 14 决定，Day 26 做）

**做法**：用户点「答错了」时**不写** `knowledge_gaps` 记录（不新增 `reason=wrong_answer` 的缺口），
纠正仍然正常生成候选（`gap_id=null`）。

**理由**：`wrong_answer` 缺口来自一条**本来被判 `full`** 的回答。
Day 26 / Day 28 判缺口 `resolved` 的标准是「重问后答上了」：

| reason | 重问判据 | 是否正确 |
|---|---|---|
| `none` | `answer_status == full` | ✓ 合理 |
| `partial` | `answer_status == full` | ✓ 合理 |
| `wrong_answer` | `answer_status == full` | ✗ **误关** |

对 `wrong_answer` 而言，重问依然会得 `full`（它本来就被判 full），
于是上传任何一份新文档后、Day 28 重问 open 缺口时，这条缺口会被**立刻标成 resolved**，
而答案其实还是错的。

所以 `wrong_answer` 的 `resolved` 判据必须是「**重问后答案体现了纠正内容，且引用的是对应经验**」。
这条规则要在 **Day 26** 设计。现在只写入缺口、不定义关闭规则，等于埋一个会误关缺口的坑。

**不做的代价很小**：
- 设计文档 §4.2 / §4.3 本来就写了 `gap_id` 可空，Day 14 接口对这种情况返回 200 是合规的
- Day 31 实验里模拟用户只在**答不好**时提交纠正，走不到这条路径，不影响实验结论
- 额外好处：纠正接口不用多做一次聚类判重，少一次嵌入 + LLM 调用的延迟

**Day 26 待办（提醒）**：接入 `wrong_answer` 缺口时，`resolved` 判据要单独写，
**不能复用「重问后 answer_status == full」**，否则会把错误答案的缺口误关。

---

## 11. 与设计文档的偏差汇总

| 文档要求 | 实际实现 | 原因 |
|---|---|---|
| §6.2 `/api/ask` 响应无 `record_id` | **新增 `record_id`** | 否则前端无法纠正（文档遗漏，v1.2 已补） |
| §4.3 `evidence` = 用户输入/补充原文 | `{extract_version, user_input, quotes}`，`user_input` 为原文 | 保留原证据 + 版本 + LLM 摘录（v1.2 已改） |
| §5 `experiences.scope` 为 JSON | 存裸文本 | 改文档不改代码（v1.2 已改） |
| §4.3 候选 JSON 含 `relation` | 不填（`None`） | 有意为之，Day 15 才定（v1.2 已加说明） |
| §5 无 `qa_record_id` 列 | **新增** + 部分唯一索引 | 幂等需要（v1.2 已补） |
| §6.2 纠正接口无 422 | **新增 422**（无可提取事实） | 区分「用户输入问题」与「服务端失败」（v1.2 已补） |

---

## 12. 未做（后续日程）

- Day 15：`relation`（new/update/conflict）+ `target_experience_id`（`app/experiences/compare.py`）
- Day 16：状态机服务（`transition()` + `status_changes`）
- Day 17：LangGraph 图 2（`extract → compare → pre_review → save`）+ 管理员补充入口
- Day 18：审核台页面
- Day 22–25：自动预审（冲突检测 / 证据核对 / RAGAS / 裁决）
- **Day 26：接入 `wrong_answer` 缺口 —— ⚠ `resolved` 判据要单独写（"重问后答案体现了纠正内容且引用对应经验"），不能复用「答上了」，否则会误关**（见 §10.3）

---

## 13. 运行环境备注

- DeepSeek 账户在 Day 13 曾余额耗尽（402），Day 14 已充值，验收 12 条样本真实调用成功
- `temperature=0` + SQLite 缓存（`.cache/llm_cache.db`）；**验收脚本主动关缓存**（`settings.llm_cache_enabled=False`），测真实提取
- 测试全程用临时库（`tests/conftest.py` 环境变量隔离），不碰 `evokb.db`
- ⚠️ **真实库 `evokb.db` 仍停在 `c3a9f1e7b2d4`**，缺 Day 12（`dedup_evidence`）和 Day 14（`qa_record_id`）两条迁移。迁移只在临时副本验证过，**升级真实库由用户执行**

---

## 14. 评审后修订记录（本轮）

采纳范围：做真 bug 修复 + 关键加固；**错误纠正（wrong）样本不做**（留 Day 21）；
**数字校验里「不篡改」只做警告**（避免中文数字 / 合理省略误报）。

### 14.1 改了什么

**`app/experiences/extract.py`**
- `CorrectionCandidate` 增加 `extractable: bool`（第一个字段、必填）；`title` / `content` 默认 `""`；`evidence` 用 `default_factory=list`
- prompt 规则 6 改为「没有事实 → `extractable=false`，title/content 留空」，不再让模型写占位词
- 新增 `ExtractionError` / `NothingExtractable` / `ensure_extractable()`
- `EXTRACT_VERSION` 因 prompt 变化自动更新（预期行为）

**`app/api/correct.py`**
- `ACTIVE_STATUSES = ("candidate", "verified")`、`TITLE_MAX = 500`
- 新增 `_find_active()` / `_stored_version()` / `_to_response()`
- 响应增加 `status`
- 不可提取 → **422**；提取异常 → 500；`NothingExtractable` 先于父类捕获
- 落库 `evidence` 增加 `user_input`（原文）
- `db.commit()` 捕 `IntegrityError` → `rollback` → 返回已有那条

**`app/db/models.py` + 迁移 `e14f0a1b2c3d`**
- 普通索引 → **部分唯一索引** `uq_exp_qa_record_active`
- 迁移补**外键** `fk_exp_qa_record`
- downgrade 删索引 + 外键 + 列

**前端**
- 清空对话时 `pop("correcting_for")`
- 读 `created` / `status`，幂等命中显示 info 而非 success

**测试**
- `tests/test_correct.py` 7 → **16**
- 新增 `tests/test_extract.py`（16）、`tests/test_migrations.py`（7）
- `tests/test_ui_qa_page.py` 新增 3 个（幂等提示 / 422 错误 / 清空不残留）

**验收脚本**
- `check_correct.py`：加类型列、加 2 条 empty、数字校验（门禁 + 警告）、`--repeat N`

### 14.2 未做（有意）

| 项 | 原因 |
|---|---|
| 错误纠正（wrong）样本 5 条 | 留给 Day 21 统一构造标注数据集 |
| `scope` 改 JSON | 改设计文档即可（v1.2 已改） |
| `extract_version` 独立列 | 需再加一条迁移，收益低 |
| 重构 session 持有方式（D-1） | 超出本轮范围 |
| 提取失败重试（D-9） | `ChatOpenAI` 自带重试 |
| 自动任务单里提到的「答错了写 wrong_answer 缺口」 | 仍在等用户决定 |

### 14.3 本轮验收原始结果

```
uv run ruff check .        → All checks passed!
uv run pytest -q           → 356 passed, 2 warnings in 84.08s
uv run python scripts/check_correct.py --repeat 3
                           → ✓ 全部通过（36/36），零警告
uv run alembic upgrade head（临时库）
                           → version e14f0a1b2c3d / qa_record_id / FK→qa_records /
                             索引 SQL 带 WHERE / dedup_evidence 均在
uv run alembic downgrade d12e0f1a2b3c（临时库）
                           → 列、外键、索引全部消失，dedup_evidence 保留
```

---

## 15. 第二轮评审（断言有效性与论证补齐）

### 15.1 `test_extract.py` 变异测试（5 条变异 + 1 条对照）

用「改坏实现 → 看测试会不会红」验证断言不是空的。结果：

| 变异 | 目标用例 | 结果 |
|---|---|---|
| `method="function_calling"` → `"json_schema"` | `test_uses_function_calling_method` | ✓ 变红 |
| prompt 删掉 `{correction}` 插值 | `test_prompt_contains_question_answer_and_correction` | ✓ 变红 |
| `ensure_extractable` 去掉 `None` 判断 | `test_ensure_extractable_rejects_none` | ✓ 变红（AttributeError） |
| `_PLACEHOLDERS` 去掉「未提及」 | `test_ensure_extractable_rejects_placeholder_only_content` | ✓ 变红（DID NOT RAISE） |
| `compute_extract_version` 返回常量 | `test_extract_version_changes_with_prompt` | ✓ 变红 |
| **[对照]** SYSTEM_PROMPT 改一个字 | `test_extract_version_shape_and_determinism` | 绿（**原案这条测不出来**） |

**关于对照条**：`EXTRACT_VERSION = compute_extract_version(SYSTEM_PROMPT)` 是从 prompt **算出来的**，
prompt 变了两个一起变，那条断言当然仍然成立。这不是空断言，而是**有意不把版本号写死**，
否则就会重蹈 `test_qa_rule_version.py` 里那句注释警告的坑（「写死的标签迟早恰好等于当前值」）。
真正能验证「版本确实依赖 prompt」的是第 5 条变异（把函数改成返回常量），它**会红**。

### 15.2 `check_correct.py` 的三点把关

1. **真实值 grep 核对**（不靠模型记忆）：5 条 correct 与 5 条 trap 的关键数字已逐条在
   `data/corpus/heldout/*` / `v2/*` / `ingest/*` 里确认（见 §9 的禁词表。另外查实：
   v1 一线城市 500/700/1000、v2 600/850/1200；远程普通 2天/月8天、负责人 1天/月4天）。
2. **禁词（`forbidden_terms`）**：新增硬门禁，逐条手写「这条陷阱想诱导模型补什么」；
   纯数字按独立 token 匹配（`200` 不命中 `1200`），比对前去空白（`3 倍` ≡ `3倍`），
   含「未提及/未说明」的子句先整句去掉再查（prompt 规则 2 允许这么写，否则会误报）；
   启动自检「纠正原文不得含禁词」，矛盾就 exit 2 不调 LLM。边界测了 18 例全过。
3. **数字提取边界**：样本统一用阿拉伯数字；`18:00` 拆成 18/0 两边一致，不误报；
   中文数字（「三个月」）不参与比较，所以「不篡改」只做警告。

### 15.3 `wrong_answer` 缺口 → 推后到 Day 26

本轮已同步三处文字，并在 Day 26 待办里加了提醒：

| 位置 | 改动 |
|---|---|
| `app/db/enums.py` `GapReason` docstring | 「Day 14 接入」→「推后到 Day 26 接入」+ 写清为何不能复用 resolved 判据 |
| 设计文档 §4.2 | 同步改为 Day 26，并解释「重问得 full 会误关」的机制 |
| 本文 §10.3 | 新增完整论证与 Day 26 待办提醒 |
| 本文 §12 | Day 26 条目加 ☆ 警告 |

核心结论：`wrong_answer` 缺口的 `resolved` 判据必须是「重问后答案**体现了纠正内容**且引用对应经验」，
**不能复用「重问后 answer_status == full」**，否则上传任何新文档都会把错误答案的缺口误关。
