"""Day 35：README / `.env.example` 的一致性守门。

为什么值得测：README 里的数字和命令一旦过期，比没有 README 更糟——新人照着做会卡在第一步。
这里锁三件事：①`.env.example` 存在且 `.env` 没被提交；②README 的关键数字与
`report_data.json` 一致；③不出现「显著」「完美」这类报告自己都不用的词。
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
ENV_EXAMPLE = ROOT / ".env.example"
GITIGNORE = ROOT / ".gitignore"
REPORT_DATA = ROOT / "experiments" / "results" / "report_data.json"


def readme() -> str:
    assert README.exists(), "README.md 不存在"
    text = README.read_text(encoding="utf-8")
    assert text.strip(), "README.md 是空文件"
    return text


def test_env_example_exists_and_is_ignored_pattern():
    assert ENV_EXAMPLE.exists(), "缺少 .env.example：快速开始第一步就是它"
    body = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "LLM_API_KEY" in body
    assert "sk-your-deepseek-key" in body, "占位符要明显是假的，别让人误以为能直接用"
    # 按行比较，不用 `^\.env$` 正则：Windows 上 clone 出来是 CRLF，`$` 后面多了 \r 会匹配不上
    # （D35 干净目录验证时真实踩到：本机 LF 全绿，clone 里这条红）
    lines = {line.strip() for line in GITIGNORE.read_text(encoding="utf-8").splitlines()}
    assert ".env" in lines, ".env 必须在 .gitignore 里"


def test_readme_has_required_sections():
    text = readme()
    for heading in ("快速开始", "核心设计", "实验结论", "局限与已知问题", "文档"):
        assert heading in text, f"README 缺少「{heading}」一节"
    assert "experiments/report.md" in text
    assert "docs/demo_script.md" in text


def test_readme_numbers_match_report_data():
    """README 的数字必须能在 report_data.json 里找到。"""
    data = json.loads(REPORT_DATA.read_text(encoding="utf-8"))
    text = readme()
    summary = data["summary"]
    expected = {
        "B": f"{summary['B']['coverage']['pooled']:.1%}",
        "C": f"{summary['C']['coverage']['pooled']:.1%}",
        "C-auto": f"{summary['C-auto']['coverage']['pooled']:.1%}",
        "D": f"{summary['D']['coverage']['pooled']:.1%}",
        "A": f"{summary['A']['answerable_acc']['mean']:.0%}",
    }
    for group, value in expected.items():
        assert value in text, f"{group} 的数字 {value} 没出现在 README（数据变了没同步？）"
    for value in ("92.3%", "23.1%", "0%"):
        assert value in text, f"预审指标 {value} 没出现在 README"


def test_readme_has_no_overclaim_words():
    """报告自己的结论是「只说明方向」，README 不能比报告更强。"""
    text = readme()
    for word in ("显著", "完美防污染", "完全防污染", "彻底解决"):
        assert word not in text, f"README 出现过度声明：{word}"


def test_readme_documents_c_group_caveat():
    """C 组 1 个 seed + 审核人是实验者本人，README 必须提示「仅供参考」。"""
    text = readme()
    assert "仅供参考" in text
    assert "seed" in text


def test_chroma_worker_caveat_is_documented():
    """进程内 HNSW 的坑（独立 worker 写入的经验 API 进程看不见）必须写进 README 局限。"""
    assert "进程内" in readme()
