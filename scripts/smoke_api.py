#!/usr/bin/env python3
"""冒烟测试：起一个真实的 API 服务，验证「嵌入模型只加载一次」

做法：
  - 把真实的数据库和向量库复制到临时目录，服务只用副本——不碰真实数据，也不往真实库里写问答记录
  - 子进程里跑 uvicorn（和线上一样走 lifespan 预加载）
  - 问的都是之前问过的问题，走 LLM 缓存，不花钱也不依赖网络

怎么判断「只加载了一次」：
  请求耗时分不出来——重复加载一次只要 1–4 秒（只有进程第一次要 40+ 秒），和正常波动混在一起。
  所以去数服务日志里「加载嵌入模型 <模型名>」出现了几次：
  预加载 1 次，之后无论来多少请求都不该再增加。

通过条件：
  - 日志里「加载嵌入模型」恰好 1 次，且出现在启动阶段（第一个请求之前）
  - 服务一就绪，第一个请求就不再有几十秒的停顿（阈值 8 秒）
  - 并发请求全部成功（共享引擎在多线程下没问题）
  - 答案状态正确：可答题 full，不可答题 none

页面部分（同一个真实服务）：
  - 页面脚本在「项目根不在 sys.path」的环境里也能 import（Streamlit 运行时就是这样）
  - 问答页用真实客户端打真实后端：可答题显示「完整回答」+ 答案 + 引用，不可答题显示缺口
  - 真正的 `streamlit run` 能起来，健康检查和首页都是 200

用法: python scripts/smoke_api.py
"""

import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import settings  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

READY_TIMEOUT = 300  # 秒；含冷加载嵌入模型
MAX_REQUEST_SECONDS = 8  # 只用来抓「首个请求要等几十秒冷加载」；重复加载靠数日志抓

ANSWERABLE = ["一线城市员工住宿标准是多少？", "年假有几天？", "密码多少天需要更换一次？"]
UNANSWERABLE = "公司年会在哪里举办？"

failures = []


def check(label, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {label}{(' — ' + str(detail)) if detail else ''}")
    if not ok:
        failures.append(label)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def kill_tree(proc: subprocess.Popen) -> None:
    """杀掉整个进程树（Windows 上 terminate 只杀得掉父进程）"""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, check=False)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def wait_until(url: str, proc: subprocess.Popen, log: Path, timeout: float) -> float:
    """轮询直到 url 返回 200；子进程提前退出就立刻报错。返回等待秒数。"""
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        if proc.poll() is not None:
            tail = log.read_text(encoding="utf-8", errors="replace")[-1500:]
            raise RuntimeError(f"服务提前退出（exit={proc.returncode}）：\n{tail}")
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return time.perf_counter() - start
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise TimeoutError(f"{timeout}s 内服务没有就绪：{url}")


# app/llm/client.py 每次真正加载模型时写的那一行。关键词必须带上模型名：
# 启动日志里还有一句「预加载嵌入模型…」，光搜「加载嵌入模型」会把它也数进去（一次加载数成两次）
LOAD_LINE = f"加载嵌入模型 {settings.embedding_model}"


def load_lines(log: Path) -> list:
    text = log.read_text(encoding="utf-8", errors="replace")
    return [line.strip() for line in text.splitlines() if LOAD_LINE in line]


def first_kb_id(db_path: Path) -> str:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("select id from knowledge_bases limit 1").fetchone()
    if not row:
        raise RuntimeError("副本库里没有知识库，先运行 scripts/upload_corpus.py")
    return row[0]


def ask(base: str, kb_id: str, question: str):
    start = time.perf_counter()
    resp = httpx.post(f"{base}/api/ask", json={"kb_id": kb_id, "question": question},
                      timeout=120)
    return resp, time.perf_counter() - start


def start_api(workdir: Path):
    """用数据库 / 向量库的副本起服务。返回 (进程, 地址, 就绪耗时, kb_id, 日志文件)"""
    db_src = Path(settings.database_url.split("///", 1)[1])
    db_copy = workdir / "copy.db"
    shutil.copy(db_src, db_copy)
    chroma_copy = workdir / "chroma"
    shutil.copytree(settings.chroma_path, chroma_copy)

    port = free_port()
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{db_copy.as_posix()}",
        "CHROMA_PATH": chroma_copy.as_posix(),
        "UPLOAD_DIR": (workdir / "uploads").as_posix(),
        "HF_HUB_OFFLINE": "1",
        "PRELOAD_MODELS": "true",
        "PYTHONIOENCODING": "utf-8",
    }
    log = workdir / "api.log"
    with log.open("wb") as fh:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port),
             "--log-level", "info"],
            cwd=_PROJECT_ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    ready = wait_until(f"{base}/api/health", proc, log, READY_TIMEOUT)
    return proc, base, ready, first_kb_id(db_copy), log


UI_HOME = _PROJECT_ROOT / "ui" / "app.py"
UI_PAGE = _PROJECT_ROOT / "ui" / "pages" / "1_问答.py"


def ui_checks(base: str, kb_id: str, workdir: Path) -> None:
    from streamlit.testing.v1 import AppTest  # 只在要测页面时才导入

    env = {**os.environ, "EVOKB_API_URL": base, "PYTHONIOENCODING": "utf-8"}
    env.pop("PYTHONPATH", None)  # 不能靠 PYTHONPATH 把项目根带进去，否则测不出导入问题

    # A) 页面脚本独立运行（cwd 在项目外，sys.path[0] 是脚本所在目录）也能 import
    for script in (UI_HOME, UI_PAGE):
        out = subprocess.run([sys.executable, str(script)], cwd=workdir, env=env, timeout=120,
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        output = out.stdout + out.stderr
        bad = [w for w in ("Traceback", "ModuleNotFoundError", "ImportError") if w in output]
        check(f"页面脚本能独立导入（cwd 在项目外）：{script.name}",
              out.returncode == 0 and not bad, f"exit={out.returncode} {bad or ''}")

    # B) 问答页用真实客户端打真实后端
    previous = os.environ.get("EVOKB_API_URL")
    os.environ["EVOKB_API_URL"] = base
    try:
        at = AppTest.from_file(str(UI_PAGE), default_timeout=120).run()
        options = at.sidebar.selectbox(key="kb").options if not at.exception else []
        check("问答页加载无异常，能列出知识库", not at.exception and len(options) >= 1,
              f"知识库选项 {options}")

        at.sidebar.selectbox(key="kb").select(kb_id)
        at.chat_input[0].set_value(ANSWERABLE[0]).run()
        md = [m.value for m in at.markdown]
        check("可答题：页面显示「完整回答」徽章、答案和引用",
              not at.exception and any(t.startswith(":green[") for t in md)
              and any("500" in t for t in md) and len(at.expander) >= 1,
              f"异常={[e.value for e in at.exception]} 引用数={len(at.expander)}")

        at.chat_input[0].set_value(UNANSWERABLE).run()
        md = [m.value for m in at.markdown]
        captions = [c.value for c in at.caption]
        check("不可答题：页面显示缺口（红色徽章 + 缺口提示）",
              not at.exception and any(t.startswith(":red[") for t in md)
              and any("已标记为知识缺口" in c for c in captions),
              f"异常={[e.value for e in at.exception]}")
    finally:
        if previous is None:
            os.environ.pop("EVOKB_API_URL", None)
        else:
            os.environ["EVOKB_API_URL"] = previous

    # C) 真正的 streamlit run 能起来
    port = free_port()
    log = workdir / "streamlit.log"
    with log.open("wb") as fh:
        sproc = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", str(UI_HOME), "--server.headless", "true",
             "--server.port", str(port), "--browser.gatherUsageStats", "false"],
            cwd=workdir, env=env, stdout=fh, stderr=subprocess.STDOUT)
    try:
        wait_until(f"http://127.0.0.1:{port}/_stcore/health", sproc, log, 90)
        root = httpx.get(f"http://127.0.0.1:{port}/", timeout=10)
        check("streamlit run 能启动，健康检查与首页都是 200", root.status_code == 200,
              f"首页 HTTP {root.status_code}")
    except (RuntimeError, TimeoutError, httpx.HTTPError) as e:
        check("streamlit run 能启动，健康检查与首页都是 200", False, f"{type(e).__name__}: {e}")
    finally:
        kill_tree(sproc)


def main():
    workdir = Path(tempfile.mkdtemp(prefix="evokb-smoke-"))
    proc = None
    try:
        print("启动服务（含启动时预加载嵌入模型）…")
        proc, base, ready, kb_id, log = start_api(workdir)
        print(f"服务就绪：{base} | 启动到可访问用时 {ready:.1f}s（其中包含预加载模型）\n")

        at_ready = load_lines(log)
        check("启动阶段已预加载嵌入模型（第一个请求之前就加载好了）", len(at_ready) == 1,
              f"启动日志里加载了 {len(at_ready)} 次：{at_ready}")
        check("health 正常", httpx.get(f"{base}/api/health", timeout=5).json()["status"] == "ok")

        # 1) 串行请求：每个都应该很快——模型已经在启动时加载好了
        for q in ANSWERABLE:
            resp, secs = ask(base, kb_id, q)
            body = resp.json() if resp.status_code == 200 else {}
            check(f"可答题 full 且很快：{q}",
                  resp.status_code == 200 and body.get("answer_status") == "full"
                  and body.get("citations") and secs < MAX_REQUEST_SECONDS,
                  f"HTTP {resp.status_code} 状态={body.get('answer_status')} {secs:.2f}s")

        resp, secs = ask(base, kb_id, UNANSWERABLE)
        body = resp.json() if resp.status_code == 200 else {}
        check(f"不可答题 none 且很快：{UNANSWERABLE}",
              resp.status_code == 200 and body.get("answer_status") == "none"
              and body.get("is_gap") is True and secs < MAX_REQUEST_SECONDS,
              f"HTTP {resp.status_code} 状态={body.get('answer_status')} {secs:.2f}s")

        # 2) 并发请求：共享引擎在线程池里不出问题，也没有谁在重复加载模型
        questions = (ANSWERABLE + [UNANSWERABLE]) * 2  # 8 个并发
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda q: ask(base, kb_id, q), questions))
        total = time.perf_counter() - start
        statuses = [r.status_code for r, _ in results]
        check("8 个并发请求全部成功", all(s == 200 for s in statuses), f"状态码 {statuses}")
        check("并发总耗时没有被重复加载拖垮", total < MAX_REQUEST_SECONDS * 2,
              f"总计 {total:.2f}s，最慢单个 {max(s for _, s in results):.2f}s")
        total = load_lines(log)
        check("处理完 12 个请求后嵌入模型仍然只加载过 1 次（没有重复加载）", len(total) == 1,
              f"日志里共加载 {len(total)} 次：{total}")

        print("\n--- 页面 ---")
        ui_checks(base, kb_id, workdir)
    except Exception as e:  # noqa: BLE001 —— 冒烟脚本要把任何失败原因打出来
        check("冒烟流程没有异常", False, f"{type(e).__name__}: {e}")
    finally:
        if proc is not None:
            kill_tree(proc)
        shutil.rmtree(workdir, ignore_errors=True)

    print("\n" + "=" * 70)
    print("结论：" + ("冒烟通过（API + 页面）" if not failures else f"{len(failures)} 项失败"))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
