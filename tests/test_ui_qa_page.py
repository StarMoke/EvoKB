"""问答页：用 Streamlit 的 AppTest 无头运行真实的页面脚本，后端用假客户端

覆盖 Day 8 的验收：页面能完整走通提问流程；文档里没有的问题要显示成缺口。
"""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from ui.client import ApiError, EvoKBClient

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "ui" / "pages" / "1_问答.py"
HOME = ROOT / "ui" / "app.py"

KBS = [
    {"kb_id": "kb-1", "name": "Day5 实验", "description": "", "document_count": 9},
    {"kb_id": "kb-2", "name": "第二个库", "description": "", "document_count": 0},
]


def make_result(**over):
    base = {
        "answer": "一线城市员工级住宿标准为 500 元/晚 [1]。",
        "citations": [{
            "ref": 1, "chunk_id": "c1", "doc_name": "HR-2024-001-差旅管理制度v1.md",
            "header_path": "差旅管理制度 > 第四章 住宿标准", "similarity": 0.7155,
            "snippet": "一线城市（北上广深）员工级 500 元/晚", "source": "document",
        }],
        "confidence": 71, "is_gap": False, "answer_status": "full", "low_confidence": False,
        "record_id": "r-1",
    }
    base.update(over)
    return base


@pytest.fixture()
def backend(monkeypatch):
    """假后端：记录 ask 的调用，返回值可以按用例替换"""
    state = {"kbs": KBS, "result": make_result(), "ask_calls": [], "ask_error": None,
             "list_error": None, "correct_calls": [], "correct_error": None,
             "correct_result": {"experience_id": "e1", "created": True,
                                "status": "candidate"}}

    def list_kbs(self):
        if state["list_error"]:
            raise state["list_error"]
        return state["kbs"]

    def ask(self, kb_id, question, top_k=5):
        state["ask_calls"].append((self.base_url, kb_id, question, top_k))
        if state["ask_error"]:
            raise state["ask_error"]
        return state["result"]

    def submit_correction(self, record_id, correct_answer):
        state["correct_calls"].append((record_id, correct_answer))
        if state["correct_error"]:
            raise state["correct_error"]
        return state["correct_result"]

    monkeypatch.setattr(EvoKBClient, "list_kbs", list_kbs)
    monkeypatch.setattr(EvoKBClient, "ask", ask)
    monkeypatch.setattr(EvoKBClient, "submit_correction", submit_correction)
    monkeypatch.delenv("EVOKB_API_URL", raising=False)
    return state


def run_page():
    return AppTest.from_file(str(PAGE), default_timeout=30).run()


def texts(elements):
    return [e.value for e in elements]


def ask(at, question):
    at.chat_input[0].set_value(question).run()
    return at


# ---------- 加载 ----------


def test_page_loads_without_errors_and_lists_knowledge_bases(backend):
    at = run_page()
    assert not at.exception
    kb_box = at.sidebar.selectbox(key="kb")
    assert kb_box.options == ["Day5 实验（9 份文档）", "第二个库（0 份文档）"]
    assert kb_box.value == "kb-1"  # 默认选第一个，值是 kb_id
    assert len(at.chat_message) == 0  # 还没提问，没有对话


def test_default_backend_address_and_top_k(backend):
    at = run_page()
    assert at.sidebar.text_input(key="api_url").value == "http://127.0.0.1:8000"
    assert at.sidebar.slider(key="top_k").value == 5


def test_backend_address_defaults_from_environment(backend, monkeypatch):
    monkeypatch.setenv("EVOKB_API_URL", "http://example:9000")
    assert run_page().sidebar.text_input(key="api_url").value == "http://example:9000"


# ---------- 提问流程 ----------


def test_answerable_question_shows_answer_status_confidence_and_citation(backend):
    at = ask(run_page(), "一线城市员工住宿标准是多少？")

    assert not at.exception
    assert [m.name for m in at.chat_message] == ["user", "assistant"]
    markdown = texts(at.markdown)
    assert any("一线城市员工住宿标准是多少" in t for t in markdown)  # 用户的问题
    assert any(t.startswith(":green[") and "完整回答" in t for t in markdown)  # 状态徽章
    assert any("500 元/晚" in t for t in markdown)  # 答案
    assert "检索置信度 71" in texts(at.caption)
    assert not at.warning  # 置信度正常，没有警告
    assert not any("知识缺口" in c for c in texts(at.caption))  # 完整回答不是缺口

    assert len(at.expander) == 1
    assert "HR-2024-001-差旅管理制度v1.md" in at.expander[0].label
    assert "第四章 住宿标准" in at.expander[0].label
    assert "0.72" in at.expander[0].label


def test_question_goes_to_backend_with_selected_kb_and_top_k(backend):
    at = run_page()
    at.sidebar.selectbox(key="kb").select("kb-2")
    at.sidebar.slider(key="top_k").set_value(3)
    at.sidebar.text_input(key="api_url").set_value("http://other:1234/")
    ask(at, "年假有几天？")
    assert backend["ask_calls"] == [("http://other:1234", "kb-2", "年假有几天？", 3)]


def test_unanswerable_question_is_shown_as_a_gap(backend):
    """Day 8 验收：文档里没有的问题要显示成缺口"""
    backend["result"] = make_result(answer="我不知道", citations=[], is_gap=True,
                                    answer_status="none", confidence=42, low_confidence=True)
    at = ask(run_page(), "公司年会在哪里举办？")

    assert not at.exception
    markdown = texts(at.markdown)
    assert any(t.startswith(":red[") and "资料里没有" in t and "缺口" in t for t in markdown)
    assert any("我不知道" in t for t in markdown)
    assert any("已标记为知识缺口" in c for c in texts(at.caption))
    assert len(at.expander) == 0  # 没有引用


def test_partial_answer_is_marked_as_gap_but_distinct_from_none(backend):
    backend["result"] = make_result(
        answer="记录，累计 3 次扣半天年假 [1]。资料中没有扣工资的规定。",
        is_gap=True, answer_status="partial")
    at = ask(run_page(), "迟到 10 分钟扣多少工资？")
    markdown = texts(at.markdown)
    assert any(t.startswith(":orange[") and "一部分" in t for t in markdown)
    assert not any(t.startswith(":red[") for t in markdown)
    assert any("已标记为知识缺口" in c for c in texts(at.caption))


def test_low_confidence_shows_a_warning_but_not_a_gap(backend):
    backend["result"] = make_result(confidence=58, low_confidence=True)
    at = ask(run_page(), "q")
    assert "检索置信度 58，偏低" in texts(at.caption)
    assert len(at.warning) == 1 and "置信度偏低" in at.warning[0].value
    assert not any("已标记为知识缺口" in c for c in texts(at.caption))


def test_multi_line_answer_keeps_its_line_breaks(backend):
    backend["result"] = make_result(answer="A 级 6 个月 [1]\nB 级 3 个月 [1]")
    at = ask(run_page(), "年终奖怎么算？")
    assert any("A 级 6 个月 [1]  \nB 级 3 个月 [1]" in t for t in texts(at.markdown))


def test_history_accumulates_across_questions(backend):
    at = ask(run_page(), "第一个问题")
    ask(at, "第二个问题")
    assert [m.name for m in at.chat_message] == ["user", "assistant", "user", "assistant"]
    assert [b.key for b in at.button if b.key and b.key.startswith("wrong_")] == \
        ["wrong_0", "wrong_1"]


# ---------- 出错 ----------


def test_backend_error_during_ask_is_shown_without_crashing(backend):
    backend["ask_error"] = ApiError("连不上后端 http://127.0.0.1:8000。请先启动后端")
    at = ask(run_page(), "q")
    assert not at.exception  # 没有冒出堆栈
    assert len(at.error) == 1 and "连不上后端" in at.error[0].value
    assert len(at.chat_input) == 1  # 页面还能继续提问
    # 出错的那一轮没有「答错了」按钮和引用
    assert not any(b.key == "wrong_0" for b in at.button)


def test_page_recovers_after_an_error(backend):
    backend["ask_error"] = ApiError("后端返回 500：解析失败")
    at = ask(run_page(), "第一次")
    backend["ask_error"] = None
    ask(at, "第二次")
    assert len(at.error) == 1  # 第一次的错误还留在历史里
    assert any("500 元/晚" in t for t in texts(at.markdown))  # 第二次成功了


def test_backend_unreachable_when_loading_knowledge_bases(backend):
    backend["list_error"] = ApiError("连不上后端 http://127.0.0.1:8000。请先启动后端")
    at = run_page()
    assert not at.exception
    assert "连不上后端" in at.error[0].value
    assert len(at.chat_input) == 0  # 没有知识库可选，不显示输入框


def test_no_knowledge_bases_shows_a_hint(backend):
    backend["kbs"] = []
    at = run_page()
    assert not at.exception
    assert "还没有知识库" in at.info[0].value
    assert len(at.chat_input) == 0


# ---------- 「答错了」接线 / 清空 ----------


def test_wrong_answer_button_opens_correction_form(backend):
    at = ask(run_page(), "q")
    at.button(key="wrong_0").click().run()
    assert not at.exception
    # 点「答错了」后出现纠正输入框（不再是占位提示）
    assert at.text_input(key="correct_input_0")
    assert len(backend["ask_calls"]) == 1  # 点按钮不会重新提问
    assert len(at.chat_message) == 2  # 对话还在


def test_submit_correction_calls_backend_and_shows_confirmation(backend):
    at = ask(run_page(), "q")
    at.button(key="wrong_0").click().run()
    at.text_input(key="correct_input_0").set_value("一线城市住宿是 600 元")
    # form 里的提交按钮：AppTest 按 label 触发
    submit = [b for b in at.button if b.label == "提交纠正"]
    assert submit, "应有提交纠正按钮"
    submit[0].click().run()
    assert not at.exception
    assert backend["correct_calls"] == [("r-1", "一线城市住宿是 600 元")]
    assert any("已提交" in s.value for s in at.success)


def test_idempotent_submission_shows_info_not_success(backend):
    """后端说已有在进行中的纠正（created=False）→ 提示而不谎称「已提交」。"""
    backend["correct_result"] = {"experience_id": "e1", "created": False,
                                "status": "verified"}
    at = ask(run_page(), "q")
    at.button(key="wrong_0").click().run()
    at.text_input(key="correct_input_0").set_value("再来一次")
    [b for b in at.button if b.label == "提交纠正"][0].click().run()

    assert not at.exception
    assert not at.success
    infos = [i.value for i in at.info]
    assert any("已经有一条纠正" in t and "已通过" in t for t in infos)


def test_unprocessable_correction_shows_error_from_backend(backend):
    backend["correct_error"] = ApiError("后端返回 422：纠正中没有可提取的明确事实")
    at = ask(run_page(), "q")
    at.button(key="wrong_0").click().run()
    at.text_input(key="correct_input_0").set_value("不对")
    [b for b in at.button if b.label == "提交纠正"][0].click().run()

    assert not at.exception
    assert any("没有可提取的明确事实" in e.value for e in at.error)


def test_clear_discards_open_correction_form(backend):
    """清空对话后，上一轮的纠正面板不该残留到新对话里。"""
    at = ask(run_page(), "q")
    at.button(key="wrong_0").click().run()
    assert [t for t in at.text_input if t.key == "correct_input_0"]

    at.sidebar.button(key="clear").click().run()
    ask(at, "新问题")

    assert not [t for t in at.text_input if t.key == "correct_input_0"]


def test_clear_button_empties_the_conversation(backend):
    at = ask(run_page(), "q")
    assert len(at.chat_message) == 2
    at.sidebar.button(key="clear").click().run()
    assert len(at.chat_message) == 0


# ---------- 首页 ----------


def test_home_page_shows_backend_status(monkeypatch):
    monkeypatch.setattr(EvoKBClient, "health", lambda self: {"status": "ok", "version": "0.1.0"})
    at = AppTest.from_file(str(HOME), default_timeout=30).run()
    assert not at.exception
    assert "后端已连接" in at.success[0].value and "0.1.0" in at.success[0].value


def test_home_page_shows_an_error_when_backend_is_down(monkeypatch):
    def down(self):
        raise ApiError("连不上后端 http://127.0.0.1:8000。请先启动后端")

    monkeypatch.setattr(EvoKBClient, "health", down)
    at = AppTest.from_file(str(HOME), default_timeout=30).run()
    assert not at.exception
    assert "连不上后端" in at.error[0].value
    assert len(at.success) == 0
