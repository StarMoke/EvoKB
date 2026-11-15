# Day 9 基线评测的独立环境（设计文档 §9.7：评估必须用独立的库）
#
# 用法（Git Bash / Linux / macOS）：
#   source experiments/runs/day9_baseline/env.sh
#
# 为什么必须独立：开发库 evokb.db 里混着 Day 7 到 Day 8.11 好几代判定口径，
# 还有大量调试产生的问答记录。评估一旦读它，数字就不可信。
#
# 为什么路径要 cygpath 转换：
#   Git Bash 的 $(pwd) 给的是 /d/evokb/... 这种 MSYS 路径，Python 的 sqlite3
#   在 Windows 上不认识，会报 "unable to open database file"。
#   cygpath -m 转成 D:/evokb/... 的正斜杠 Windows 路径，SQLite 和 Chroma 都认。
#   在 Linux / macOS 上没有 cygpath，走原样路径分支。

_RUN_DIR_RAW="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
if command -v cygpath >/dev/null 2>&1; then
    _RUN_DIR="$(cygpath -m "$_RUN_DIR_RAW")"
else
    _RUN_DIR="$_RUN_DIR_RAW"
fi

mkdir -p "$_RUN_DIR_RAW/chroma" "$_RUN_DIR_RAW/uploads"

export DATABASE_URL="sqlite:///$_RUN_DIR/evokb.db"
export CHROMA_PATH="$_RUN_DIR/chroma"
export UPLOAD_DIR="$_RUN_DIR/uploads"

# 单独缓存：开发时的缓存和评估时的缓存混在一起，"重跑结果一致"就说不清了
export LLM_CACHE_PATH="$_RUN_DIR/llm_cache.db"

echo "Day 9 评测环境已设置："
echo "  DATABASE_URL   = $DATABASE_URL"
echo "  CHROMA_PATH    = $CHROMA_PATH"
echo "  UPLOAD_DIR     = $UPLOAD_DIR"
echo "  LLM_CACHE_PATH = $LLM_CACHE_PATH"
