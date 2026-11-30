"""Day 37：前端主题层（`ui/theme.py`）的纯函数测试。

为什么要测：徽章是本项目里唯一「把文本拼进 HTML」的地方。文档名、经验标题都来自用户输入，
不转义就是一个注入面；而这类问题在页面上看不出来，只能被测试盯住。
"""

from ui import theme


def test_chip_escapes_html():
    html = theme.chip('<img src=x onerror="alert(1)">', "ok")
    assert "<img" not in html
    assert "&lt;img" in html
    assert 'class="evokb-chip ok"' in html


def test_chip_unknown_kind_falls_back_to_info():
    assert 'class="evokb-chip info"' in theme.chip("x", "rainbow")


def test_chip_accepts_non_string():
    assert "3" in theme.chip(3)


def test_css_has_the_pieces_the_pages_rely_on():
    css = theme.CSS
    for needle in ("evokb-hero", "evokb-chip", "stVerticalBlockBorderWrapper", "stMetricValue"):
        assert needle in css, needle
    assert css.strip().startswith("<style>") and css.strip().endswith("</style>")


def test_css_does_not_override_layout_globally():
    """只做微调：不允许出现 `width: 100vw`、`position: fixed` 这类会打乱 Streamlit 布局的规则。"""
    css = theme.CSS
    for forbidden in ("position: fixed", "100vw", "display: none"):
        assert forbidden not in css
