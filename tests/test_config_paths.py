"""存储位置可配置：默认在项目目录下，环境变量可覆盖；测试期间一律指向临时目录"""

from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import PROJECT_ROOT, Settings, settings
from app.db import session as session_module

PATH_ENV_VARS = ("DATABASE_URL", "CHROMA_PATH", "UPLOAD_DIR")


def _fresh_settings(monkeypatch, **env):
    """在干净环境里构造一份配置：不读 .env，也不受 conftest 注入的临时路径影响"""
    for name in PATH_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None)


def test_defaults_live_under_project_root(monkeypatch):
    s = _fresh_settings(monkeypatch)
    assert s.database_url == f"sqlite:///{(PROJECT_ROOT / 'evokb.db').as_posix()}"
    assert Path(s.chroma_path) == PROJECT_ROOT / "chroma_data"
    assert Path(s.upload_dir) == PROJECT_ROOT / "uploads"


def test_defaults_match_the_previous_hardcoded_locations(monkeypatch):
    """默认值必须跟「项目根」走，而不是写死某个盘符或跟随当前工作目录。

    原写法是 `assert PROJECT_ROOT == "d:/evokb"`，只在本机成立；D35 在临时目录
    做干净克隆验证时它必失败（也是唯一失败的用例）——换机器/换目录都会误报。
    Day 8.7 当初定的是「默认在项目根下，环境变量可覆盖」，这条断言写的是那个意图。
    """
    s = _fresh_settings(monkeypatch)
    db_path = Path(s.database_url.split("sqlite:///", 1)[-1])
    assert db_path == PROJECT_ROOT / "evokb.db"
    assert Path(s.chroma_path) == PROJECT_ROOT / "chroma_data"
    assert Path(s.upload_dir) == PROJECT_ROOT / "uploads"
    # 关键：不依赖当前工作目录
    assert db_path.is_absolute()


def test_env_overrides_every_location(monkeypatch):
    s = _fresh_settings(
        monkeypatch,
        DATABASE_URL="sqlite:///X:/exp/groupA/kb.db",
        CHROMA_PATH="X:/exp/groupA/chroma",
        UPLOAD_DIR="X:/exp/groupA/uploads",
    )
    assert s.database_url == "sqlite:///X:/exp/groupA/kb.db"
    assert s.chroma_path == "X:/exp/groupA/chroma"
    assert s.upload_dir == "X:/exp/groupA/uploads"


def test_env_file_is_located_from_project_root_not_cwd():
    env_file = Settings.model_config["env_file"]
    assert Path(env_file) == PROJECT_ROOT / ".env"


def test_session_uses_configured_database_url():
    assert session_module.DATABASE_URL == settings.database_url
    # 比较解析后的路径，而不是 str(url)（后者会把盘符冒号转义成 %3A）
    expected = make_url(settings.database_url).database
    assert Path(session_module.engine.url.database) == Path(expected)


def test_tests_run_against_temporary_storage_not_real_data():
    real_db = (PROJECT_ROOT / "evokb.db").as_posix()
    assert real_db not in settings.database_url
    assert Path(settings.chroma_path) != PROJECT_ROOT / "chroma_data"
    assert Path(settings.upload_dir) != PROJECT_ROOT / "uploads"
