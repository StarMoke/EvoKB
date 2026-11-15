"""切分器的空白处理：LangChain 的 MarkdownHeaderTextSplitter 会吞掉普通空格以外的所有空白，
我们在交给它之前先规范化，避免「餐饮<TAB>100」被粘成「餐饮100」。

不可见字符一律用 chr() 构造，不在源码里放字面字符。
"""

import pytest

from app.ingest.splitter import split_markdown_by_headers

TAB = "\t"
IDEOGRAPHIC_SPACE = chr(0x3000)
NBSP = chr(0xA0)
ZWSP = chr(0x200B)
BOM = chr(0xFEFF)


def _chunks(text):
    return split_markdown_by_headers(text)


def _body(text):
    """取第一块的正文最后一行（标题行在前面）"""
    return _chunks(text)[0][0].split("\n")[-1]


@pytest.mark.parametrize("sep", [TAB, IDEOGRAPHIC_SPACE, NBSP, "\x0b", "\x0c"])
def test_separator_whitespace_becomes_a_plain_space(sep):
    """分隔类空白不能被吞掉，否则两个词会粘在一起"""
    assert _body("# T\n\n餐饮" + sep + "100 元。\n") == "餐饮 100 元。"


@pytest.mark.parametrize("ch", [ZWSP, BOM])
def test_invisible_characters_are_removed_without_adding_a_space(ch):
    assert _body("# T\n\n餐" + ch + "饮 100 元。\n") == "餐饮 100 元。"


def test_bom_at_file_start_does_not_break_the_first_header():
    chunks = _chunks(BOM + "# 差旅制度\n\n## 住宿\n\n500 元。\n")
    assert [path for _, path in chunks] == ["差旅制度 > 住宿"]


def test_crlf_equals_lf():
    lf = "# T\n\n## 一\n\n甲 1 元。\n\n## 二\n\n乙 2 元。\n"
    assert _chunks(lf.replace("\n", "\r\n")) == _chunks(lf)


def test_clean_text_is_unchanged():
    """只有一般空格的文本，规范化前后切分结果完全一致"""
    text = "# 制度\n\n## 第一章\n\n住宿 500 元。\n\n## 第二章\n\n餐饮 100 元。\n"
    chunks = _chunks(text)
    assert [path for _, path in chunks] == ["制度 > 第一章", "制度 > 第二章"]
    assert chunks[0][0].endswith("住宿 500 元。")
    assert chunks[1][0].endswith("餐饮 100 元。")


def test_layout_variants_split_identically():
    """同样的内容、不同的空白写法：切出的块（正文规范化后）与标题路径完全一致"""
    a = "# 制度\n\n## 第一章\n\n餐饮 100 元。\n"
    b = "# 制度\n\n## 第一章\n\n餐饮" + TAB + "100" + IDEOGRAPHIC_SPACE + "元。\n"
    norm = lambda chunks: [(p, " ".join(t.split())) for t, p in chunks]  # noqa: E731
    assert norm(_chunks(a)) == norm(_chunks(b))
