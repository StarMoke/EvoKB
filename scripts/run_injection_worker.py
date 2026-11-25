"""回灌 worker 的命令行入口（Day 26）。

两种用法：

    uv run python scripts/run_injection_worker.py --once     # 跑一遍当前积压就退出（验收/排障用）
    uv run python scripts/run_injection_worker.py            # 常驻轮询（默认 5 秒一次）

**为什么不放进 FastAPI 的 lifespan**：
worker 是同步阻塞的（Chroma 写入 + LLM 重问缺口，一条任务可能十几秒），
放进 web 进程会和请求抢 GIL、还会在 SQLite 上叠写锁；
而且 `TestClient(app)` 的每个用例都会顺带起一个线程，测试会变得不可靠。
Day 28 做异步化时再决定常驻形态。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.session import SessionLocal  # noqa: E402
from app.injection.worker import process_pending_tasks  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402


def run_once() -> bool:
    """跑一遍积压，返回「这轮有没有干活」。"""
    stats = process_pending_tasks(session_factory=SessionLocal)
    if any(stats.values()):
        print(f"回灌统计：{stats}", flush=True)
        return True
    return False


def main() -> int:
    ensure_utf8_stdout()
    parser = argparse.ArgumentParser(description="EvoKB 回灌 worker")
    parser.add_argument("--once", action="store_true", help="跑一遍就退出")
    parser.add_argument("--interval", type=int, default=5, help="轮询间隔（秒）")
    args = parser.parse_args()

    if args.once:
        run_once()
        return 0

    print(f"回灌 worker 启动，每 {args.interval}s 轮询一次（Ctrl+C 退出）", flush=True)
    try:
        while True:
            run_once()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("已停止", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
