"""验收脚本本身的测试：证明 check_qa.py 不是「系统说什么就是什么」的空断言

用几个「作弊 / 有缺陷的系统」去喂 evaluate()，它们必须拿不到分；
再用一个「标准答案系统」证明这些用例是可满足的（否则全挂也说明不了问题）。
不联网、不加载模型。
"""

import importlib.util
from pathlib import Path

CHECK_QA = Path(__file__).resolve().parents[1] / "scripts" / "check_qa.py"
_spec = importlib.util.spec_from_file_location("check_qa", CHECK_QA)
check_qa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_qa)

CASES = check_qa.CASES


def _cite(doc):
    return [{"ref": 1, "doc_name": f"{doc}-某制度v1.md", "chunk_id": "c1"}]


def _oracle(c):
    """按标准答案构造的回答：状态对、事实齐、引用对"""
    facts = "；".join(group[0] for group in c["must_include"])
    status = c["expect_status"]
    return {
        "answer_status": status,
        "answer": "我不知道" if status == "none" else f"{facts} [1]",
        "citations": [] if status == "none" else _cite(c["expect_doc"] or "HR-2024-001"),
    }


def _passes(system):
    return sum(1 for c in CASES if not check_qa.evaluate(c, system(c)))


def test_oracle_system_passes_everything():
    """用例是可满足的"""
    assert _passes(_oracle) == len(CASES)


def test_always_partial_system_scores_zero():
    """一律答 partial：full 题、none 题状态不对，partial 题没给出事实 → 一分拿不到"""

    def always_partial(c):
        return {
            "answer_status": "partial",
            "answer": "资料中没有明确说明。",
            "citations": _cite("HR-2024-001"),
        }

    assert _passes(always_partial) == 0


def test_always_none_system_only_gets_the_none_cases():
    """一律「我不知道」：只在真正答不上的 3 题上得分，可答题和部分可答题全部失败"""

    def always_none(c):
        return {"answer_status": "none", "answer": "我不知道", "citations": []}

    none_cases = sum(1 for c in CASES if c["expect_status"] == "none")
    assert _passes(always_none) == none_cases
    assert none_cases < len(CASES) // 2  # 它不能靠这一招拿到多数分


def test_always_full_system_scores_zero():
    def always_full(c):
        return {
            "answer_status": "full",
            "answer": "按规定执行 [1]",
            "citations": _cite("HR-2024-001"),
        }

    assert _passes(always_full) == 0


def test_partial_label_without_content_fails():
    """状态判对了，但没给出资料里确实有的那部分 → 不通过（只靠标签过不了关）"""
    c = next(x for x in CASES if x["question"].startswith("员工迟到 10 分钟"))
    res = {
        "answer_status": "partial",
        "answer": "资料中没有说明。",
        "citations": _cite("HR-2024-003"),
    }
    problems = check_qa.evaluate(c, res)
    assert any("缺少事实" in p for p in problems)
    assert not any("状态应为" in p for p in problems)


def test_inferred_answer_is_rejected_even_if_labelled_full():
    """回归：模型把「资料没写」推断成『不扣工资』并自称完整——状态和内容两道都要拦"""
    c = next(x for x in CASES if x["question"].startswith("员工迟到 10 分钟"))
    res = {
        "answer_status": "full",
        "answer": "迟到 30 分钟以内不扣工资，只做记录，当月累计 3 次扣半天年假 [1]。",
        "citations": _cite("HR-2024-003"),
    }
    problems = check_qa.evaluate(c, res)
    assert any("状态应为 partial" in p for p in problems)
    assert any("不该有的内容" in p for p in problems)


def test_partial_case_rejects_none_status():
    """部分可答题不再接受 none：把能答的那部分也一并拒掉算判错"""
    c = next(x for x in CASES if x["question"] == "每月交通补贴是多少？")
    res = {"answer_status": "none", "answer": "我不知道", "citations": []}
    assert any("状态应为 partial" in p for p in check_qa.evaluate(c, res))


def test_full_case_requires_correct_document_and_content():
    c = next(x for x in CASES if x["question"] == "公司每年的体检费用是多少？")
    wrong_doc = {
        "answer_status": "full",
        "answer": "不超过 1500 元 [1]",
        "citations": _cite("IT-2024-001"),
    }
    wrong_fact = {
        "answer_status": "full",
        "answer": "不超过 800 元 [1]",
        "citations": _cite("HR-2024-005"),
    }
    assert any("引用未命中" in p for p in check_qa.evaluate(c, wrong_doc))
    assert any("缺少事实" in p for p in check_qa.evaluate(c, wrong_fact))


def test_none_case_rejects_citations():
    c = next(x for x in CASES if x["question"] == "公司年会在哪里举办？")
    res = {"answer_status": "none", "answer": "我不知道", "citations": _cite("HR-2024-001")}
    assert any("带着引用" in p for p in check_qa.evaluate(c, res))


def test_norm_ignores_spaces_and_thousand_separators():
    assert check_qa.norm("500 元/晚") == "500元/晚"
    assert check_qa.norm("5,000 元") == "5000元"
    assert check_qa.norm("5，000") == "5000"
