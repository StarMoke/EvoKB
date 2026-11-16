"""控制台输出工具

Windows 默认控制台编码是 GBK（cp936），`print("✓")`、`print("✗")`、`print("¥")`
会抛 UnicodeEncodeError：'gbk' codec can't encode character '\u2713'。

这个坑踩过三次（Day 5 的 check_retrieval、Day 8 的 upload_corpus 收尾日志、
Day 9 的 check_manifest），而且它会**让通过检查的脚本以非 0 退出码结束**，
使自动化误判为失败。所以统一成一个函数，所有脚本开头调用一次。
"""

from __future__ import annotations

import sys


def ensure_utf8_stdout(errors: str = "replace") -> None:
    """把 stdout/stderr 切到 UTF-8，让中文与 ✓ ✗ ¥ 之类的字符能正常打印。

    - 在 GBK 控制台下：切换到 UTF-8（Windows 10+ 的控制台能正确显示）
    - 在本身已是 UTF-8 的环境下：重复调用无副作用
    - 被重定向到文件/管道时：同样按 UTF-8 写，避免半路崩掉
    - errors="replace" 兜底：即使某个流不支持 reconfigure（如老式包装对象），
      也不会因为编码问题让整个脚本失败
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors=errors)
        except (ValueError, OSError):  # 流已关闭或已被替换成不可重配置对象
            continue
