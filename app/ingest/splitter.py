"""Markdown 结构切分器（按标题层级）

目的：让 chunk 边界由「文档结构」决定，而不是固定的字符数。
这样文档中间改一句话，只会影响它所在小节的 chunk 哈希，
过时判断（needs_review）才能做到「精准」——见设计文档 §4.7。

约定：
- 每个 chunk 带 header_path，例如 "差旅管理制度 > 住宿标准 > 一线城市"
- 超长小节会再按字符兜底切分，但保留同一个 header_path
"""

from typing import Dict, List, Tuple

from langchain_core.documents import Document
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)

# 参与切分的标题层级
HEADERS_TO_SPLIT_ON: List[Tuple[str, str]] = [
    ("#", "H1"),
    ("##", "H2"),
    ("###", "H3"),
]

DEFAULT_MAX_CHARS = 800
DEFAULT_OVERLAP = 100


def _build_header_path(metadata: Dict[str, str]) -> str:
    """把 metadata 里的标题层级拼成 "H1 > H2 > H3"。"""
    parts = [metadata.get(key) for key in ("H1", "H2", "H3")]
    return " > ".join(p.strip() for p in parts if p and p.strip())


def _normalize_header_block(content: str) -> str:
    """合并文档头部的连续多个 H1。

    语料常见的写法是：
        # 公司名
        # 文档名
        # 文件编号：xxx
        # 生效日期：xxx
        ## 第一章 ...
    MarkdownHeaderTextSplitter 按 H1 覆盖层级，最后一个 H1 会把前面全部顶掉，
    导致 header_path 的根节点变成“生效日期：xxx”。

    处理：保留第二个 H1 作为文档标题（第一个通常是公司/组织名），
    其余降为普通文本行，保证根节点稳定且 v1/v2 一致。
    """
    lines = content.splitlines()
    idx = 0
    heads: List[str] = []
    while idx < len(lines) and lines[idx].startswith("# "):
        heads.append(lines[idx][2:].strip())
        idx += 1

    if len(heads) <= 1:
        return content

    title = heads[1] if len(heads) > 1 and heads[1] else heads[0]
    demoted = [h for i, h in enumerate(heads) if i != (1 if len(heads) > 1 and heads[1] else 0)]
    rebuilt = [f"# {title}", ""] + demoted + [""] + lines[idx:]
    return "\n".join(rebuilt)


def split_markdown_by_headers(
    content: str,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> List[Tuple[str, str]]:
    """按 Markdown 标题切分。

    返回 [(chunk_text, header_path), ...]
    """
    content = _normalize_header_block(content)

    header_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=HEADERS_TO_SPLIT_ON,
        strip_headers=False,  # 保留标题行，chunk 单独看也完整
    )
    sections: List[Document] = header_splitter.split_text(content)

    # 超长小节的兜底切分器（不改变 header_path）
    fallback = RecursiveCharacterTextSplitter(
        chunk_size=max_chars,
        chunk_overlap=overlap,
        separators=["\n\n", "\n", "。", "！", "？", " ", ""],
    )

    result: List[Tuple[str, str]] = []
    for section in sections:
        header_path = _build_header_path(section.metadata)
        text = (section.page_content or "").strip()
        if not text:
            continue

        if len(text) <= max_chars:
            result.append((text, header_path))
            continue

        for sub in fallback.split_text(text):
            sub = sub.strip()
            if sub:
                result.append((sub, header_path))

    return result


def is_markdown(file_name: str) -> bool:
    """判断是否为 Markdown 文件。"""
    return file_name.lower().endswith((".md", ".markdown"))
