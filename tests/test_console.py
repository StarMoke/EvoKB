"""ensure_utf8_stdout 单测：不依赖控制台实际编码，只验证行为契约"""

import io
import sys

from app.utils.console import ensure_utf8_stdout


class _Stream(io.TextIOWrapper):
    """可控的 stdout 替身，记录 reconfigure 被调用时的参数"""

    def __init__(self):
        super().__init__(io.BytesIO(), encoding="gbk")
        self.calls = []

    def reconfigure(self, **kwargs):
        self.calls.append(kwargs)
        super().reconfigure(**kwargs)


def test_switches_gbk_stdout_to_utf8(monkeypatch):
    fake = _Stream()
    monkeypatch.setattr(sys, "stdout", fake)
    ensure_utf8_stdout()
    assert fake.calls == [{"encoding": "utf-8", "errors": "replace"}]
    assert fake.encoding.lower().replace("-", "") == "utf8"


def test_can_print_checkmark_after_switch(monkeypatch, capsys):
    ensure_utf8_stdout()
    print("✓ MANIFEST 一致")  # 真实 GBK 控制台下，未切换会在这里抛 UnicodeEncodeError
    assert "✓" in capsys.readouterr().out


def test_stream_without_reconfigure_is_ignored(monkeypatch):
    class NoReconfigure:
        encoding = "ascii"

        def write(self, _):
            return 0

        def flush(self):
            pass

    monkeypatch.setattr(sys, "stdout", NoReconfigure())
    monkeypatch.setattr(sys, "stderr", NoReconfigure())
    ensure_utf8_stdout()  # 不应抛异常


def test_broken_stream_does_not_raise(monkeypatch):
    class Broken:
        encoding = "gbk"

        def reconfigure(self, **_):
            raise OSError("stream closed")

    monkeypatch.setattr(sys, "stdout", Broken())
    ensure_utf8_stdout()  # 吞掉 OSError，脚本不该因为打印编码而失败


def test_idempotent(monkeypatch):
    fake = _Stream()
    monkeypatch.setattr(sys, "stdout", fake)
    ensure_utf8_stdout()
    ensure_utf8_stdout()
    assert len(fake.calls) == 2  # 重复调用无副作用（最多重复设置编码）
    assert fake.encoding.lower().replace("-", "") == "utf8"
