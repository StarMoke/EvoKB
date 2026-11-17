"""从用户纠正里提取候选知识（Day 14）。

候选只来自可信来源（用户纠正 / 管理员补充），LLM 无权凭空生成——所以提取时
必须严防「补充用户没说的内容」。relation 不在本日填（Day 15 比对后才定）。
"""

import hashlib
from typing import List

from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, Field


class CorrectionCandidate(BaseModel):
    """候选知识结构（§4.3 的精简版，不含 relation）"""
    title: str = Field(description="一句话知识标题")
    content: str = Field(description="知识正文，只能包含用户纠正里明确说到的内容")
    scope: str = Field(description="适用范围，没有明确范围就写「全员」")
    evidence: List[str] = Field(description="从用户纠正原文里摘录的原话片段")

SYSTEM_PROMPT = """你是企业知识库的候选知识提取器。用户对系统之前的回答做了纠正，
你要把纠正里的「明确事实」提取成一条候选知识。

输入：
- 原问题：用户当时问的问题
- 原回答：系统当时的回答
- 用户纠正：用户给出的正确说法

规则（最重要，逐条遵守）：
1. content 里的每一个事实，都必须能在「用户纠正」的原文里找到对应表述。
2. 用户没有明确说到的金额、天数、适用范围、审批层级、对象，一律不要补、不要推断；
   拿不准就写「未提及」或留空。
3. 禁止用你自己的常识、行业惯例、上下文猜测去补全用户没说的内容。
4. 原问题、原回答里出现但用户纠正里没确认的信息，不算「用户说的」，不能进 content。
5. evidence 从「用户纠正」原文里摘录支撑 content 的原话片段（一字不改）。
6. 如果用户纠正里没有任何可提取的明确事实，title 写「（无可提取内容）」，
   content 写「（无可提取内容）」。

自检：写完 content 后，逐句问自己「这句话在用户纠正原文里能找到吗？」找不到就删掉。"""

def compute_extract_version(prompt: str) -> str:
    """提取规则版本：改了 prompt 会自动变（Day 21 造数据集时能区分哪版提示词产的候选）。"""
    digest = hashlib.sha256(prompt.encode("utf-8"))
    return f"extract-v1:{digest.hexdigest()[:8]}"

EXTRACT_VERSION = compute_extract_version(SYSTEM_PROMPT)

def extract_candidate(question: str, answer: str, correction: str, llm) -> CorrectionCandidate:
    """调 LLM 从纠正里提取候选。

    method 必须 function_calling（DeepSeek 默认 json_schema 会 400）。
    """
    prompt = ChatPromptTemplate.from_messages([
        ("system", SYSTEM_PROMPT),
        ("human", "原问题：{question}\n原回答：{answer}\n用户纠正：{correction}"),
    ])
    chain = prompt | llm.with_structured_output(CorrectionCandidate, method="function_calling")
    return chain.invoke({"question": question, "answer": answer, "correction": correction})
