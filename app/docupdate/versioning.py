"""文档版本对齐与变更识别（Day 29，§4.7 / ADR 0002）。

## 为什么不能用 chunks.sequence 对齐

`sequence` 是**整篇文档**里的顺序号。上游多一节，后面所有 chunk 的 sequence 整体后移；
拿它对位，会把「只是位置挪了」误判成「内容变了」，一次改动扩散成整篇过时。

对齐键 = `(doc_key, header_path, 小节内序号)`：

- `doc_key` 跨版本不变（取自文件名里的企业编号，v1/v2 相同）；
- `header_path` 由结构切分给出，同一小节跨版本稳定；
- 小节内序号 = 该 `header_path` 分组内按 `sequence` 排序后的第几个（从 0 开始）。

## 已知局限（写进 ADR 0006）

某个小节在 v2 里被切成不同数量的 chunk（变长 / 合并 / 拆分）时，小节内序号会错位，
该小节的所有位置都会被判成「变了」。方向是**宁可多标不可漏标**。
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Tuple

from app.db.enums import ExperienceStatus
from app.db.models import Chunk, Experience

logger = logging.getLogger(__name__)

ChunkKey = Tuple[str, str, int]


def compute_intra_section_seq(
    chunks: Iterable[Chunk], doc_key: str
) -> Dict[ChunkKey, Chunk]:
    """算出 `(doc_key, header_path, 小节内序号) -> chunk` 的对齐字典。

    `doc_key` 由调用方传（`Document.doc_key`），不从 chunk 上取：
    旧版 chunk 的 `document` 关系一旦被懒加载就会多一次查询，纯函数里不该有副作用。
    """
    groups: Dict[str, List[Chunk]] = defaultdict(list)
    for chunk in sorted(chunks, key=lambda c: c.sequence or 0):
        groups[chunk.header_path or ""].append(chunk)

    index: Dict[ChunkKey, Chunk] = {}
    for header_path, group in groups.items():
        for intra_seq, chunk in enumerate(group):
            index[(doc_key, header_path, intra_seq)] = chunk
    return index


def _related_chunk_ids(exp: Experience) -> set:
    """从 `experiences.related_chunks`（JSON 数组字符串）取出 chunk id 集合。

    坏 JSON / 非数组一律当空：脏数据不该让整批过时判断挂掉。
    （`api.experiences._related_chunk_ids` 是同一口径，但那边返回 list 给前端展示。）
    """
    try:
        data = json.loads(exp.related_chunks or "[]")
    except (json.JSONDecodeError, TypeError):
        return set()
    if not isinstance(data, list):
        return set()
    return {item for item in data if isinstance(item, str)}


def flag_related_experiences(
    db, vector_store, kb_id: str, changed_chunk_ids: Iterable[str]
) -> Dict[str, Any]:
    """把「这些 chunk 变了」传导到经验：置 `needs_review` 并同步向量 metadata。

    为什么同步向量：Day 27 的降权与 prompt「待复核」标记读的都是**经验集合的 metadata**。
    只改 `experiences.needs_review` 的话检索侧完全不知道，待复核经验照样压着文档给答案。

    为什么在 Python 侧过滤 `related_chunks` 而不写 SQL：
    该列是 JSON 文本，SQLite 的 `json_each` 依赖编译选项；经验量级（几十上百）
    用 Python 过滤一次是毫秒级。

    只有**纠正类**经验才有 `related_chunks`（Day 14 只在用户纠正时写），
    manual 补充是空列表 → 天然不受文档更新影响（§4.7）。

    返回 `{"flagged": [id...], "skipped_already": n}`：
    - `flagged` 本次真正改动的经验（已是 1 的不算，保证幂等、计数不虚高）
    - `skipped_already` 本来就已待复核的经验数
    """
    from app.injection.worker import _experience_payload

    targets = {cid for cid in changed_chunk_ids if cid}
    if not targets:
        return {"flagged": [], "skipped_already": 0}

    flagged: List[str] = []
    skipped_already = 0
    experiences = (
        db.query(Experience)
        .filter(
            Experience.kb_id == kb_id,
            Experience.status == ExperienceStatus.VERIFIED.value,
        )
        .all()
    )
    for exp in experiences:
        related = _related_chunk_ids(exp)
        if not related or not (related & targets):
            continue
        if exp.needs_review:
            skipped_already += 1
            continue
        exp.needs_review = 1
        db.commit()
        vector_store.upsert_experiences(kb_id, [_experience_payload(exp)])
        flagged.append(exp.id)
        logger.warning(
            "经验标记待复核（依据的文档片段已变更）：%s ← chunks=%s",
            exp.id, sorted(related & targets)[:3],
        )
    return {"flagged": flagged, "skipped_already": skipped_already}


def find_changed_chunks(
    old_chunks: Iterable[Chunk], new_chunks: Iterable[Chunk], doc_key: str
) -> Dict[str, Any]:
    """对比两版 chunk，返回**旧版中内容变了或被删掉**的那些。

    返回：
        {
          "changed": [{"chunk": Chunk, "reason": "content_changed"|"removed"}],
          "unchanged": int,      # 哈希一致
          "added": int,          # 只在新版出现的小节（新 chunk 本来就是 active，不处理）
        }

    只报「旧版怎么办」，因为动作只作用在旧 chunk 上
    （标 pending_review + 关联经验待复核）；新增的小节无需任何处理。
    """
    old_index = compute_intra_section_seq(old_chunks, doc_key)
    new_index = compute_intra_section_seq(new_chunks, doc_key)

    changed: List[Dict[str, Any]] = []
    unchanged = 0
    for key, old in old_index.items():
        new = new_index.get(key)
        if new is None:
            changed.append({"chunk": old, "reason": "removed"})
            continue
        if (old.content_hash or "") != (new.content_hash or ""):
            changed.append({"chunk": old, "reason": "content_changed"})
            continue
        unchanged += 1

    added = len(set(new_index) - set(old_index))
    return {"changed": changed, "unchanged": unchanged, "added": added}
