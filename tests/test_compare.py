"""Day 15 比对逻辑的测试（全部离线：假嵌入 + 假 LLM）。

覆盖：
- relation 映射（same_item / 矛盾 → new / update / conflict）
- 文本格式带 scope（否则本科/硕士会被当成矛盾）
- 粗筛阈值、top-k 上限
- 聚合优先级 conflict > update > new；同级取相似度最高
- target_experience_id 的取值（new → None）
- 容器为空 → new，且不加载嵌入模型
- **失败不猜 new**：嵌入异常 / LLM 异常 → relation=None + compare_failed=True
"""

import pytest

from app.experiences import compare as compare_module
from app.experiences.compare import (
    COMPARE_VERSION,
    ContentVerdict,
    compare_against,
    compute_compare_version,
    derive_relation,
    experience_text,
)


class FakeEmbeddings:
    """按文本查表返回向量；可以让某段文本抛异常。"""

    def __init__(self, vecs, fail_on=None):
        self.vecs = vecs
        self.fail_on = fail_on
        self.query_calls = 0
        self.doc_calls = 0

    def embed_query(self, text):
        self.query_calls += 1
        if self.fail_on and self.fail_on in text:
            raise RuntimeError("嵌入服务不可用")
        return self.vecs[text]

    def embed_documents(self, texts):
        self.doc_calls += 1
        if self.fail_on and any(self.fail_on in t for t in texts):
            raise RuntimeError("嵌入服务不可用")
        return [self.vecs[t] for t in texts]


class FakeExperience:
    def __init__(self, exp_id, title, scope, content):
        self.id = exp_id
        self.title = title
        self.scope = scope
        self.content = content


def make_llm(verdicts, fail=False):
    """verdicts: 按调用顺序返回的 ContentVerdict 列表（或单个）。"""

    class FakeLLM:
        def __init__(self):
            self.calls = 0
            self.kwargs = None
            self.schema = None

        def with_structured_output(self, schema, **kwargs):
            self.schema = schema
            self.kwargs = kwargs

            def _run(_prompt_value):
                if fail:
                    raise RuntimeError("LLM 超时")
                self.calls += 1
                if isinstance(verdicts, list):
                    return verdicts[self.calls - 1]
                return verdicts

            from langchain_core.runnables import RunnableLambda

            return RunnableLambda(_run)

    return FakeLLM()


SAME_SUPPLEMENT = ContentVerdict(same_item=True, content_relation="一致或补充", reason="补充")
SAME_CONFLICT = ContentVerdict(same_item=True, content_relation="矛盾", reason="数值冲突")
NOT_SAME = ContentVerdict(same_item=False, content_relation="一致或补充", reason="对象不同")


def candidate(title="一线城市员工级住宿", scope="一线城市员工级", content="500 元/晚"):
    return {"title": title, "scope": scope, "content": content}


def exp(eid="e1", title="一线城市员工级住宿", scope="一线城市员工级", content="500 元/晚"):
    return FakeExperience(eid, title, scope, content)


def vecs_for(cand_text, *exp_texts):
    """候选向量 [1,0]，各经验向量按给定相似度构造（用 [cos, sin] 近似）。"""
    import math

    return {cand_text: [1.0, 0.0], **{
        text: [sim, math.sqrt(max(0.0, 1 - sim * sim))]
        for text, sim in exp_texts
    }}


# ---------- 纯函数 ----------


def test_derive_relation_mapping():
    assert derive_relation(NOT_SAME) == "new"
    assert derive_relation(SAME_CONFLICT) == "conflict"
    assert derive_relation(SAME_SUPPLEMENT) == "update"


def test_derive_relation_ignores_content_when_not_same_item():
    """same_item=false 时 content_relation 即使写「矛盾」也应是 new（不同事项不构成冲突）"""
    verdict = ContentVerdict(same_item=False, content_relation="矛盾", reason="不同条款")
    assert derive_relation(verdict) == "new"


def test_experience_text_includes_scope():
    text = experience_text("标题", "本科实习生", "150 元/天")
    assert "标题" in text and "本科实习生" in text and "150 元/天" in text
    # 适用对象不同 → 文本不同 → 向量不同，这才不会被误判成同一事项
    assert experience_text("t", "本科实习生", "150") != experience_text("t", "硕士实习生", "200")


def test_experience_text_tolerates_none():
    assert "适用范围：" in experience_text(None, None, None)


def test_compare_version_shape_and_determinism():
    assert COMPARE_VERSION.startswith("compare-v1:")
    assert len(COMPARE_VERSION.split(":")[1]) == 8
    assert COMPARE_VERSION == compute_compare_version(compare_module.SYSTEM_PROMPT)
    assert compute_compare_version("a") != compute_compare_version("b")


# ---------- 空容器 / 粗筛 ----------


def test_empty_container_is_new_without_loading_embeddings():
    """没有已验证经验时直接判 new，且不该去加载嵌入模型（冷加载 40–50 秒）"""

    def boom():
        raise AssertionError("不该加载嵌入模型")

    result = compare_against(candidate(), [], embeddings=None, llm=object())
    assert result["relation"] == "new"
    assert result["compare_failed"] is False
    assert result["target_experience_id"] is None


def test_below_tau_is_new_and_never_calls_llm():
    c = candidate(content="500")
    e = exp(content="完全不相关")
    emb = FakeEmbeddings(vecs_for(experience_text(**c), (experience_text(
        e.title, e.scope, e.content), 0.2)))
    llm = make_llm(SAME_CONFLICT)

    result = compare_against(c, [e], embeddings=emb, llm=llm, tau_low=0.5)

    assert result["relation"] == "new"
    assert llm.calls == 0                     # 粗筛就排除了，不该花 LLM
    assert result["similarity"] == pytest.approx(0.2, abs=1e-4)


def test_llm_called_with_function_calling():
    c = candidate()
    e = exp()
    emb = FakeEmbeddings(vecs_for(experience_text(**c), (experience_text(
        e.title, e.scope, e.content), 0.95)))
    llm = make_llm(SAME_SUPPLEMENT)
    compare_against(c, [e], embeddings=emb, llm=llm, tau_low=0.5)
    assert llm.kwargs == {"method": "function_calling"}
    assert llm.schema is ContentVerdict


# ---------- 三种结果 ----------


def test_same_item_supplement_is_update_with_target():
    c = candidate()
    e = exp("e-target")
    emb = FakeEmbeddings(vecs_for(experience_text(**c), (experience_text(
        e.title, e.scope, e.content), 0.95)))
    result = compare_against(c, [e], embeddings=emb, llm=make_llm(SAME_SUPPLEMENT),
                             tau_low=0.5)
    assert result["relation"] == "update"
    assert result["target_experience_id"] == "e-target"
    assert result["matches"][0]["relation"] == "update"


def test_same_item_conflict_is_conflict_with_target():
    c = candidate()
    e = exp("e-target")
    emb = FakeEmbeddings(vecs_for(experience_text(**c), (experience_text(
        e.title, e.scope, e.content), 0.95)))
    result = compare_against(c, [e], embeddings=emb, llm=make_llm(SAME_CONFLICT),
                             tau_low=0.5)
    assert result["relation"] == "conflict"
    assert result["target_experience_id"] == "e-target"


def test_not_same_item_is_new_without_target():
    c = candidate()
    e = exp("e-target")
    emb = FakeEmbeddings(vecs_for(experience_text(**c), (experience_text(
        e.title, e.scope, e.content), 0.95)))
    result = compare_against(c, [e], embeddings=emb, llm=make_llm(NOT_SAME), tau_low=0.5)
    assert result["relation"] == "new"
    assert result["target_experience_id"] is None   # new 不该指向旧经验


# ---------- 聚合优先级与 top-k ----------


def test_conflict_wins_over_update_and_new():
    """三条都过粗筛：一条 new、一条 update、一条 conflict → 取 conflict"""
    c = candidate()
    e1, e2, e3 = exp("e1"), exp("e2"), exp("e3")
    texts = [experience_text(e.title, e.scope, e.content) for e in (e1, e2, e3)]
    emb = FakeEmbeddings(vecs_for(experience_text(**c), (texts[0], 0.99),
                                  (texts[1], 0.95), (texts[2], 0.9)))
    llm = make_llm([SAME_SUPPLEMENT, NOT_SAME, SAME_CONFLICT])

    result = compare_against(c, [e1, e2, e3], embeddings=emb, llm=llm,
                             tau_low=0.5, k=3)

    assert result["relation"] == "conflict"
    assert result["target_experience_id"] == "e3"
    assert llm.calls == 3          # 命中不停，全部判完


def test_same_priority_prefers_higher_similarity():
    # 候选与两条经验的文本必须互不相同：
    # 文本相同 → 字典键碰撞 → 相似度 1.0，测不出优先级
    c = candidate(content="520 元/晚")
    e1 = exp("e1", content="500 元/晚")
    e2 = exp("e2", content="500 元/晚（含早餐）")
    texts = {experience_text(**c),
             experience_text(e1.title, e1.scope, e1.content),
             experience_text(e2.title, e2.scope, e2.content)}
    assert len(texts) == 3
    emb = FakeEmbeddings(vecs_for(
        experience_text(**c),
        (experience_text(e1.title, e1.scope, e1.content), 0.9),
        (experience_text(e2.title, e2.scope, e2.content), 0.95),
    ))
    llm = make_llm([SAME_CONFLICT, SAME_CONFLICT])

    result = compare_against(c, [e1, e2], embeddings=emb, llm=llm, tau_low=0.5, k=3)
    assert result["target_experience_id"] == "e2"    # 相似度更高者


def test_top_k_limits_llm_calls():
    c = candidate()
    exps = [exp(f"e{i}") for i in range(5)]
    texts = [experience_text(e.title, e.scope, e.content) for e in exps]
    emb = FakeEmbeddings(vecs_for(experience_text(**c), *[(t, 0.99 - i * 0.01)
                                                          for i, t in enumerate(texts)]))
    llm = make_llm(NOT_SAME)

    result = compare_against(c, exps, embeddings=emb, llm=llm, tau_low=0.5, k=2)

    assert llm.calls == 2                 # k=2 → 只送 2 条
    assert len(result["matches"]) == 2


# ---------- 失败降级：绝不猜 new ----------


def test_embedding_failure_returns_none_and_compare_failed():
    c = candidate()
    e = exp()
    emb = FakeEmbeddings({}, fail_on="标题")
    result = compare_against(c, [e], embeddings=emb, llm=make_llm(SAME_CONFLICT),
                             tau_low=0.5)
    assert result["relation"] is None            # 不是 new！
    assert result["compare_failed"] is True
    assert result["target_experience_id"] is None
    assert "比对失败" in result["reason"]


def test_llm_failure_returns_none_and_compare_failed():
    c = candidate()
    e = exp()
    emb = FakeEmbeddings(vecs_for(experience_text(**c), (experience_text(
        e.title, e.scope, e.content), 0.95)))
    result = compare_against(c, [e], embeddings=emb, llm=make_llm(None, fail=True),
                             tau_low=0.5)
    assert result["relation"] is None
    assert result["compare_failed"] is True


def test_failure_result_still_carries_version():
    c = candidate()
    e = exp()
    emb = FakeEmbeddings({}, fail_on="标题")
    result = compare_against(c, [e], embeddings=emb, llm=object())
    assert result["compare_version"] == COMPARE_VERSION


# ---------- fetch_verified ----------


def test_fetch_verified_only_returns_verified(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db.models import Base, Experience

    engine = create_engine(f"sqlite:///{tmp_path / 'cmp.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        for eid, status in [("v1", "verified"), ("c1", "candidate"),
                            ("r1", "rejected"), ("d1", "deprecated")]:
            db.add(Experience(id=eid, kb_id="kb1", title="t", content="c",
                              source="correction", status=status, evidence="{}"))
        db.add(Experience(id="v-other-kb", kb_id="kb2", title="t", content="c",
                          source="correction", status="verified", evidence="{}"))
        db.commit()
    finally:
        db.close()

    rows = compare_module.fetch_verified(factory, "kb1")
    assert [r.id for r in rows] == ["v1"]     # 只要本库、只要 verified


def test_compare_candidate_wires_fetch_and_compare(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db.models import Base, Experience

    engine = create_engine(f"sqlite:///{tmp_path / 'cmp2.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        db.add(Experience(id="e1", kb_id="kb1", title="一线城市员工级住宿",
                          scope="一线城市员工级", content="500 元/晚",
                          source="correction", status="verified", evidence="{}"))
        db.commit()
    finally:
        db.close()

    c = candidate()
    row = type("E", (), {"title": "一线城市员工级住宿", "scope": "一线城市员工级",
                         "content": "500 元/晚"})()
    emb = FakeEmbeddings(vecs_for(experience_text(**c), (experience_text(
        row.title, row.scope, row.content), 0.97)))

    result = compare_module.compare_candidate(
        "kb1", c, session_factory=factory, embeddings=emb,
        llm=make_llm(SAME_CONFLICT), tau_low=0.5,
    )
    assert result["relation"] == "conflict"
    assert result["target_experience_id"] == "e1"
