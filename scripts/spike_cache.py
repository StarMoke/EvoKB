#!/usr/bin/env python3
"""Spike：LLM 缓存对「结构化输出」是否生效（Day 7.5 只验证过普通调用）

结构化输出（function_calling）会把 tools 参数一起传给模型，缓存键里要包含它才不会串。要验证：
  1. 第一次调用写入缓存（行数 +1），第二次相同调用命中（行数不变、耗时极短、结果一致）
  2. 换一个 prompt 不命中（行数 +1）——缓存不会把不同问题答成同一个
  3. 换一种结构化方法（json_mode）也不会命中 function_calling 的缓存
全程用临时缓存文件，不碰项目里的缓存。

用法: python scripts/spike_cache.py
"""

import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from langchain_core.globals import set_llm_cache  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from app.config import settings  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


class Answer(BaseModel):
    city_level: str
    price_yuan: int


PROMPT_A = "一线城市员工住宿标准是 500 元/晚。请输出 JSON：city_level 和 price_yuan。"
PROMPT_B = "新一线城市员工住宿标准是 400 元/晚。请输出 JSON：city_level 和 price_yuan。"

failures = []


def check(label, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {label}{(' — ' + str(detail)) if detail else ''}")
    if not ok:
        failures.append(label)


def cache_rows(path: Path) -> int:
    if not path.exists():
        return 0
    with sqlite3.connect(path) as conn:
        tables = [r[0] for r in conn.execute(
            "select name from sqlite_master where type='table'")]
        return sum(conn.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables)


def timed(fn):
    start = time.perf_counter()
    out = fn()
    return out, time.perf_counter() - start


def main():
    tmp = Path(tempfile.mkdtemp(prefix="evokb-spike-cache-"))
    cache_file = tmp / "cache.db"
    try:
        set_llm_cache(None)
        settings.llm_cache_enabled = True
        settings.llm_cache_path = cache_file.as_posix()

        from app.llm.client import get_llm  # 在改完配置后再导入 / 创建

        fc = get_llm().with_structured_output(Answer, method="function_calling")
        js = get_llm().with_structured_output(Answer, method="json_mode")

        check("起始缓存为空", cache_rows(cache_file) == 0)

        a1, t1 = timed(lambda: fc.invoke(PROMPT_A))
        rows1 = cache_rows(cache_file)
        check("第一次调用：真实请求并写入缓存", rows1 == 1 and t1 > 0.2,
              f"行数={rows1} 耗时={t1:.2f}s")

        a2, t2 = timed(lambda: fc.invoke(PROMPT_A))
        rows2 = cache_rows(cache_file)
        check("第二次相同调用：命中缓存（行数不变）", rows2 == rows1, f"行数={rows2}")
        check("第二次相同调用：耗时极短（没走网络）", t2 < 0.2 and t2 < t1 / 3,
              f"{t2 * 1000:.0f}ms vs 第一次 {t1 * 1000:.0f}ms")
        check("第二次相同调用：结果一致", a1 == a2, a2)

        _, _ = timed(lambda: fc.invoke(PROMPT_B))
        rows3 = cache_rows(cache_file)
        check("换一个 prompt：不命中（行数 +1）", rows3 == rows2 + 1, f"行数={rows3}")

        _, _ = timed(lambda: js.invoke(PROMPT_A))
        rows4 = cache_rows(cache_file)
        check("同一 prompt 换 json_mode：不串到 function_calling 的缓存（行数 +1）",
              rows4 == rows3 + 1, f"行数={rows4}")
    finally:
        set_llm_cache(None)
        shutil.rmtree(tmp, ignore_errors=True)

    print("=" * 70)
    summary = "缓存对结构化输出生效，且不会串" if not failures else f"{len(failures)} 项失败"
    print("结论：" + summary)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
