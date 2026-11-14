"""doc_key 解析：v1/v2 必须解析出同一个编号，否则 Day 29 无法对齐新旧版本"""

import pytest

from app.ingest.doc_key import parse_doc_key


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("HR-2024-001-差旅管理制度v1.md", "HR-2024-001"),
        ("HR-2024-001-差旅管理制度v2.md", "HR-2024-001"),
        ("FIN-2024-002-采购管理制度v1.md", "FIN-2024-002"),
        ("it-2024-001-账号.md", "IT-2024-001"),
        ("员工手册_v3.md", "员工手册"),
        ("员工手册-V2.docx", "员工手册"),
        ("加班补偿办法.md", "加班补偿办法"),
    ],
)
def test_parse_doc_key(name, expected):
    assert parse_doc_key(name) == expected


def test_v1_v2_share_key():
    v1 = parse_doc_key("HR-2024-003-请假考勤管理制度v1.md")
    v2 = parse_doc_key("HR-2024-003-请假考勤管理制度v2.md")
    assert v1 == v2
