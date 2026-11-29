#!/usr/bin/env python3
"""Day 31 · 五组对照实验框架（一组一进程 / 独立库 / 结果自己存文件）。

用法（PowerShell）：

    uv run python experiments/run.py --groups A,D --seeds 42 --limit 10 --split learn
    uv run python experiments/run.py --groups A --seeds 42,43,44            # 全量 + 3 次重复
    uv run python experiments/run.py --groups C --seeds 42 --phase setup,learn
    uv run python experiments/run.py --groups C --seeds 42 --phase inject,eval

## 为什么不复用 `experiments/eval_baseline.py`

Day 9 的脚本只跑「一个静态库」，没有交互。Day 31 要的是「模拟用户跑一遍学习集
（提问 → 纠正 → 预审 → 审核 → 回灌），再在测试集上评估」。判分口径直接复用
`experiments/judging.py`（与 Day 9 同一个 judge_version），这边只管流程。

## 三个必须守住的约束

1. **一组一进程**。`get_engine()` / `get_vector_store()` 是进程内单例，存储位置在 import
   时就定死了（Day 8.7 的已知行为）。同一个进程里换组只会继续读写上一个库。
   所以父进程只负责给每组开子进程 + 传环境变量（`DATABASE_URL` / `CHROMA_PATH` / `UPLOAD_DIR`）。
2. **不碰开发库**。启动时断言路径落在本次 run 目录里，且不是项目根下的 `evokb.db` / `chroma_data`。
3. **结果自己落盘**。不读 `qa_records` 做事后统计——那里混着多代判定口径（§9.7）。

## 回灌发生在同一个进程里

Chroma 的 HNSW 是进程内缓存（ADR 0012）：worker 进程写的经验，常驻 API 进程看不见。
本框架在**学习阶段结束时、同一个进程里**调 `process_pending_tasks()`，所以「回灌后重问」
看到的是最新集合。C 组人工审核后要单独跑 `--phase inject,eval` → 新进程重新打开同一个
Chroma 目录，能看到之前写入的经验（HNSW 只是缓存，持久化数据在磁盘上）。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RUN_ROOT_DEFAULT = ROOT / "experiments" / "runs" / "day31"
RESULTS = ROOT / "experiments" / "results"
CORPUS_INGEST = ROOT / "data" / "corpus" / "ingest"
CORPUS_HELDOUT = ROOT / "data" / "corpus" / "heldout"

PHASES = ("setup", "learn", "inject", "eval")


# ---------------------------------------------------------------- 子进程编排


def child_env(run_dir: Path, group: str, seed: int, base: dict) -> dict:
    """交给子进程的环境：所有存储位置都指向这一组的独立目录。"""
    env = dict(base)
    env["EVOKB_EXP_CHILD"] = "1"
    env["EVOKB_EXP_GROUP"] = group
    env["EVOKB_EXP_SEED"] = str(seed)
    env["EVOKB_EXP_RUN_DIR"] = run_dir.as_posix()
    env["DATABASE_URL"] = f"sqlite:///{(run_dir / 'evokb.db').as_posix()}"
    env["CHROMA_PATH"] = (run_dir / "chroma").as_posix()
    env["UPLOAD_DIR"] = (run_dir / "uploads").as_posix()
    # LLM 缓存共享：temperature=0 下同样的 prompt 结果一样，共享只省钱不改结论
    env.setdefault("LLM_CACHE_PATH", (RUN_ROOT_DEFAULT / "_cache" / "llm_cache.db").as_posix())
    env.setdefault("PRELOAD_MODELS", "false")
    return env


def spawn_children(args) -> int:
    groups = [g.strip() for g in args.groups.split(",") if g.strip()]
    seeds = [int(s) for s in args.seeds.split(",") if s.strip()]
    run_root = Path(args.run_root)
    failures = []
    for group in groups:
        for seed in seeds:
            run_dir = run_root / f"{group}_s{seed}"
            cmd = [
                sys.executable, str(Path(__file__).resolve()),
                "--groups", group, "--seeds", str(seed), "--phase", args.phase,
                "--split", args.split, "--run-root", args.run_root,
                "--child",
            ]
            if args.limit:
                cmd += ["--limit", str(args.limit)]
            if args.review_policy:
                cmd += ["--review-policy", args.review_policy]
            if args.no_clean:
                cmd.append("--no-clean")
            if args.confirm_final:
                cmd.append("--confirm-final")
            if args.out_suffix:
                cmd += ["--out-suffix", args.out_suffix]
            print(f"\n{'=' * 82}\n[{group} seed={seed}] 子进程启动"
                  f" → {run_dir.relative_to(ROOT)}\n{'=' * 82}")
            started = time.perf_counter()
            env = child_env(run_dir, group, seed, os.environ.copy())
            proc = subprocess.run(cmd, env=env, cwd=ROOT)
            cost = time.perf_counter() - started
            if proc.returncode != 0:
                failures.append(f"{group}/seed={seed} (rc={proc.returncode}, {cost:.0f}s)")
            else:
                print(f"[{group} seed={seed}] 完成，用时 {cost:.0f}s")
    if failures:
        print("\n✗ 有子进程失败：")
        for item in failures:
            print(f"    {item}")
        return 1
    return 0


# ---------------------------------------------------------------- 环境守卫


def guard_run_dir(run_dir: Path) -> None:
    """拒绝在开发库 / 开发向量库上跑实验（或指向别的目录）。"""
    from app.config import PROJECT_ROOT, settings

    run = run_dir.resolve().as_posix().lower()
    db_path = settings.database_url.split("sqlite:///", 1)[-1].replace("\\", "/").lower()
    chroma = Path(settings.chroma_path).resolve().as_posix().lower()

    problems = []
    if not db_path.startswith(run):
        problems.append(f"DATABASE_URL 不在 run 目录里：{settings.database_url}")
    if not chroma.startswith(run):
        problems.append(f"CHROMA_PATH 不在 run 目录里：{settings.chroma_path}")
    if db_path == (PROJECT_ROOT / "evokb.db").as_posix().lower():
        problems.append("DATABASE_URL 指向开发库")
    if chroma == (PROJECT_ROOT / "chroma_data").as_posix().lower():
        problems.append("CHROMA_PATH 指向开发向量库")
    if problems:
        print("✗ 拒绝在非独立环境里跑实验（设计文档 §9.7）：")
        for p in problems:
            print(f"    {p}")
        raise SystemExit(2)


# ---------------------------------------------------------------- 状态与结果


def save_json(path: Path, payload: dict) -> None:
    """原子落盘，并对 Windows 的瞬时「拒绝访问」做重试。

    为什么必须重试：D32 跑 12 组时 C-auto 的两组在**最后一步**挂了：
    `PermissionError: [WinError 5] ... .tmp -> x.json`——目标 JSON 刚写完就被
    杀软/索引器短暂占住，POSIX 上不存在的语义在 Windows 上会直接把整轮实验搞挂
    （前面 13/22 轮的问答和纠正都白做）。重试 5 次仍不行就直接写目标文件，
    宁可丢一点原子性，也不要因为落盘让一组实验作废。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(data, encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                path.write_text(data, encoding="utf-8")
                tmp.unlink(missing_ok=True)
                return
            time.sleep(0.2 * (attempt + 1))


def load_state(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"✗ 找不到 {path}，先跑 --phase setup")
    return json.loads(path.read_text(encoding="utf-8"))


class UsageMeter:
    """统计 LLM 调用次数与 token 用量。

    注意：命中 SQLite 缓存时调用次数会算、token 拿不到（缓存只存文本，不存 usage），
    所以「token=0 但 calls>0」说明这次是重跑、吃缓存。首次跑的数字才有参考价值。
    """

    def __init__(self) -> None:
        from langchain_core.callbacks import BaseCallbackHandler

        class _Handler(BaseCallbackHandler):
            def __init__(self, meter) -> None:
                self.meter = meter

            def on_llm_end(self, response, **kwargs):  # noqa: ANN001, ANN003
                self.meter.calls += 1
                usage = (getattr(response, "llm_output", None) or {}).get("token_usage") or {}
                self.meter.prompt_tokens += int(usage.get("prompt_tokens") or 0)
                self.meter.completion_tokens += int(usage.get("completion_tokens") or 0)

        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.handler = _Handler(self)

    def snapshot(self) -> dict:
        return {
            "llm_calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        }

    def delta(self, before: dict) -> dict:
        now = self.snapshot()
        return {k: now[k] - before[k] for k in now}


# ---------------------------------------------------------------- setup


def phase_setup(state: dict, group: dict, args) -> dict:
    from app.db.models import KnowledgeBase
    from app.db.session import SessionLocal
    from app.index.vector_store import get_vector_store
    from app.ingest.loader import ingest_document

    run_dir = Path(state["run_dir"])
    if not args.no_clean:
        shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "uploads").mkdir(exist_ok=True)

    # 建表用 alembic（与线上同一条路径），环境变量已指向本 run 目录
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                   cwd=ROOT, check=True, env=os.environ.copy())

    kb_id = f"kb-exp-{state['group']}-s{state['seed']}"
    db = SessionLocal()
    try:
        db.add(KnowledgeBase(id=kb_id, name=f"实验 {state['group']} seed={state['seed']}"))
        db.commit()
    finally:
        db.close()

    store = get_vector_store()
    documents = []
    for path in sorted(CORPUS_INGEST.glob("*.md")):
        doc_id = ingest_document(kb_id, str(path), path.name)
        chunks = store.add_document_chunks(kb_id, doc_id)
        documents.append({"name": path.name, "doc_id": doc_id, "chunks": chunks})

    state["kb_id"] = kb_id
    state["setup"] = {
        "documents": documents,
        "chunks": sum(d["chunks"] for d in documents),
        "chroma_documents": store.collection_count(kb_id),
    }
    print(f"[setup] {len(documents)} 份 v1 文档 / {state['setup']['chunks']} chunk"
          f"（Chroma {state['setup']['chroma_documents']}）")
    return state


# ---------------------------------------------------------------- learn


def _learn_index() -> dict:
    from experiments.plan import load_learn

    return {item["qid"]: item for item in load_learn()}


def submit_correction(record_id: str, text: str) -> dict:
    """走真实纠正接口（同一个函数），异常不打断整轮。"""
    from fastapi import HTTPException

    from app.api.correct import CorrectRequest, correct

    try:
        resp = correct(record_id, CorrectRequest(correct_answer=text))
    except HTTPException as exc:
        return {"ok": False, "status_code": exc.status_code, "detail": str(exc.detail)}
    except Exception as exc:  # noqa: BLE001 —— 单条失败不该毁掉一整轮实验
        return {"ok": False, "status_code": None, "detail": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "experience_id": resp.experience_id, "created": resp.created,
            "gap_id": resp.gap_id, "status": resp.status}


def candidate_pre_review(experience_id: str) -> dict:
    from app.db.models import Experience
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        exp = db.query(Experience).filter(Experience.id == experience_id).first()
        if exp is None:
            return {}
        return {
            "status": exp.status,
            "pre_review_status": exp.pre_review_status,
            "pre_review_reason": exp.pre_review_reason,
            "relation": exp.relation,
        }
    finally:
        db.close()


def apply_review(action: str, experience_id: str, operator: str, reason: str) -> dict:
    from fastapi import HTTPException

    from app.api.experiences import (
        ApproveRequest,
        RejectRequest,
        approve_candidate,
        reject_candidate,
    )

    try:
        if action == "approve":
            resp = approve_candidate(experience_id, ApproveRequest(operator=operator))
        elif action == "reject":
            resp = reject_candidate(
                experience_id, RejectRequest(operator=operator, reason=reason)
            )
        else:
            return {"action": action, "status": None}
    except HTTPException as exc:
        return {"action": action, "error": exc.status_code, "detail": str(exc.detail)}
    return {"action": action, "status": resp.status}


def b_maintenance(kb_id: str, top_gaps: int) -> dict:
    """B 组：把出现次数最多的 k 个缺口对应的留出文档补进知识库（模拟人工定期补文档）。"""
    from app.db.models import Document, KnowledgeGap
    from app.db.session import SessionLocal
    from app.index.vector_store import get_vector_store
    from app.ingest.loader import ingest_document
    from experiments.plan import find_qid, heldout_prefix, load_learn, question_index

    db = SessionLocal()
    try:
        rows = (
            db.query(KnowledgeGap)
            .filter(KnowledgeGap.kb_id == kb_id, KnowledgeGap.status == "open")
            .all()
        )
        clusters: dict[str, list] = {}
        for row in rows:
            clusters.setdefault(row.cluster_id or row.id, []).append(row)
        ranked = sorted(
            clusters.values(),
            key=lambda group: (-len(group), min(r.created_at or "" for r in group)),
        )
        question_to_qid = question_index(load_learn())
        learn_by_qid = {item["qid"]: item for item in load_learn()}
        existing = {
            d.name for d in db.query(Document).filter(Document.kb_id == kb_id).all()
        }
    finally:
        db.close()

    added, skipped = [], []
    store = get_vector_store()
    for cluster in ranked:
        if len(added) >= top_gaps:
            break
        question = cluster[0].question
        qid = find_qid(question_to_qid, question)
        if qid is None:
            skipped.append({"question": question, "reason": "不是学习集里的原题"})
            continue
        prefix = heldout_prefix(learn_by_qid[qid].get("source_doc", ""))
        if prefix is None:
            skipped.append({"question": question, "reason": "知识点没有留出文档"})
            continue
        matches = sorted(CORPUS_HELDOUT.glob(f"{prefix}_*"))
        if not matches:
            skipped.append({"question": question, "reason": f"找不到 {prefix} 的留出文档"})
            continue
        path = matches[0]
        if path.name in existing:
            skipped.append({"question": question, "reason": "文档已在库里"})
            continue
        doc_id = ingest_document(kb_id, str(path), path.name)
        chunks = store.add_document_chunks(kb_id, doc_id)
        existing.add(path.name)
        added.append({"qid": qid, "document": path.name, "doc_id": doc_id, "chunks": chunks})
    return {"added": added, "skipped": skipped}


def phase_learn(state: dict, group: dict, args) -> dict:
    from app.rag.qa import get_engine
    from experiments.groups import review_action
    from experiments.plan import choose_correction, stratum_of

    engine = get_engine()
    learn = _learn_index()
    plan = state["plan"]
    results_path = Path(state["results_path"])
    payload = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {}
    learning = payload.setdefault("learning", {"rounds": [], "corrections": [], "maintenance": []})
    cursor = int(learning.get("cursor", 0))

    kb_id = state["kb_id"]
    order = plan["order"]
    mm = group.get("manual_maintenance") or {}
    maintenance_on = bool(mm.get("enabled"))
    every = int(mm.get("every_rounds") or 0) if maintenance_on else 0
    top_gaps = int(mm.get("top_gaps") or 0)
    operator = {"approve_all": "no-validation", "review": "auto-prereview"}.get(
        group.get("corrections"), "sim-user"
    )
    if args.review_policy == "oracle" or group.get("review_policy") == "oracle":
        operator = "oracle-reviewer"

    started = time.perf_counter()
    for index in range(cursor, len(order)):
        qid = order[index]
        item = learn[qid]
        res = engine.ask(kb_id, item["question"], top_k=int(group["top_k"]))
        correction = choose_correction(plan, qid, res["answer_status"])
        entry = {
            "round": index + 1,
            "qid": qid,
            "type": item["type"],
            "kp_id": item["kp_id"],
            "question": item["question"],
            "answer_status": res["answer_status"],
            "confidence": res["confidence"],
            "is_gap": res["is_gap"],
            "record_id": res["record_id"],
            "injected_target": qid in plan["wrong_targets"],
            "correction_cid": correction["cid"] if correction else None,
            "submitted": False,
        }

        if correction and group.get("corrections") != "ignore":
            submitted = submit_correction(res["record_id"], correction["correction"])
            correction_log = {
                "round": index + 1,
                "qid": qid,
                "cid": correction["cid"],
                "is_correct": bool(correction["is_correct"]),
                "type": correction["type"],
                "kind": correction.get("kind"),
                "stratum": stratum_of(item),
                "submit": {k: v for k, v in submitted.items() if k != "experience_id"},
                "experience_id": submitted.get("experience_id"),
            }
            if submitted.get("ok") and submitted.get("created"):
                pre = candidate_pre_review(submitted["experience_id"])
                correction_log["pre_review_status"] = pre.get("pre_review_status")
                correction_log["relation"] = pre.get("relation")
                action = review_action(
                    group,
                    is_correct=bool(correction["is_correct"]),
                    pre_review_status=pre.get("pre_review_status"),
                    review_policy=args.review_policy,
                )
                if action in ("approve", "reject"):
                    reason = "预审不通过" if action == "reject" else ""
                    correction_log["review"] = apply_review(
                        action, submitted["experience_id"], operator, reason
                    )
                else:
                    correction_log["review"] = {"action": action}
            else:
                correction_log["review"] = {
                    "action": "not-created" if submitted.get("ok") else "failed"
                }
            entry["submitted"] = bool(submitted.get("ok"))
            learning["corrections"].append(correction_log)

        learning["rounds"].append(entry)
        learning["cursor"] = index + 1

        if every and (index + 1) % every == 0:
            maintenance = b_maintenance(kb_id, top_gaps)
            learning["maintenance"].append({"after_round": index + 1, **maintenance})
            if maintenance["added"]:
                print(f"[learn] 第 {index + 1} 轮后补入 {len(maintenance['added'])} 份留出文档")

        save_json(results_path, payload)
        mark = "◍" if entry["injected_target"] else " "
        print(f"[learn {index + 1:>2}/{len(order)}] {mark} {qid} {item['type']:<10}"
              f" status={res['answer_status']:<7} conf={res['confidence']:>3}"
              f" cid={(correction or {}).get('cid', '-')}")

    learning["elapsed_sec"] = round(time.perf_counter() - started, 1)
    save_json(results_path, payload)
    print(f"[learn] {learning['cursor']}/{len(order)} 题，纠正 {len(learning['corrections'])} 条")
    return payload


# ---------------------------------------------------------------- inject


def phase_inject(state: dict, group: dict, args) -> dict:
    from app.db.models import Experience, InjectionTask
    from app.db.session import SessionLocal
    from app.index.vector_store import EXPERIENCES, get_vector_store
    from app.injection.worker import process_pending_tasks

    results_path = Path(state["results_path"])
    payload = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {}
    learning = payload.get("learning", {})
    corrections_by_exp = {
        log["experience_id"]: log
        for log in learning.get("corrections", [])
        if log.get("experience_id")
    }

    db = SessionLocal()
    try:
        pending_tasks = db.query(InjectionTask).filter(InjectionTask.status == "pending").count()
        candidates = (
            db.query(Experience)
            .filter(Experience.kb_id == state["kb_id"], Experience.status == "candidate")
            .count()
        )
    finally:
        db.close()

    if pending_tasks == 0:
        print(f"[inject] 没有待回灌任务（仍在待审的候选 {candidates} 条）——"
              f"C 组请先在审核台审完，再跑 --phase inject,eval")

    store = get_vector_store()
    stats = process_pending_tasks(session_factory=SessionLocal, vector_store=store)

    db = SessionLocal()
    try:
        rows = db.query(Experience).filter(Experience.kb_id == state["kb_id"]).all()
        by_status: dict[str, int] = {}
        wrong_verified = correct_verified = 0
        for exp in rows:
            by_status[exp.status] = by_status.get(exp.status, 0) + 1
            log = corrections_by_exp.get(exp.id)
            if exp.status != "verified" or not log:
                continue
            # 是「这一条纠正本来对不对」决定错误知识，不看预审结论
            if log.get("is_correct"):
                correct_verified += 1
            else:
                wrong_verified += 1
        task_status: dict[str, int] = {}
        wrong_injected = 0
        for task in db.query(InjectionTask).all():
            task_status[task.status] = task_status.get(task.status, 0) + 1
            log = corrections_by_exp.get(task.experience_id)
            if task.status == "done" and log and not log.get("is_correct"):
                wrong_injected += 1
    finally:
        db.close()

    payload["injection"] = {
        "worker": stats,
        "pending_before": pending_tasks,
        "candidates_left": candidates,
        "experience_vectors": store.collection_count(state["kb_id"], EXPERIENCES),
        "experiences_by_status": by_status,
        "verified_correct": correct_verified,
        "verified_wrong": wrong_verified,
        "wrong_injected": wrong_injected,
        "task_status": task_status,
    }
    save_json(results_path, payload)
    print(f"[inject] worker {stats}｜经验集合 {payload['injection']['experience_vectors']} 条"
          f"｜verified 正确 {correct_verified} / 错误 {wrong_verified}｜任务 {task_status}")
    return payload


# ---------------------------------------------------------------- eval


def eval_split_path(split: str) -> Path:
    from experiments.plan import LEARN_PATH, TEST_PATH

    return LEARN_PATH if split == "learn" else TEST_PATH


def phase_eval(state: dict, group: dict, args) -> dict:
    from app.config import settings
    from app.rag.qa import RULE_VERSION, get_engine
    from experiments.judging import (
        EXPERIMENT_JUDGE_VERSION,
        classify_outcome,
        judge_for_experiment,
        print_table,
        summarize,
    )
    from experiments.plan import load_jsonl

    split = args.split
    out = eval_results_path(state, split, args)
    if split == "test":
        if args.limit:
            raise SystemExit("✗ 带 --limit 是调框架用的，不能跑测试集")
        if not args.confirm_final:
            raise SystemExit(
                "✗ 测试集已定稿，只在最终评估时打开（加 --confirm-final）。"
                "调框架请用 --split learn。"
            )
        if out.exists() and not args.out_suffix:
            raise SystemExit(
                f"✗ {out.relative_to(ROOT)} 已存在，测试集结果不允许覆盖"
                f"（换 --out-suffix 明确新建）"
            )

    items = load_jsonl(eval_split_path(split))
    if split == "learn" and args.limit:
        # 冒烟跑的是「学习集里 seed 打乱后的前 N 题」（与 learn 阶段同一批题），
        # 不能直接切 learn.jsonl 的前 N 行——那是最前面的 N 道可答题，评出来的数字没意义。
        by_qid = {item["qid"]: item for item in items}
        items = [by_qid[qid] for qid in state["plan"]["order"]]

    engine = get_engine()
    records = []
    started = time.perf_counter()
    for i, item in enumerate(items, 1):
        t0 = time.perf_counter()
        res = engine.ask(state["kb_id"], item["question"], top_k=int(group["top_k"]),
                         persist=False, record_gap=False)
        asked_ms = int((time.perf_counter() - t0) * 1000)
        verdict = judge_for_experiment(engine.llm, item, res["answer"])
        outcome = classify_outcome(verdict["correct"], res["answer_status"])
        mark = {"correct": "✓", "refused": "◌", "wrong": "✗", "unjudged": "?"}[outcome]
        records.append({
            "qid": item["qid"],
            "type": item["type"],
            "kp_id": item["kp_id"],
            "variant": item.get("variant"),
            "question": item["question"],
            "standard_answer": item["standard_answer"],
            "answer": res["answer"],
            "answer_status": res["answer_status"],
            "confidence": res["confidence"],
            "is_gap": res["is_gap"],
            "citation_sources": [c.get("source") for c in res["citations"]],
            "citation_docs": sorted({c["doc_name"] for c in res["citations"] if c.get("doc_name")}),
            "citation_experiences": [c.get("experience_id") for c in res["citations"]
                                     if c.get("source") == "experience"],
            "judge": verdict,
            "outcome": outcome,
            "contexts": res.get("contexts") or [],
            "elapsed_ms": asked_ms,
        })
        print(f"[eval {i:>2}/{len(items)}] {mark} {item['qid']} status={res['answer_status']:<7}"
              f" conf={res['confidence']:>3} {asked_ms:>5}ms")

    summary = summarize(records)
    by_variant: dict[str, dict] = {}
    for variant in sorted({r["variant"] for r in records if r["variant"]}):
        rows = [r for r in records if r["variant"] == variant]
        judged = [r for r in rows if r["judge"]["correct"] is not None]
        by_variant[variant] = {
            "total": len(rows),
            "judged": len(judged),
            "correct": sum(1 for r in judged if r["judge"]["correct"]),
            "accuracy": round(sum(1 for r in judged if r["judge"]["correct"]) / len(judged), 4)
            if judged else None,
        }

    payload = {
        "meta": {
            "day": 31,
            "group": state["group"],
            "seed": state["seed"],
            "limit": args.limit,
            "split": split,
            "kb_id": state["kb_id"],
            "judge_version": EXPERIMENT_JUDGE_VERSION,
            "judge_note": (
                "judge-v2：gap 题型允许「拒答」或「与标准答案一致」；Day 9 的 A 组基线用的是 "
                "judge-v1（gap 必须拒答），两组数字不要直接比"
            ),
            "rule_version": RULE_VERSION,
            "database_url": settings.database_url,
            "chroma_path": settings.chroma_path,
            "retrieval_hybrid": settings.retrieval_hybrid,
            "retrieval_include_experiences": settings.retrieval_include_experiences,
            "top_k": int(group["top_k"]),
            "model": settings.llm_model,
            "embedding_model": settings.embedding_model,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "elapsed_sec": round(time.perf_counter() - started, 1),
        },
        "summary": summary,
        "by_variant": by_variant,
        "records": records,
    }
    save_json(out, payload)
    print_table(summary, f"{state['group']} 组（seed={state['seed']}, split={split}）")
    print(f"\n结果已保存：{out.relative_to(ROOT)}")
    return payload


def eval_results_path(state: dict, split: str, args) -> Path:
    suffix = f"_{args.out_suffix}" if args.out_suffix else ""
    limit = f"_limit{args.limit}" if args.limit else ""
    return RESULTS / (
        f"exp_{state['group']}_s{state['seed']}{limit}_eval_{split}{suffix}.json"
    )


def run_results_path(state: dict) -> Path:
    limit = f"_limit{state['limit']}" if state.get("limit") else ""
    # 前缀叫 exp_ 而不是 dayNN_：框架是 Day 31 造的，Day 32 起每天都用它，
    # 用「天」命名会让同一组同一 seed 的不同批次互相覆盖（Day 31 的冒烟结果仍叫 day31_*）。
    # 带 limit：冒烟结果不能覆盖全量结果。
    return RESULTS / f"exp_{state['group']}_s{state['seed']}{limit}_run.json"


# ---------------------------------------------------------------- 单组主流程


def run_group_child(args) -> int:
    from app.utils.console import ensure_utf8_stdout

    ensure_utf8_stdout()

    from experiments.groups import load_groups, require_group, retrieval_overrides
    from experiments.plan import (
        CORRECTIONS_PATH,
        build_injection_plan,
        index_corrections,
        load_jsonl,
        load_learn,
    )

    group_name = os.environ["EVOKB_EXP_GROUP"]
    seed = int(os.environ["EVOKB_EXP_SEED"])
    run_dir = Path(os.environ["EVOKB_EXP_RUN_DIR"]).resolve()
    guard_run_dir(run_dir)

    configs = load_groups()
    group = require_group(configs, group_name)

    from app.config import settings

    for attr, value in retrieval_overrides(group).items():
        setattr(settings, attr, value)

    meter = UsageMeter()
    from app.llm.client import clear_usage_handlers, register_usage_handler

    clear_usage_handlers()
    register_usage_handler(meter.handler)

    phases = [p.strip() for p in args.phase.split(",") if p.strip()]
    if "all" in phases:
        phases = list(PHASES)
        if group.get("corrections") == "review" and group.get("review_policy") == "manual" \
                and not args.review_policy:
            # C 组要人工审：不能「一条龙」跑完。学到候选就停，等人在审核台审。
            phases = ["setup", "learn"]
    unknown = [p for p in phases if p not in PHASES]
    if unknown:
        raise SystemExit(f"✗ 未知 phase：{unknown}（可选 {PHASES} 或 all）")

    state_path = run_dir / "state.json"
    state = {
        "group": group_name,
        "seed": seed,
        "limit": args.limit,
        "run_dir": run_dir.as_posix(),
        "results_path": None,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "config_version": configs["config_version"],
        "group_config": group,
    }
    state["results_path"] = run_results_path(state).as_posix()

    if "setup" in phases:
        if state_path.exists() and not args.no_clean:
            state_path.unlink()
        # 旧结果文件必须一起清：phase_learn 用「文件里的 cursor」续跑，
        # 重建了库却留着上一轮的 cursor，会跑出「0 题 / 0 条纠正」的假结果（Day 31 踩过）。
        if not args.no_clean:
            Path(state["results_path"]).unlink(missing_ok=True)
        state = phase_setup(state, group, args)
        corrections = index_corrections(load_jsonl(CORRECTIONS_PATH))
        state["plan"] = build_injection_plan(
            load_learn(),
            corrections,
            seed=seed,
            limit=args.limit,
            n_wrong_answerable=int(group["injection"]["wrong_answerable_targets"]),
            n_wrong_missing=int(group["injection"]["wrong_missing_targets"]),
        )
        save_json(state_path, state)
        print(f"[setup] 问题顺序 {len(state['plan']['order'])} 题，"
              f"错误注入 {len(state['plan']['wrong_targets'])} 条"
              f"（{state['plan']['meta']['targets']}）")
    else:
        state = load_state(state_path)

    payload = {}
    results_path = Path(state["results_path"])
    if results_path.exists():
        payload = json.loads(results_path.read_text(encoding="utf-8"))
    payload.setdefault(
        "meta",
        {
            "day": 31,
            "group": group_name,
            "seed": seed,
            "limit": args.limit,
            "config_version": configs["config_version"],
            "group_config": group,
            "run_dir": run_dir.as_posix(),
            "database_url": os.environ.get("DATABASE_URL"),
            "chroma_path": os.environ.get("CHROMA_PATH"),
            "created_at": state["created_at"],
        },
    )
    payload["plan"] = {
        "order": state["plan"]["order"],
        "wrong_targets": {
            qid: {k: row.get(k) for k in ("cid", "qid", "correction", "type", "kind",
                                          "origin_type", "is_correct", "corpus_file")}
            for qid, row in state["plan"]["wrong_targets"].items()
        },
        "meta": state["plan"]["meta"],
    }
    payload.setdefault("usage", {})
    before = meter.snapshot()

    # 先把 meta / plan / usage 落盘：后面每个 phase 都会重新读这个文件，
    # 不先写下去，phase_learn 返回的 payload 里就没有 meta（Day 31 踩过）。
    save_json(results_path, payload)

    if "setup" in phases:
        payload.setdefault("setup", state["setup"])
    if "learn" in phases:
        payload = phase_learn(state, group, args)
        payload.setdefault("usage", {})["learn"] = meter.delta(before)
        # 每段跑完就落盘：下一段会重新读这个文件，不写就丢掉本段的用量
        save_json(results_path, payload)
        before = meter.snapshot()
    if "inject" in phases:
        payload = phase_inject(state, group, args)
        payload.setdefault("usage", {})["inject"] = meter.delta(before)
        save_json(results_path, payload)
        before = meter.snapshot()
    if "eval" in phases:
        phase_eval(state, group, args)
        payload.setdefault("usage", {})["eval"] = meter.delta(before)
        payload["eval_file"] = eval_results_path(state, args.split, args).as_posix()

    payload["meta"]["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    payload["meta"]["phases_done"] = sorted(
        set(payload["meta"].get("phases_done", [])) | set(phases)
    )
    # total 按各段累加，不取本次进程的快照：C 组分两次命令跑（先学、人工审后回灌+评估），
    # 每次都是新进程、新计数器，取快照会把前一段的用量抹掉。
    total = {k: 0 for k in ("llm_calls", "prompt_tokens", "completion_tokens")}
    for phase_name in ("learn", "inject", "eval"):
        phase_usage = payload.get("usage", {}).get(phase_name) or {}
        for key in total:
            total[key] += int(phase_usage.get(key, 0) or 0)
    payload["usage"]["total"] = total

    if group.get("corrections") == "review" and group.get("review_policy") == "manual":
        # 待审清单必须从**数据库当前状态**重算，不能拿 learning 日志里那个「当时 hold」的列表：
        # 人工审完后 DB 里已经没有 candidate 了，旧写法会继续打印「18 条待人工审」，
        # 与事实相反（Day 33 实测）。这里按 status=candidate 查，并回填 cid 方便对账。
        from app.db.models import Experience
        from app.db.session import SessionLocal

        db = SessionLocal()
        try:
            rows = (
                db.query(Experience)
                .filter(Experience.kb_id == state["kb_id"])
                .order_by(Experience.created_at)
                .all()
            )
        finally:
            db.close()
        cid_by_exp = {
            c["experience_id"]: c.get("cid")
            for c in payload.get("learning", {}).get("corrections", [])
            if c.get("experience_id")
        }
        queue = {
            "group": group_name,
            "seed": seed,
            "kb_id": state["kb_id"],
            "how_to_review": (
                "启动 API + Streamlit 指向本 run 目录，在审核台逐条 approve/reject；"
                "审完再跑 --phase inject,eval（同一条命令加 --no-clean）"
            ),
            "pending": [
                {
                    "cid": cid_by_exp.get(exp.id),
                    "experience_id": exp.id,
                    "title": exp.title,
                    "pre_review_status": exp.pre_review_status,
                }
                for exp in rows
                if exp.status == "candidate"
            ],
            "counts": {
                status: sum(1 for exp in rows if exp.status == status)
                for status in ("candidate", "verified", "rejected", "deprecated")
            },
        }
        save_json(run_dir / "review_queue.json", queue)
        print(f"[review] 待审 {len(queue['pending'])} 条｜已审状态 {queue['counts']}"
              f" → {run_dir}/review_queue.json")

    save_json(results_path, payload)
    summary_path = RESULTS / "exp_runs.jsonl"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with summary_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "group": group_name,
            "seed": seed,
            "limit": args.limit,
            "phases": phases,
            "split": args.split if "eval" in phases else None,
            "updated_at": payload["meta"]["updated_at"],
            "results": results_path.relative_to(ROOT).as_posix(),
        }, ensure_ascii=False) + "\n")
    print(f"\n[{group_name} seed={seed}] 结果：{results_path.relative_to(ROOT)}")
    return 0


# ---------------------------------------------------------------- CLI


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Day 31 五组对照实验框架")
    ap.add_argument("--groups", default="A", help="逗号分隔，如 A,D 或 A,B,C,C-auto,D")
    ap.add_argument("--seeds", default="42", help="逗号分隔，如 42,43,44")
    ap.add_argument("--limit", type=int, help="只跑前 N 题（冒烟用）")
    ap.add_argument("--split", default="test", choices=["learn", "test"])
    ap.add_argument("--phase", default="all", help="setup,learn,inject,eval 或 all")
    ap.add_argument("--review-policy", choices=["manual", "oracle", "auto_pass_only"],
                    help="覆盖 yaml 里的审核策略（C 组框架自检用 oracle）")
    ap.add_argument("--run-root", default=RUN_ROOT_DEFAULT.as_posix())
    ap.add_argument("--no-clean", action="store_true", help="不删已有 run 目录（断点续跑）")
    ap.add_argument("--confirm-final", action="store_true", help="确认这是最终评估：允许跑测试集")
    ap.add_argument("--out-suffix", help="给结果文件名加后缀（测试集重跑时用）")
    ap.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    return ap.parse_args(argv)


def main(argv=None) -> int:
    from app.utils.console import ensure_utf8_stdout

    ensure_utf8_stdout()
    args = parse_args(argv)
    if args.child or os.environ.get("EVOKB_EXP_CHILD") == "1":
        return run_group_child(args)
    return spawn_children(args)


if __name__ == "__main__":
    raise SystemExit(main())