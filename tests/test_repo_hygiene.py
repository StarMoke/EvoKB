"""Day 41：仓库「像能交付」的最低配置（许可证 / 变更记录 / CI / 环境变量样例）。

这些文件没有逻辑，但少了会直接影响别人怎么判断这个仓库——CI 文件被删了没人发现，
「README 里写了 CI 但根本没有」比没写更糟。所以用测试锁定存在性与关键内容。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_license_is_mit():
    text = read("LICENSE")
    assert text.startswith("MIT License")
    assert "WITHOUT WARRANTY" in text


def test_changelog_lists_every_tag():
    text = read("CHANGELOG.md")
    for tag in ("v1.0", "v1.1", "v1.2", "v1.3", "v1.4", "v1.5", "v1.6"):
        assert tag in text, f"CHANGELOG 缺 {tag}"


def test_ci_runs_ruff_and_pytest():
    text = read(".github/workflows/ci.yml")
    assert "uv run ruff check" in text
    assert "uv run pytest" in text
    # CI 不能依赖真实 Key：必须显式给假 Key 与打不通的 base_url
    assert "sk-ci-placeholder" in text
    assert "127.0.0.1:9" in text


def test_env_example_documents_new_limits():
    text = read(".env.example")
    assert "MAX_UPLOAD_MB" in text
    assert "ALLOWED_UPLOAD_EXT" in text
    assert "API_KEY" in text
