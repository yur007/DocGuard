#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
无损压缩 DocSearch 索引库：
将 chunks_fts 从默认 detail=full 转换为紧凑的 detail=column，并执行 VACUUM 回收磁盘空间。
全程 100% 保留 documents 表与 chunks 表中的所有 24 万+ AI 语义向量，零重算向量。
"""

import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "DocSearch_v1.0" / "docsearch.db"


def get_total_db_mb(db: Path) -> float:
    total = db.stat().st_size if db.exists() else 0
    for suffix in ("-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            total += p.stat().st_size
    return total / (1024 * 1024)


def compact_fts(db_path: Path = DB_PATH):
    if not db_path.exists():
        print(f"[错误] 未找到数据库: {db_path}")
        return 1

    before_mb = get_total_db_mb(db_path)
    t0 = time.time()
    print(f"[开始] 当前索引库总占用: {before_mb:.1f} MB")

    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.execute("PRAGMA busy_timeout=30000;")

    # Check current schema
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='chunks_fts'"
    ).fetchone()
    if not row:
        print("[错误] 未找到 chunks_fts 表")
        conn.close()
        return 1

    old_sql = row[0] or ""
    if "detail=column" in old_sql.lower():
        print("[提示] chunks_fts 已经是 detail=column 紧凑模式，直接执行 VACUUM 整理空间...")
    else:
        orig_cnt = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        vec_cnt = conn.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
        print(f"[核对] 现有 FTS5 记录: {orig_cnt} 条 | AI 语义向量: {vec_cnt} 条（保持不动）")

        conn.execute("DROP TABLE IF EXISTS chunks_fts_compact")
        conn.execute(
            """
            CREATE VIRTUAL TABLE chunks_fts_compact USING fts5(
                chunk_id UNINDEXED,
                doc_id UNINDEXED,
                tokens,
                detail=column
            )
            """
        )
        print("[步骤 1/3] 正在无损迁移倒排索引至紧凑格式 (detail=column)...")
        conn.execute(
            "INSERT INTO chunks_fts_compact (chunk_id, doc_id, tokens) SELECT chunk_id, doc_id, tokens FROM chunks_fts"
        )
        conn.commit()

        new_cnt = conn.execute("SELECT COUNT(*) FROM chunks_fts_compact").fetchone()[0]
        assert new_cnt == orig_cnt, f"行数不一致: {new_cnt} != {orig_cnt}"

        print("[步骤 2/3] 校验行数 100% 一致，正在切换新表...")
        conn.execute("DROP TABLE chunks_fts")
        conn.execute("ALTER TABLE chunks_fts_compact RENAME TO chunks_fts")
        conn.commit()

    print("[步骤 3/3] 正在执行 WAL Checkpoint 与 VACUUM 回收磁盘空间（约需 15~45 秒）...")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    conn.execute("VACUUM;")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    conn.close()

    after_mb = get_total_db_mb(db_path)
    saved_mb = before_mb - after_mb
    print(f"[完成] 压缩耗时: {time.time() - t0:.1f}s")
    print(f"[结果] 压缩前: {before_mb:.1f} MB -> 压缩后: {after_mb:.1f} MB（净释放 {saved_mb:.1f} MB，瘦身 {saved_mb * 100 / max(1, before_mb):.1f}%）")
    return 0


if __name__ == "__main__":
    raise SystemExit(compact_fts())
