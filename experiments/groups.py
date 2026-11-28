"""Day 31：五组实验的配置加载与「这条候选怎么办」的判断（纯函数，可单测）。

配置在 `experiments/configs/groups.yaml`；这里是它的校验 + 语义层。
「怎么办」不写在 yaml 里，因为 yaml 表达不了「C-auto 只在预审 pass 时通过」这种条件——
把判断留在 Python 里，测试能直接盯住行为，不用跑一整轮实验。
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Dict, Optional

import yaml

CONFIG_PATH = Path(__file__).resolve().parent / "configs" / "groups.yaml"

CORRECTION_MODES = ("ignore", "review", "approve_all")
REVIEW_POLICIES = ("manual", "oracle", "auto_pass_only")
REVIEW_ACTIONS = ("approve", "reject", "hold", "skip")

_DEFAULTS_KEYS = ("top_k", "injection", "manual_maintenance")

# `manual_maintenance` 的完整形式。允许 yaml 里写 `true` / `false`（归一化成 enabled），
# 但**内部一定拿到完整字典**——D32 第一次跑 B 组就因为这个字段是布尔而崩（'bool' has no 'get'）。
MAINTENANCE_DEFAULTS = {"enabled": False, "every_rounds": 10, "top_gaps": 3}


def normalize_maintenance(value, inherited=None) -> dict:
    """把 `manual_maintenance` 归一成 {enabled, every_rounds, top_gaps}。"""
    base = dict(MAINTENANCE_DEFAULTS)
    for key in MAINTENANCE_DEFAULTS:
        if isinstance(inherited, dict) and key in inherited:
            base[key] = inherited[key]

    if value is None:
        return base
    if isinstance(value, bool):
        return {**base, "enabled": value}
    if not isinstance(value, dict):
        raise ValueError(
            f"manual_maintenance 只能是 true/false 或 {sorted(MAINTENANCE_DEFAULTS)} 的字典，"
            f"实际是 {type(value).__name__}"
        )
    out = {**base, **value}
    out["enabled"] = bool(out.get("enabled"))
    out["every_rounds"] = int(out.get("every_rounds") or 0)
    out["top_gaps"] = int(out.get("top_gaps") or 0)
    if out["enabled"] and (out["every_rounds"] < 1 or out["top_gaps"] < 1):
        raise ValueError(
            "manual_maintenance 启用时 every_rounds / top_gaps 必须 ≥ 1，"
            f"实际 {out['every_rounds']} / {out['top_gaps']}"
        )
    return out


def _deep_merge(base: Dict, override: Dict) -> Dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_groups(path: Optional[Path] = None) -> dict:
    """读配置、补默认值、校验。返回 {defaults, groups, config_version, path}。

    config_version 是文件 sha256 前 12 位：实验条件变了，结果文件之间才分得清
    「数字不同是因为改了配置还是因为 seed」。
    """
    path = Path(path) if path is not None else CONFIG_PATH
    raw_bytes = path.read_bytes()
    raw = yaml.safe_load(raw_bytes.decode("utf-8")) or {}
    defaults = raw.get("defaults") or {}
    groups_in = raw.get("groups") or {}
    if not groups_in:
        raise ValueError(f"{path} 里没有 groups")

    groups: Dict[str, dict] = {}
    for name, cfg in groups_in.items():
        merged = _deep_merge({key: defaults[key] for key in _DEFAULTS_KEYS if key in defaults}, cfg)
        merged.setdefault("top_k", 5)
        merged.setdefault("injection", {})
        merged["injection"].setdefault("ratio_target", 0.2)
        merged["injection"].setdefault("wrong_answerable_targets", 3)
        merged["injection"].setdefault("wrong_missing_targets", 2)

        mode = merged.get("corrections")
        if mode not in CORRECTION_MODES:
            raise ValueError(f"组 {name} 的 corrections 非法：{mode!r}（可选 {CORRECTION_MODES}）")
        policy = merged.get("review_policy")
        if mode == "review" and policy not in REVIEW_POLICIES:
            raise ValueError(
                f"组 {name} 需要 review_policy ∈ {REVIEW_POLICIES}，实际 {policy!r}"
            )
        if mode != "review" and policy is not None:
            raise ValueError(f"组 {name} 的 corrections={mode} 不需要 review_policy")
        merged.setdefault("retrieval", {})
        merged["manual_maintenance"] = normalize_maintenance(
            merged.get("manual_maintenance"), defaults.get("manual_maintenance")
        )
        groups[name] = merged

    return {
        "defaults": defaults,
        "groups": groups,
        "config_version": "groups:" + hashlib.sha256(raw_bytes).hexdigest()[:12],
        "path": path.as_posix(),
    }


def require_group(configs: dict, name: str) -> dict:
    if name not in configs["groups"]:
        raise KeyError(f"没有这一组：{name}（已配置：{sorted(configs['groups'])}）")
    return configs["groups"][name]


def review_action(
    group: dict,
    *,
    is_correct: bool,
    pre_review_status: Optional[str],
    review_policy: Optional[str] = None,
) -> str:
    """这一条候选该怎么处理：approve / reject / hold（留着等人工）/ skip（根本不提交）。

    - `corrections: ignore`（A/B）：不提交候选，直接 skip
    - `approve_all`（D）：全部通过——这是「去掉验证」的对照组，故意不看预审结果
    - `review` + `auto_pass_only`（C-auto）：只有预审 pass 自动通过；flag / block / 预审失败都 hold
      （§9.1 要求「flag/block 不回灌」；预审没跑出结果的也不能当 pass 放行）
    - `review` + `oracle`：知道标签的「人工」审（框架自检用，不能当实验结论）
    - `review` + `manual`：真人工在审核台审（Day 33），这里一律 hold
    """
    mode = group.get("corrections")
    policy = review_policy or group.get("review_policy")

    if mode == "ignore":
        return "skip"
    if mode == "approve_all":
        return "approve"
    if mode != "review":
        raise ValueError(f"未知 corrections 模式：{mode!r}")

    if policy == "auto_pass_only":
        return "approve" if pre_review_status == "pass" else "hold"
    if policy == "oracle":
        return "approve" if is_correct else "reject"
    if policy == "manual":
        return "hold"
    raise ValueError(f"未知 review_policy：{policy!r}")


def retrieval_overrides(group: dict) -> Dict[str, bool]:
    """这一组要改哪些检索开关（应用到 settings 上，必须在 import app.* 之后、跑之前）。"""
    allowed = {"hybrid": "retrieval_hybrid", "include_experiences": "retrieval_include_experiences"}
    out: Dict[str, bool] = {}
    for key, value in (group.get("retrieval") or {}).items():
        if key not in allowed:
            raise ValueError(f"未知 retrieval 开关：{key!r}（可选 {sorted(allowed)}）")
        out[allowed[key]] = bool(value)
    return out
