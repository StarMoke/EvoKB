"""loader 的分支：Markdown 走结构切分，非 Markdown 退回固定长度

这个分支没有任何测试覆盖过。改动 split_by_structure 时，
如果不是 Markdown 也会被套上标题切分，结果是「整篇一个 chunk」或切分异常。
"""

from app.ingest.loader import split_by_structure
from app.ingest.splitter import split_markdown_by_headers

MD = """# 文档标题

## 第一章 总则

### 1.1 目的
内容一

### 1.2 范围
内容二

## 第二章 细则

### 2.1 标准
内容三
"""

def test_markdown_uses_header_splitting():
    chunks = split_by_structure(MD, file_name="a.md")
    paths = [hp for _, hp in chunks]
    assert any("1.1 目的" in p for p in paths)
    assert any("2.1 标准" in p for p in paths)
    # 与 splitter 直调结果一致
    assert chunks == split_markdown_by_headers(MD)

def test_markdown_suffix_variants_are_recognized():
    for name in ("a.md", "a.MARKDOWN", "b.md"):
        chunks = split_by_structure(MD, file_name=name)
        assert any("1.1 目的" in hp for _, hp in chunks), name

def test_non_markdown_falls_back_to_fixed_length():
    text = "甲" * 2000
    chunks = split_by_structure(text, chunk_size=800, file_name="a.txt")
    assert len(chunks) >= 2
    # 退回分支不给 header_path
    assert all(hp == "" for _, hp in chunks)

def test_empty_file_name_uses_fallback():
    text = "甲" * 1200
    chunks = split_by_structure(text, chunk_size=800, file_name="")
    assert all(hp == "" for _, hp in chunks)

def test_short_non_markdown_stays_one_chunk():
    chunks = split_by_structure("很短的正文", chunk_size=800, file_name="a.txt")
    assert len(chunks) == 1
    assert chunks[0][0] == "很短的正文"
