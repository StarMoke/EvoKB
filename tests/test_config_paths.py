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


def test_defaults_match_the_previous_hardcoded_locations():
    """默认值必须就是原来写死的位置，否则现有数据会『消失』"""
    assert PROJECT_ROOT.as_posix().lower() == "d:/evokb"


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
