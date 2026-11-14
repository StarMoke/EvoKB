"""文档逻辑编号（doc_key）

同一份制度的 v1 / v2 是「同一份文档的不同版本」，需要一个跨版本不变的编号把它们关联起来，
Day 29 才能按「doc_key + header_path + sequence」对齐新旧 chunk、比较哈希（设计文档 §4.7）。

规则：
1. 文件名以企业文件编号开头（如 HR-2024-001-差旅管理制度v1.md）→ 取编号 HR-2024-001
2. 否则取去掉扩展名、去掉末尾版本号（v1 / _v2 / -V3）后的文件名
"""

import re
from pathlib import Path

_CODE_RE = re.compile(r"^([A-Za-z]+-\d{4}-\d{3})")
_VERSION_SUFFIX_RE = re.compile(r"[\s_\-]?[vV]\d+$")


def parse_doc_key(file_name: str) -> str:
    """从文件名解析跨版本不变的文档编号。"""
    stem = Path(file_name).stem.strip()
    match = _CODE_RE.match(stem)
    if match:
        return match.group(1).upper()
    return _VERSION_SUFFIX_RE.sub("", stem).strip()
