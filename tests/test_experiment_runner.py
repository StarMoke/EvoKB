"""Day 31 实验框架的隔离与计量部件。

隔离是这个框架里最容易「静默失效」的部分：环境变量没传对，脚本照样跑完、结果照样出，
只是把五组实验全写进了同一个库。所以路径守卫和子进程环境都要有测试盯着。
"""

import json
import os
from pathlib import Path

import pytest

from experiments import run


def test_child_env_points_every_store_into_run_dir(tmp_path):
    run_dir = tmp_path / "A_s42"
    env = run.child_env(run_dir, "A", 42, {"PATH": "x"})
    assert env["EVOKB_EXP_CHILD"] == "1"
    assert env["EVOKB_EXP_GROUP"] == "A"
    assert env["EVOKB_EXP_SEED"] == "42"
    assert env["DATABASE_URL"] == f"sqlite:///{(run_dir / 'evokb.db').as_posix()}"
    assert env["CHROMA_PATH"] == (run_dir / "chroma").as_posix()
    assert env["UPLOAD_DIR"] == (run_dir / "uploads").as_posix()
    assert env["PRELOAD_MODELS"] == "false"
    assert env["PATH"] == "x"


def test_child_env_does_not_override_existing_cache_path(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_CACHE_PATH", "D:/somewhere/cache.db")
    env = run.child_env(tmp_path / "A_s1", "A", 1, os.environ.copy())
    assert env["LLM_CACHE_PATH"] == "D:/somewhere/cache.db"


def test_guard_accepts_isolated_dir_and_refuses_others(tmp_path):
    """conftest 已把存储指向临时目录：传临时目录应通过，传别处必须退出。"""
    from app.config import settings

    run.guard_run_dir(Path(settings.chroma_path).parent)  # 不抛
    with pytest.raises(SystemExit) as exc:
        run.guard_run_dir(tmp_path / "other_run")
    assert exc.value.code == 2


def test_guard_checks_database_path_separately(monkeypatch):
    """库和向量库是同一条约束的两半，不能因为另一半还能拦住就搞成一半失效。"""
    from app.config import settings

    inside = Path(settings.chroma_path).parent
    monkeypatch.setattr(settings, "database_url", "sqlite:///D:/not-the-run-dir/evokb.db")
    with pytest.raises(SystemExit):
        run.guard_run_dir(inside)


def test_guard_checks_chroma_path_separately(monkeypatch):
    from app.config import settings

    inside = Path(settings.database_url.split("sqlite:///", 1)[-1]).parent
    monkeypatch.setattr(settings, "chroma_path",
                        (inside.parent / "outside_chroma").as_posix())
    with pytest.raises(SystemExit):
        run.guard_run_dir(inside)


def test_parse_args_defaults_and_lists():
    args = run.parse_args([])
    assert args.groups == "A"
    assert args.seeds == "42"
    assert args.phase == "all"
    assert args.split == "test"

    args = run.parse_args([
        "--groups", "A,C-auto", "--seeds", "42,43", "--limit", "10",
        "--split", "learn", "--phase", "setup,learn", "--review-policy", "oracle",
    ])
    assert args.groups == "A,C-auto"
    assert args.seeds == "42,43"
    assert args.limit == 10
    assert args.phase == "setup,learn"
    assert args.review_policy == "oracle"


def test_usage_meter_sums_token_usage():
    meter = run.UsageMeter()

    class Resp:
        def __init__(self, prompt, completion):
            self.llm_output = {"token_usage": {"prompt_tokens": prompt,
                                               "completion_tokens": completion}}

    meter.handler.on_llm_end(Resp(10, 5))
    meter.handler.on_llm_end(Resp(3, 1))
    assert meter.snapshot() == {"llm_calls": 2, "prompt_tokens": 13, "completion_tokens": 6}

    before = meter.snapshot()
    meter.handler.on_llm_end(Resp(2, 2))
    assert meter.delta(before) == {"llm_calls": 1, "prompt_tokens": 2, "completion_tokens": 2}


def test_usage_meter_tolerates_missing_usage():
    """有些回调（缓存命中、流式结束）没有 token_usage，不能因此把整轮实验打挂。"""
    meter = run.UsageMeter()

    class Resp:
        llm_output = None

    meter.handler.on_llm_end(Resp())
    assert meter.snapshot()["llm_calls"] == 1
    assert meter.snapshot()["prompt_tokens"] == 0


def test_get_llm_carries_registered_usage_handler():
    from app.llm import client

    meter = run.UsageMeter()
    client.clear_usage_handlers()
    try:
        client.register_usage_handler(meter.handler)
        client.register_usage_handler(meter.handler)  # 重复注册只算一次
        assert client.get_usage_handlers() == [meter.handler]
        assert meter.handler in client.get_llm().callbacks
    finally:
        client.clear_usage_handlers()
    assert client.get_usage_handlers() == []


def test_phases_constant_matches_help():
    assert run.PHASES == ("setup", "learn", "inject", "eval")


def test_save_json_survives_transient_permission_error(tmp_path, monkeypatch):
    """D32 实测：C-auto 两组在最后落盘时 WinError 5（目标 JSON 被杀软短暂占住）→ 整轮作废。"""
    import os as os_mod

    target = tmp_path / "x.json"
    real_replace = os_mod.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(13, "拒绝访问")
        return real_replace(src, dst)

    monkeypatch.setattr(run.os, "replace", flaky)
    run.save_json(target, {"a": 1, "中文": "ok"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1, "中文": "ok"}
    assert calls["n"] == 3
    assert not list(tmp_path.glob("*.tmp"))


def test_save_json_falls_back_when_repeatedly_blocked(tmp_path, monkeypatch):
    """一直拒绝访问时退而直接写目标文件：宁可丢原子性，也不能让整轮实验作废。"""
    target = tmp_path / "x.json"

    def always_blocked(src, dst):
        raise PermissionError(13, "拒绝访问")

    monkeypatch.setattr(run.os, "replace", always_blocked)
    run.save_json(target, {"b": 2})
    assert json.loads(target.read_text(encoding="utf-8")) == {"b": 2}
    assert not list(tmp_path.glob("*.tmp"))