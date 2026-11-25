"""回灌（Day 26）：Verified 经验写入经验集合，并回收关联缺口。

子模块：
- `worker`：任务排队（create_injection_task）、认领、执行、重试、缺口重问

设计前提（§3.1）：**SQLite 是唯一事实源，Chroma 只是可重建的派生索引**。
所以真正的事实是 `experiences.status = verified`；`injection_tasks` 只记录
「这条经验有没有成功进过向量库」，丢了可以整库重建。
"""
