"""Day 29 真实验收：上传 3 份 v2，检查「只标变化的小节」并对照 MANIFEST。

预期（实施计划 Day 29 / MANIFEST §4）：v2 实质改动处数
    HR-2024-001 13 / HR-2024-003 10 / FIN-2024-001 15

⚠️ 这是**改动处数**，不等于 chunk 数：一处改动可能落在同一 chunk 内，也可能让某小节
拆分数变化而多标几个。脚本只如实记录实测值，**不为对齐数字调判据**。

用法（先起服务；后处理与提问同进程 —— Day 27 的 Chroma 跨进程教训）：

    $env:HF_HUB_OFFLINE="1"; $env:TRANSFORMERS_OFFLINE="1"
    uv run uvicorn app.main:app --port 8016
    uv run python scripts/check_stale_docs.py --api-url http://127.0.0.1:8016
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_KB = "3218b7fe-cb18-44b7-a9e4-48b748f0950d"

V2_DOCS = [
    ("HR-2024-001", ROOT / "data/corpus/v2/HR-2024-001-差旅管理制度v2.md", 13),
    ("HR-2024-003", ROOT / "data/corpus/v2/HR-2024-003-请假考勤管理制度v2.md", 10),
    ("FIN-2024-001", ROOT / "data/corpus/v2/FIN-2024-001-费用报销管理制度v2.md", 15),
]


def upload(base: str, kb_id: str, path: Path) -> dict:
    boundary = "----evokbD29"
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    body = bytearray()
    body += f"--{boundary}\r\n".encode()
    body += (
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode()
    body += path.read_bytes()
    body += f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{base}/api/kb/{kb_id}/documents", data=bytes(body), method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as resp:
        out = json.loads(resp.read().decode())
    out["elapsed"] = round(time.time() - t0, 1)
    return out


def query(sql: str, params: tuple = ()):
    import sqlite3

    conn = sqlite3.connect(str(ROOT / "evokb.db"))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def snapshot() -> dict:
    return {
        "documents": query("select count(*) from documents")[0][0],
        "chunks": query("select count(*) from chunks")[0][0],
        "active": query("select count(*) from chunks where status='active'")[0][0],
        "pending": query(
            "select count(*) from chunks where status='pending_review'"
        )[0][0],
        "needs_review": [
            {"id": r[0], "title": r[1]}
            for r in query(
                "select id, title from experiences where needs_review=1"
            )
        ],
    }


def wait_for_stale(doc_key: str, timeout=180) -> int:
    """等过时判断跑完：该 doc_key 的旧版出现 pending_review chunk。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = query(
            "select count(*) from chunks ch join documents d on d.id=ch.document_id"
            " where d.doc_key=? and d.version=1 and ch.status='pending_review'",
            (doc_key,),
        )
        if rows[0][0] > 0:
            return rows[0][0]
        time.sleep(3)
    return 0


def changed_detail(doc_key: str) -> list:
    return [
        {"header_path": r[0], "content_head": (r[1] or "")[:60], "status": r[2]}
        for r in query(
            "select ch.header_path, ch.content, ch.status from chunks ch"
            " join documents d on d.id=ch.document_id"
            " where d.doc_key=? and d.version=1 order by ch.sequence",
            (doc_key,),
        )
    ]


def main() -> int:
    ensure_utf8_stdout()
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-url", default="http://127.0.0.1:8016")
    parser.add_argument("--kb-id", default=DEFAULT_KB)
    args = parser.parse_args()
    base = args.api_url.rstrip("/")

    with urllib.request.urlopen(f"{base}/api/health", timeout=10) as resp:
        if resp.status != 200:
            print("服务不可用")
            return 2

    before = snapshot()
    print(
        f"基线：文档 {before['documents']}｜chunk {before['chunks']}"
        f"（active {before['active']}）｜待复核经验 {len(before['needs_review'])}"
    )

    report = {"before": before, "docs": []}
    for doc_key, path, expected in V2_DOCS:
        print(f"\n=== 上传 {path.name}（MANIFEST 预期 {expected} 处改动）===")
        up = upload(base, args.kb_id, path)
        print(f"  上传返回：{up}")
        changed = wait_for_stale(doc_key)
        detail = changed_detail(doc_key)
        marked = [d for d in detail if d["status"] == "pending_review"]
        after = snapshot()
        print(f"  旧版 chunk {len(detail)} 个，其中标 pending_review {changed} 个")
        for d in marked:
            print(f"    · {d['header_path']}  |  {d['content_head']}")
        print(f"  累计待复核经验 {len(after['needs_review'])} 条")
        report["docs"].append({
            "doc_key": doc_key,
            "file": path.name,
            "expected_changes": expected,
            "chunks_total_v1": len(detail),
            "chunks_flagged": changed,
            "flagged_sections": [d["header_path"] for d in marked],
            "experiences_needs_review": after["needs_review"],
        })

    after = snapshot()
    report["after"] = after
    print(
        f"\n合计：文档 {after['documents']}｜chunk {after['chunks']}"
        f"（active {after['active']} / pending_review {after['pending']}）"
        f"｜待复核经验 {len(after['needs_review'])}"
    )
    for exp in after["needs_review"]:
        print(f"  - {exp['id'][:8]} {exp['title']}")

    out = ROOT / "experiments/results/stale_docs_d29.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # 断言：每份 v2 都「不是整篇过时」，且确实标了东西
    ok = all(
        0 < d["chunks_flagged"] < d["chunks_total_v1"] for d in report["docs"]
    )
    print(f"\n核心断言（每份都标记了变化小节，但不是整篇）：{'PASS' if ok else 'FAIL'}")
    print(f"报告：{out.name}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
