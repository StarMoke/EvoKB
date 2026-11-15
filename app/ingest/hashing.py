"""chunk 内容哈希：先规范化空白，再算 SHA-256

过时判断（Day 29）靠「同一位置的 chunk 哈希是否变了」决定要不要把依赖它的经验标成待复核。
如果只是换行 / 缩进 / 全角空格 / 行尾空白这类排版变化也让哈希变了，就会产生大量误报，
所以哈希只对「内容」敏感，对「排版」不敏感（设计文档 §4.7、§11「误伤」）。

规范化只做两件事：
1. 去掉不可见字符（BOM、零宽空格）
2. 把任意连续空白（含换行、制表符、全角空格、不换行空格）折叠成一个空格，并去掉首尾空白

不做 NFKC：全角 / 半角数字的差异我们宁可当成「内容变了」交给人复核，也不想悄悄抹平。
"""

import hashlib
import re

_INVISIBLE = re.compile(r"[\ufeff\u200b]")  # BOM、零宽空格（用转义写，别在源码里放不可见字符）
_WHITESPACE = re.compile(r"\s+")  # str 模式下的 \s 已包含全角空格 \u3000、\xa0 等 Unicode 空白


def normalize_for_hash(text: str) -> str:
    return _WHITESPACE.sub(" ", _INVISIBLE.sub("", text or "")).strip()


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize_for_hash(text).encode("utf-8")).hexdigest()
