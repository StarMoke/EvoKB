"""测试隔离：所有测试只用临时目录，绝不碰真实的数据库 / 向量库 / 上传目录 / LLM 缓存。

必须在 `app.*` 被导入之前设置环境变量——app.config 在导入时就读取配置；
pytest 会先加载本文件，再导入各测试模块，所以顺序是对的。
再加一道会话级守卫：万一隔离悄悄失效（比如某个插件提前 import 了 app），测试直接报错，
而不是默默写进真实数据。
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="evokb-test-"))

os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["CHROMA_PATH"] = (_TMP / "chroma").as_posix()
os.environ["UPLOAD_DIR"] = (_TMP / "uploads").as_posix()
os.environ["LLM_CACHE_PATH"] = (_TMP / "llm_cache.db").as_posix()
# 测试里 with TestClient(app) 会触发 lifespan；别让它去加载真实的嵌入模型
os.environ["PRELOAD_MODELS"] = "false"

atexit.register(shutil.rmtree, _TMP, ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
def _guard_real_data_untouched():
    from app.config import PROJECT_ROOT, settings

    tmp = _TMP.as_posix()
    assert tmp in settings.database_url, "测试没有使用临时数据库，拒绝运行"
    assert settings.chroma_path.startswith(tmp), "测试没有使用临时向量库，拒绝运行"
    assert settings.upload_dir.startswith(tmp), "测试没有使用临时上传目录，拒绝运行"
    assert settings.llm_cache_path.startswith(tmp), "测试没有使用临时 LLM 缓存，拒绝运行"
    real = (PROJECT_ROOT / "evokb.db").as_posix()
    assert real not in settings.database_url
    yield
