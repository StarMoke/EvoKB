"""Day 31 五组配置与「候选怎么办」的判断。

为什么要单测这几行判断：五组之间唯一的差别就是这几行。如果 C-auto 在 flag 时也放行，
或者 D 组偷偷看了预审结论，「防污染」的对照实验就整个失去意义——而这种错误跑实验是看不出来的
（数字照样出得来）。
"""

import pytest
import yaml

from experiments.groups import (
    CONFIG_PATH,
    load_groups,
    require_group,
    retrieval_overrides,
    review_action,
)

CONFIGS = load_groups()


def test_five_groups_loaded_with_defaults():
    assert sorted(CONFIGS["groups"]) == ["A", "B", "C", "C-auto", "D"]
    for name, group in CONFIGS["groups"].items():
        assert group["top_k"] == 5, name
        assert group["injection"]["wrong_answerable_targets"] >= 1, name
        assert group["injection"]["wrong_missing_targets"] >= 1, name
    assert CONFIGS["config_version"].startswith("groups:")
    assert CONFIGS["path"] == CONFIG_PATH.as_posix()


def test_defaults_are_merged_not_shared():
    """改一组的注入参数不能连带改默认值（deep copy 的常见坑）。"""
    A = require_group(CONFIGS, "A")
    original = A["injection"]["wrong_answerable_targets"]
    A["injection"]["wrong_answerable_targets"] = 99
    try:
        assert require_group(CONFIGS, "D")["injection"]["wrong_answerable_targets"] == original
    finally:
        A["injection"]["wrong_answerable_targets"] = original


def test_corrections_ignore_means_skip():
    assert review_action(require_group(CONFIGS, "A"), is_correct=True,
                         pre_review_status="pass") == "skip"
    assert review_action(require_group(CONFIGS, "B"), is_correct=False,
                         pre_review_status="block") == "skip"


def test_group_d_approves_even_blocked():
    """D 组的定义就是「去掉验证」：预审说 block 也照样通过，否则它就不叫对照组了。"""
    D = require_group(CONFIGS, "D")
    assert review_action(D, is_correct=False, pre_review_status="block") == "approve"
    assert review_action(D, is_correct=True, pre_review_status="pass") == "approve"


@pytest.mark.parametrize("status,expected", [
    ("pass", "approve"),
    ("flag", "hold"),
    ("block", "hold"),
    (None, "hold"),
])
def test_c_auto_only_injects_pass(status, expected):
    assert review_action(require_group(CONFIGS, "C-auto"), is_correct=False,
                         pre_review_status=status) == expected


def test_group_c_waits_for_human():
    C = require_group(CONFIGS, "C")
    assert review_action(C, is_correct=True, pre_review_status="pass") == "hold"


def test_group_c_oracle_policy_uses_labels():
    C = require_group(CONFIGS, "C")
    assert review_action(C, is_correct=True, pre_review_status="flag",
                         review_policy="oracle") == "approve"
    assert review_action(C, is_correct=False, pre_review_status="pass",
                         review_policy="oracle") == "reject"


def test_review_policy_override_does_not_leak_into_auto_pass_only():
    """C-auto 的定义写在 yaml 里，命令行覆盖值不能把它的语义改掉。"""
    C_auto = require_group(CONFIGS, "C-auto")
    assert review_action(C_auto, is_correct=False, pre_review_status="block",
                         review_policy="auto_pass_only") == "hold"


def test_manual_maintenance_is_always_a_dict():
    """B 组启用了补文档，其余组是关的；而且字段总是完整字典。

    回归：Day 32 第一次跑 B 时 yaml 写的是 `manual_maintenance: true`，
    代码当 dict 用 → AttributeError: 'bool' object has no attribute 'get'。
    """
    from experiments.groups import MAINTENANCE_DEFAULTS

    B = require_group(CONFIGS, "B")
    assert B["manual_maintenance"]["enabled"] is True
    assert B["manual_maintenance"]["every_rounds"] == 10
    assert B["manual_maintenance"]["top_gaps"] == 3
    for name in ("A", "C", "C-auto", "D"):
        group = require_group(CONFIGS, name)
        assert set(group["manual_maintenance"]) == set(MAINTENANCE_DEFAULTS)
        assert group["manual_maintenance"]["enabled"] is False, name


def test_manual_maintenance_bool_form_normalized(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump({
        "defaults": {"manual_maintenance": {"every_rounds": 7, "top_gaps": 2}},
        "groups": {
            "X": {"corrections": "ignore", "manual_maintenance": True},
            "Y": {"corrections": "ignore"},
        },
    }), encoding="utf-8")
    configs = load_groups(path)
    assert configs["groups"]["X"]["manual_maintenance"] == {
        "enabled": True, "every_rounds": 7, "top_gaps": 2,
    }
    assert configs["groups"]["Y"]["manual_maintenance"]["enabled"] is False


def test_manual_maintenance_bad_interval_rejected(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump({
        "groups": {
            "X": {"corrections": "ignore",
                  "manual_maintenance": {"enabled": True, "every_rounds": 0}},
        },
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="every_rounds"):
        load_groups(path)


def test_retrieval_overrides_mapping():
    assert retrieval_overrides(require_group(CONFIGS, "A")) == {
        "retrieval_hybrid": True,
        "retrieval_include_experiences": False,
    }
    assert retrieval_overrides(require_group(CONFIGS, "D")) == {
        "retrieval_hybrid": True,
        "retrieval_include_experiences": True,
    }
    with pytest.raises(ValueError):
        retrieval_overrides({"retrieval": {"no_such_switch": True}})


def test_bad_configs_rejected(tmp_path):
    bad_mode = tmp_path / "bad_mode.yaml"
    bad_mode.write_text(yaml.safe_dump({
        "groups": {"X": {"corrections": "auto_everything"}},
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="corrections"):
        load_groups(bad_mode)

    bad_policy = tmp_path / "bad_policy.yaml"
    bad_policy.write_text(yaml.safe_dump({
        "groups": {"X": {"corrections": "review", "review_policy": "trust_me"}},
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="review_policy"):
        load_groups(bad_policy)

    stray_policy = tmp_path / "stray_policy.yaml"
    stray_policy.write_text(yaml.safe_dump({
        "groups": {"X": {"corrections": "ignore", "review_policy": "manual"}},
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="不需要 review_policy"):
        load_groups(stray_policy)


def test_config_version_changes_with_file(tmp_path):
    path = tmp_path / "g.yaml"
    base = {"groups": {"A": {"corrections": "ignore"}}}
    path.write_text(yaml.safe_dump(base), encoding="utf-8")
    first = load_groups(path)["config_version"]
    base["groups"]["A"]["top_k"] = 7
    path.write_text(yaml.safe_dump(base), encoding="utf-8")
    assert load_groups(path)["config_version"] != first


def test_require_group_error_lists_available():
    with pytest.raises(KeyError, match="A"):
        require_group(CONFIGS, "Z")
