"""新文档入库的后处理（Day 28，§4.6）。

文档入库本身走 `app.ingest.loader.ingest_document` + `VectorStore.add_document_chunks`；
本模块处理「入库之后」的三件事：

1. `recheck_gaps_for_new_doc`：新文档可能补上 open 缺口 → `resolved_by=new_document`
2. `check_new_chunks_against_experiences`：新内容与 Verified 经验矛盾 → 经验 `needs_review=True`
3. `trigger_stale_check`：过时判断（Day 29 实现，本日占位）

三者互相独立、各自吞异常：任何一个失败都不该影响上传结果，也不该影响另外两个。
"""
