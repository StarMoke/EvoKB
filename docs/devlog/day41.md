# Day 41 · 工程小件：许可证 / CI / 变更记录 / 上传限制 / 最小鉴权（2026-12-06）

> 外部评审第五档（工程成熟度），挑的都是"便宜且真能让仓库更像能交付"的：
> **不做**多租户/SSO/分布式（设计文档的非目标），也不为了"看起来工程化"去装 pre-commit/加中间件层。

---

## 1. 交付物

| 文件 | 内容 |
|---|---|
| `LICENSE` | MIT（版权人写 `EvoKB contributors`；要改成你名字就一行） |
| `.github/workflows/ci.yml` | `uv sync --frozen` → `ruff check` → `pytest -q`，**不需要 API Key** |
| `CHANGELOG.md` | 按 tag 倒序 v1.0–v1.6 |
| `app/config.py` | 新增 `max_upload_mb` / `allowed_upload_ext` / `api_key` |
| `app/api/kb.py` | 扩展名白名单（415）+ 边写边计数（413），超限**不留残文件** |
| `app/main.py` | 中间件：`api_key` 非空时要求 `X-API-Key`，`/api/health` 豁免 |
| `ui/client.py` | 设了 `EVOKB_API_KEY` 就自动带 `X-API-Key` |
| `tests/test_upload_and_auth.py` | 8 条 |
| `tests/test_repo_hygiene.py` | 4 条（许可证 / CHANGELOG 覆盖每个 tag / CI 内容 / .env.example） |

## 2. 「CI 不需要 Key」是怎么验证的（不是拍胸脯）

本地用 **CI 同款环境**跑全量：

```powershell
$env:LLM_API_KEY="sk-ci-placeholder"; $env:LLM_BASE_URL="http://127.0.0.1:9"
$env:LLM_CACHE_ENABLED="false"; $env:PRELOAD_MODELS="false"
uv run pytest -q      # → 838 passed（5 分钟）
```

假 Key + 打不通的 base_url + 关缓存，等于「没有模型可用」。这说明测试里的 LLM/嵌入模型**全部被 fake**，
CI 不会因为没配 Key 而红——这条比在 workflow 里写 `continue-on-error` 诚实得多。

## 3. 上传限制：两个数字与一个被自己吞掉的错误码

- 扩展名不在白名单 → **415**（不是 400：文件名没问题，是类型不支持）
- 超过 `max_upload_mb`（默认 20）→ **413**，且**超限文件不留在磁盘**（边写边计数，1MB 一片）
- **真 bug**：`upload_document` 原来是 `try: ... except Exception → 500`，把 415/413 **吞成 500**。
  新测试一把抓出来（`test_rejects_oversized_file_and_leaves_no_file`），改成先 `except HTTPException: raise`。
  这就是"补测试"的价值：不写这条，用户看到的永远是 500。

## 4. 最小鉴权：默认关，一设就生效

- `API_KEY` 为空 → 完全开放（本地演示/实验脚本不受影响）
- 设了 → 所有 `/api/*` 要求 `X-API-Key`，**`/api/health` 豁免**（否则探活被 401 掉）
- 前端：设 `EVOKB_API_KEY` 即可；脚本调用自己带头

真机验证（`API_KEY=secret-1` 起服务）：

```
/api/health 无头 → 200（豁免）
/api/kb 无头     → 401
/api/kb 正确头   → 200
/api/kb 错误头   → 401
```

## 5. 测试

新增 12 条（8 + 4），全量 **838 passed**（在 CI 同款无 Key 环境下跑）。`ruff` 干净。

## 6. 遗留

1. **LICENSE 版权人**：现在是 `EvoKB contributors`，你要写本名/Mail 直接改一行；
2. **CI badge**：仓库还没有 remote，README 里先不放 badge（放了会 404）。推到 GitHub 后再加；
3. **没加 pre-commit**：现有「每日收尾」是手动 `ruff + pytest`，加钩子收益不大、会多一个依赖；
4. **鉴权只到"单 Key"**：多用户/角色/审计属非目标，写在 README 局限里。
