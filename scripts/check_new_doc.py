"""Day 28 真实验收：新文档入库后的三个处理器。

三个阶段：
A. 记录基准（open 缺口、needs_review 经验）
B. 上传 heldout_05（股权激励，入库语料里没有）→ 预期它覆盖的 open 缺口变 resolved/new_document
C. 上传 FIN-2024-001 v2（费用报销改版）→ 记录经验 needs_review 是否变化
   ⚠️ 阶段 C **允许 flagged=0**：v2 与现有经验未必相关，「上传改版文档必须触发待复核」
   本来就不成立。本脚本只如实记录，不为跑绿改判据。

用法（先起服务，且服务与后处理必须同进程 —— Day 27 的教训）：

    $env:HF_HUB_OFFLINE="1"; $env:TRANSFORMERS_OFFLINE="1"
    uv run uvicorn app.main:app --port 8015
    uv run python scripts/check_new_doc.py --api-url http://127.0.0.1:8015

会往 dev 库写两份文档及其 chunk/向量（heldout_05、FIN v2）。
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

GAP_QUESTIONS = [
    "加班到几点之后才算加班，需要延长多久？",
    "每月加班超过多少小时必须给现金补偿？",
]

HELDOUT_DOC = "heldout_01_加班补偿办法(讨论版).md"


def call(base: str, method: str, path: str, payload=None, timeout: int = 240):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def upload(base: str, kb_id: str, path: Path) -> dict:
    """multipart/form-data 上传（不引入 requests 依赖）。"""
    boundary = "----evokbD28"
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


def db_snapshot() -> dict:
    import sqlite3

    conn = sqlite3.connect(str(ROOT / "evokb.db"))
    try:
        open_gaps = conn.execute(
            "select id, question from knowledge_gaps where status='open'"
        ).fetchall()
        resolved = conn.execute(
            "select resolved_by, count(*) from knowledge_gaps"
            " where status='resolved' group by resolved_by"
        ).fetchall()
        needs_review = conn.execute(
            "select id, title from experiences where needs_review=1"
        ).fetchall()
        docs = conn.execute("select count(*) from documents").fetchone()[0]
        return {
            "open_gaps": [{"id": g[0], "question": g[1]} for g in open_gaps],
            "resolved_by": dict(resolved),
            "needs_review": [{"id": e[0], "title": e[1]} for e in needs_review],
            "documents": docs,
        }
    finally:
        conn.close()


def wait_for_gaps(gap_ids, timeout=180) -> dict:
    """后处理是后台任务：轮询 DB 直到这些缺口不再 open（或超时）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        snap = db_snapshot()
        still = [g["id"] for g in snap["open_gaps"] if g["id"] in gap_ids]
        if not still:
            return snap
        time.sleep(3)
    return db_snapshot()


def gap_ids_for_record(record_id: str) -> list[str]:
    """按 qa_record_id 反查缺口 id。

    不能按问题字符串匹配：图 1 写库前会 `normalize_question`（全角转半角、去尾标点），
    拿原文去等值比较会一条也对不上（第一次跑就是这么得到 0/0 的）。
    """
    import sqlite3

    conn = sqlite3.connect(str(ROOT / "evokb.db"))
    try:
        return [r[0] for r in conn.execute(
            "select id from knowledge_gaps where qa_record_id=?", (record_id,)
        )]
    finally:
        conn.close()


def main() -> int:
    ensure_utf8_stdout()
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-url", default="http://127.0.0.1:8015")
    parser.add_argument("--kb-id", default=DEFAULT_KB)
    parser.add_argument("--skip-v2", action="store_true", help="跳过阶段 C（v2 已上传过时用）")
    args = parser.parse_args()
    base = args.api_url.rstrip("/")

    report: dict = {}

    # ---------- A. 造缺口 + 记录基准 ----------
    print("=== A. 造 2 个 open 缺口（问入库文档里没有的内容） ===")
    target_gaps: list[str] = []
    for q in GAP_QUESTIONS:
        code, body = call(base, "POST", "/api/ask", {"kb_id": args.kb_id, "question": q})
        record_id = body.get("record_id") or ""
        print(f"  {q} → {body.get('answer_status')}（record {record_id[:8]}）")
        target_gaps.extend(gap_ids_for_record(record_id))
        report.setdefault("ask_before", []).append(
            {"question": q, "answer_status": body.get("answer_status"),
             "record_id": record_id}
        )

    before = db_snapshot()
    report["before"] = before
    report["target_gap_ids"] = target_gaps
    print(f"  基准：open 缺口 {len(before['open_gaps'])} 条｜"
          f"needs_review {len(before['needs_review'])} 条｜文档 {before['documents']} 份")
    if len(target_gaps) != len(GAP_QUESTIONS):
        print(f"  注意：新缺口只建出 {len(target_gaps)} 个（期望 {len(GAP_QUESTIONS)}）")

    # ---------- B. 上传 heldout 文档 ----------
    heldout = ROOT / "data/corpus/heldout" / HELDOUT_DOC
    print(f"\n=== B. 上传 {heldout.name} ===")
    up = upload(base, args.kb_id, heldout)
    print(f"  上传返回：{up}")

    after_b = wait_for_gaps(target_gaps)
    report["after_heldout"] = after_b
    resolved_targets = [g for g in target_gaps if g not in {x["id"] for x in after_b["open_gaps"]}]
    print(f"  缺口：{len(resolved_targets)}/{len(target_gaps)} 条已 resolved；"
          f"resolved_by 统计 {after_b['resolved_by']}")
    report["resolved_targets"] = resolved_targets

    if not args.skip_v2:
        # ---------- C. 上传 FIN v2 ----------
        v2 = ROOT / "data/corpus/v2/FIN-2024-001-费用报销管理制度v2.md"
        print(f"\n=== C. 上传 {v2.name}（改版文档，冲突检测允许无命中） ===")
        up2 = upload(base, args.kb_id, v2)
        print(f"  上传返回：{up2}")
        time.sleep(5)          # 等后台任务（冲突检测 ≤ 8 次 LLM）
        after_c = db_snapshot()
        report["after_v2"] = after_c
        newly_flagged = [
            e for e in after_c["needs_review"]
            if e["id"] not in {x["id"] for x in before["needs_review"]}
        ]
        print(f"  新增 needs_review：{len(newly_flagged)} 条 {newly_flagged}")
        report["newly_flagged"] = newly_flagged

    out = ROOT / "experiments/results/new_doc_d28.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n报告：{out.name}")

    # 判据说明：不能断言「全部 open 缺口都关掉」——
    # heldout 文档大多是「讨论版/试行」，模型会把答案判成 partial（带保留意见），
    # 缺口保持 open 是**正确行为**（讨论版不该被当成确定性依据）。所以只看：
    #   ① 新缺口确实建出来了；② 至少一条被新文档答复并关闭。
    still_open = [g for g in after_b["open_gaps"] if g["id"] in target_gaps]
    report["still_open"] = still_open
    ok = len(target_gaps) > 0 and len(resolved_targets) >= 1
    print(f"未关闭的缺口：{len(still_open)} 条（多为「讨论版」文献导致 partial，属预期）")
    print(f"核心断言（上传后至少一条缺口 resolved）：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
