#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DocGuard v1.0 - 本地文档安全归档与权重去重器
安全红线:
  1. 严格扩展名白名单，绝不触碰代码、数据库或系统文件。
  2. 全程零物理删除（代码无 remove/unlink/rmtree），仅执行安全移动。
  3. 强制两步走：先只读体检生成 HTML 报告，人工确认后再执行移动。
  4. 每次移动自动生成操作台账（CSV）与一键还原脚本（.bat）。
"""

import csv
import datetime
import hashlib
import html
import json
import os
import re
import shutil
import stat
import sys
import webbrowser
from collections import defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = SCRIPT_DIR / "docguard_config.json"
EXAMPLE_CONFIG_PATH = SCRIPT_DIR / "docguard_config.example.json"
PLAN_PATH = SCRIPT_DIR / "plan_latest.json"
APPROVED_PLAN_PATH = SCRIPT_DIR / "approved_plan.json"
LOGS_DIR = SCRIPT_DIR / "logs"

DOC_FAMILY_MAP = {
    ".docx": "doc",
    ".doc": "doc",
    ".pdf": "doc",
    ".pptx": "ppt",
    ".ppt": "ppt",
    ".xlsx": "xls",
    ".xls": "xls",
}


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict:
    if not config_path.exists():
        if config_path == DEFAULT_CONFIG_PATH and EXAMPLE_CONFIG_PATH.exists():
            shutil.copy2(EXAMPLE_CONFIG_PATH, config_path)
        else:
            raise FileNotFoundError(f"未找到配置文件: {config_path}")
    with open(config_path, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(
                f"配置文件 JSON 格式错误（第 {e.lineno} 行第 {e.colno} 列）：{e.msg}。"
                "常见原因：数组元素之间缺少英文逗号，或 Windows 路径中的反斜杠 \\ 未双写为 \\\\。"
                "建议使用可视化控制台修改配置。"
            ) from e


def save_config(cfg: dict, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")


def normalize_ext(path: Path) -> str:
    return path.suffix.lower()


def is_excluded_dir(dir_name: str, excluded_names: set) -> bool:
    if not dir_name:
        return True
    if dir_name.startswith("."):
        return True
    return dir_name.lower() in excluded_names


def is_valid_doc_file(file_path: Path, allowed_exts: set) -> bool:
    name = file_path.name
    if name.startswith("~$") or name.startswith("."):
        return False
    return normalize_ext(file_path) in allowed_exts


def normalize_dir_path(path: Path) -> str:
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    return os.path.normcase(os.path.normpath(resolved))


def is_excluded_path(dir_path: Path, excluded_path_norms: set) -> bool:
    if not excluded_path_norms:
        return False
    norm = normalize_dir_path(dir_path)
    for ex in excluded_path_norms:
        if norm == ex or norm.startswith(ex + os.sep):
            return True
    return False


def iter_tier_files(
    roots: list,
    allowed_exts: set,
    excluded_names: set,
    excluded_paths: list = None,
):
    """Yield Path objects for valid documents under configured root directories."""
    excluded_path_norms = {
        normalize_dir_path(Path(p.strip()))
        for p in (excluded_paths or [])
        if p and str(p).strip()
    }
    missing_roots = []
    files = []
    seen = set()
    for raw_root in roots:
        if not raw_root or not raw_root.strip():
            continue
        root_path = Path(raw_root)
        if not root_path.exists():
            missing_roots.append(raw_root)
            continue
        if is_excluded_path(root_path, excluded_path_norms):
            continue
        for dirpath, dirnames, filenames in os.walk(root_path):
            # Prune excluded directories (by name or full path) in-place
            dirnames[:] = [
                d
                for d in dirnames
                if not is_excluded_dir(d, excluded_names)
                and not is_excluded_path(Path(dirpath) / d, excluded_path_norms)
            ]
            for fn in filenames:
                fp = Path(dirpath) / fn
                if not is_valid_doc_file(fp, allowed_exts):
                    continue
                try:
                    resolved = str(fp.resolve())
                except OSError:
                    resolved = str(fp)
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(fp)
    return files, missing_roots


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    for unit in ("KB", "MB", "GB"):
        num_bytes /= 1024.0
        if num_bytes < 1024.0:
            return f"{num_bytes:.2f} {unit}"
    return f"{num_bytes:.2f} TB"


def parse_version_info(file_path: Path, cfg: dict) -> dict:
    """
    Parse version metadata and extract normalized base title for a document.
    Handles patterns such as:
      - 0425V2-年度核心项目总体规划方案（草案）.docx
      - 0514-年度核心项目总体规划方案(1).docx
      - 0516-年度核心项目总体规划方案（标注修改）.docx
      - 0516-年度核心项目总体规划方案-1.pdf
      - 0520-年度核心项目总体规划方案v1.docx
      - 20260521_年度核心项目总体规划方案_定稿.docx
    """
    stem = file_path.stem
    ext = normalize_ext(file_path)
    family = DOC_FAMILY_MAP.get(ext, "other")

    final_kws = cfg.get("final_keywords", [])
    annotated_kws = cfg.get("annotated_keywords", [])
    noise_tokens = cfg.get("draft_noise_tokens", [])

    is_final = any(kw.lower() in stem.lower() for kw in final_kws)
    is_annotated = any(kw.lower() in stem.lower() for kw in annotated_kws)

    # Detect duplicate download copy suffix like (1), (2), （1）, - 副本
    has_copy_suffix = bool(
        re.search(r"[\(（]\s*\d+\s*[\)）]\s*$", stem)
        or re.search(r"[-_\s]*副本\s*\d*\s*$", stem)
    )

    working = stem.strip()

    # 1. Extract date token (YYYYMMDD, YYYY-MM-DD, YYYY.MM.DD, or leading/trailing MMDD)
    date_num = 0
    m_full = re.search(r"(20\d{2})[-._]?([01]\d)[-._]?([0-3]\d)", working)
    if m_full:
        y, mo, d = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            date_num = y * 10000 + mo * 100 + d
            working = working[: m_full.start()] + " " + working[m_full.end() :]
    else:
        # Leading MMDD (e.g. 0425, 0521) optionally followed by V2 / - / _ / space
        m_md = re.match(r"^\s*([01]\d)([0-3]\d)(?=[vV\d\-_\s\u4e00-\u9fff]|$)", working)
        if m_md:
            mo, d = int(m_md.group(1)), int(m_md.group(2))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                try:
                    mtime_year = datetime.datetime.fromtimestamp(
                        file_path.stat().st_mtime
                    ).year
                except OSError:
                    mtime_year = datetime.datetime.now().year
                date_num = mtime_year * 10000 + mo * 100 + d
                working = working[m_md.end() :]
        else:
            # Trailing MMDD
            m_md_end = re.search(r"[-_\s]([01]\d)([0-3]\d)\s*$", working)
            if m_md_end:
                mo, d = int(m_md_end.group(1)), int(m_md_end.group(2))
                if 1 <= mo <= 12 and 1 <= d <= 31:
                    try:
                        mtime_year = datetime.datetime.fromtimestamp(
                            file_path.stat().st_mtime
                        ).year
                    except OSError:
                        mtime_year = datetime.datetime.now().year
                    date_num = mtime_year * 10000 + mo * 100 + d
                    working = working[: m_md_end.start()]

    # 2. Extract version number (V1, v2.1, -1, _2 at boundary)
    version_num = 0.0
    m_ver = re.search(r"(?i)(?:^|[\s\-_（(])v(\d+(?:\.\d+)?)(?=[\s\-_）)]|$)", working)
    if not m_ver:
        m_ver = re.search(r"(?i)v(\d+(?:\.\d+)?)\s*$", working)
    if not m_ver:
        m_ver = re.search(r"(?i)^v(\d+(?:\.\d+)?)", working.strip())
    if m_ver:
        version_num = float(m_ver.group(1))
        working = working[: m_ver.start()] + " " + working[m_ver.end() :]

    # Trailing -1 / _2 revision suffix (not inside parentheses)
    m_rev = re.search(r"[-_](\d{1,2})\s*$", working)
    if m_rev and version_num == 0.0:
        version_num = float(m_rev.group(1)) * 0.1
        working = working[: m_rev.start()]

    # 3. Strip trailing duplicate copy markers (1), (2), （1）, 副本
    working = re.sub(r"[\(（]\s*\d+\s*[\)）]\s*$", "", working)
    working = re.sub(r"[-_\s]*副本\s*\d*\s*$", "", working)

    # 4. Strip parenthetical draft/status tags like （草案） / (标注修改) / （定稿）
    all_tags = sorted(
        set(noise_tokens + final_kws + annotated_kws), key=len, reverse=True
    )
    for tag in all_tags:
        esc = re.escape(tag)
        working = re.sub(rf"[\(（\[]\s*{esc}\s*[\)）\]]", "", working, flags=re.I)
    for tag in all_tags:
        esc = re.escape(tag)
        working = re.sub(rf"(?:^|[\s\-_]){esc}(?=[\s\-_]|$)", "", working, flags=re.I)

    # Remove empty brackets and normalize punctuation/whitespace
    working = re.sub(r"[\(（\[]\s*[\)）\]]", "", working)
    working = re.sub(r"^[\s\-_—·.]+|[\s\-_—·.]+$", "", working)
    base_title = re.sub(r"[\s\-_—·]+", "", working).lower()

    try:
        st = file_path.stat()
        mtime = st.st_mtime
        size = st.st_size
    except OSError:
        mtime = 0.0
        size = 0

    return {
        "path": file_path,
        "ext": ext,
        "family": family,
        "base_title": base_title,
        "is_final": is_final,
        "is_annotated": is_annotated,
        "has_copy_suffix": has_copy_suffix,
        "date_num": date_num,
        "version_num": version_num,
        "mtime": mtime,
        "size": size,
    }


def version_rank_key(info: dict):
    """Higher tuple = newer / more authoritative version."""
    return (
        1 if info["is_final"] else 0,
        info["date_num"],
        info["version_num"],
        0 if info["has_copy_suffix"] else 1,
        0 if info["is_annotated"] else 1,
        info["mtime"],
    )


def scan_version_chains(t1_files: list, cfg: dict) -> list:
    """
    Engine 1: Project-internal version chain cold archiving.
    Groups files strictly within the same parent folder + doc family + base_title.
    """
    groups = defaultdict(list)
    for fp in t1_files:
        info = parse_version_info(fp, cfg)
        if len(info["base_title"]) < 2:
            continue
        key = (str(fp.parent), info["family"], info["base_title"])
        groups[key].append(info)

    archive_dir_name = cfg.get("archive_folder_name", "_历史版本归档")
    annotated_sub = cfg.get("annotated_subfolder_name", "批注记录")
    keep_docx_pdf = bool(cfg.get("keep_latest_docx_and_pdf_together", True))

    proposals = []
    for (parent_str, family, base_title), items in groups.items():
        if len(items) < 2:
            continue

        items_sorted = sorted(items, key=version_rank_key, reverse=True)
        winner = items_sorted[0]
        kept = [winner]

        # If enabled, keep both latest .docx/.doc and matching latest .pdf in main folder
        if keep_docx_pdf and family == "doc":
            winner_is_pdf = winner["ext"] == ".pdf"
            companion_candidates = [
                it
                for it in items_sorted[1:]
                if (it["ext"] != ".pdf" if winner_is_pdf else it["ext"] == ".pdf")
                and it["date_num"] == winner["date_num"]
                and it["version_num"] == winner["version_num"]
            ]
            if companion_candidates:
                kept.append(companion_candidates[0])

        kept_paths = {k["path"] for k in kept}
        kept_names = "、".join(k["path"].name for k in kept)

        for it in items_sorted:
            if it["path"] in kept_paths:
                continue
            parent_dir = it["path"].parent
            if it["is_annotated"]:
                target_dir = parent_dir / archive_dir_name / annotated_sub
                reason = f"历史批注/修订稿（最新保留：{kept_names}），归入批注记录子目录"
            else:
                target_dir = parent_dir / archive_dir_name
                reason = f"同目录历史迭代草稿/重复编号（最新保留：{kept_names}）"

            proposals.append(
                {
                    "engine": "version_archive",
                    "group_label": base_title,
                    "source": str(it["path"]),
                    "target": str(target_dir / it["path"].name),
                    "keep_ref": str(winner["path"]),
                    "keep_names": kept_names,
                    "size": it["size"],
                    "is_annotated": it["is_annotated"],
                    "default_checked": True,
                    "reason": reason,
                }
            )
    return proposals


DEFAULT_T1_WEAK_DIR_KEYWORDS = [
    "集中交作业",
    "汇总",
    "反馈",
    "备份",
    "副本",
    "临时",
    "草稿",
    "待整理",
    "旧版",
    "copy",
    "backup",
    "temp",
    "tmp",
    "old",
]


def _extract_semantic_tokens(text: str) -> set:
    """Extract meaningful CJK (2+ chars) and alphanumeric (3+ chars) tokens."""
    cleaned = re.sub(r"\d+(?:\.\d+)*", " ", text)
    tokens = set()
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", cleaned):
        if len(seg) <= 4:
            tokens.add(seg)
        else:
            # Add 2-char and 3-char sliding grams for robust partial overlap
            for n in (2, 3):
                for i in range(0, len(seg) - n + 1):
                    tokens.add(seg[i : i + n])
    for seg in re.findall(r"[A-Za-z]{3,}", cleaned):
        tokens.add(seg.lower())
    return tokens


def score_t1_file(fp: Path, cfg: dict) -> tuple:
    """
    Score a T1 file for authority / canonical retention based on directory context
    and naming completeness (no hardcoded top-level folder bias).
    """
    score = 0
    reasons = []
    stem = fp.stem
    stem_lower = stem.lower()

    weak_dir_kws = [
        k.lower()
        for k in cfg.get("t1_weak_dir_keywords", DEFAULT_T1_WEAK_DIR_KEYWORDS)
    ]
    final_kws = [k.lower() for k in cfg.get("final_keywords", [])]
    noise_kws = [k.lower() for k in cfg.get("draft_noise_tokens", [])]

    # 1. Weak / temporary / aggregation directory penalty
    parent_parts = [p for p in fp.parent.parts if p and not p.endswith(":\\")]
    weak_hits = []
    for part in parent_parts:
        pl = part.lower()
        for kw in weak_dir_kws:
            if kw in pl:
                weak_hits.append(kw)
                break
    if weak_hits:
        score -= 22 * len(weak_hits)
        reasons.append(f"路径含弱归集词({','.join(weak_hits[:2])})")

    # 2. Directory-to-filename semantic inheritance
    recent_parents = " ".join(parent_parts[-3:])
    dir_tokens = _extract_semantic_tokens(recent_parents)
    file_tokens = _extract_semantic_tokens(stem)
    overlap = dir_tokens & file_tokens
    if overlap:
        bonus = min(30, len(overlap) * 6)
        score += bonus
        reasons.append("与所在目录主题高度契合")

    # 3. Formal naming markers (date, bracketed tag, attachment prefix, final keyword)
    formal_hits = 0
    if any(kw in stem_lower for kw in final_kws):
        score += 18
        formal_hits += 1
    if re.search(r"(?:20\d{2}[-._]?[01]\d[-._]?[0-3]\d|(?:^|[\s\-_【\[])([01]\d[0-3]\d)(?=[\s\-_】\]\u4e00-\u9fff]))", stem):
        score += 14
        formal_hits += 1
    if re.search(r"^(?:【[^】]+】|附件\s*\d+|关于)", stem.strip()):
        score += 14
        formal_hits += 1
    if formal_hits:
        reasons.append("含正式/日期/文号标识")

    # 4. Copy / draft penalty
    if re.search(r"[\(（]\s*\d+\s*[\)）]\s*$", stem) or re.search(r"[-_\s]*副本\s*\d*\s*$", stem):
        score -= 28
        reasons.append("含重复副本后缀")
    elif any(kw in stem_lower for kw in noise_kws):
        score -= 12
        reasons.append("含草稿/临时词")

    # 5. Full-name completeness (after stripping pure copy markers)
    clean_name = re.sub(r"[\(（]\s*\d+\s*[\)）]\s*$", "", stem).strip()
    clean_name = re.sub(r"[\s\-_]+", "", clean_name)
    len_bonus = min(20, len(clean_name) // 2)
    score += len_bonus
    if len(clean_name) >= 14:
        reasons.append("命名信息更完整")

    # 6. Mild preference for shallower directory nesting
    score -= len(parent_parts)

    return score, reasons


def enrich_t1_duplicates(
    t1_warnings: list,
    cfg: dict,
    t1_dir_counts: dict = None,
) -> tuple:
    """
    Enrich T1 internal duplicate warnings with:
      1) Per-group authority scoring & recommended keeper (for same-dir & cross-dir files)
      2) Folder-pair aggregation (for bulk cross-directory folder duplicates)
    """
    allowed_exts = {e.lower() for e in cfg.get("allowed_extensions", [])}
    dir_counts = dict(t1_dir_counts) if t1_dir_counts is not None else {}

    def get_dir_count(dir_str: str) -> int:
        if dir_str in dir_counts:
            return dir_counts[dir_str]
        cnt = 0
        try:
            dp = Path(dir_str)
            if dp.is_dir():
                for child in dp.iterdir():
                    if child.is_file() and is_valid_doc_file(child, allowed_exts):
                        cnt += 1
        except OSError:
            pass
        dir_counts[dir_str] = cnt
        return cnt

    enriched_warnings = []
    pair_buckets = defaultdict(lambda: {"a_files": set(), "b_files": set(), "pairs": [], "size_sum": 0})
    weak_dir_kws = [
        k.lower()
        for k in cfg.get("t1_weak_dir_keywords", DEFAULT_T1_WEAK_DIR_KEYWORDS)
    ]

    for g_idx, w in enumerate(t1_warnings, start=1):
        raw_paths = w.get("paths", [])
        if len(raw_paths) < 2:
            continue
        file_infos = []
        parents = set()
        for raw_p in raw_paths:
            fp = Path(raw_p)
            sc, reasons = score_t1_file(fp, cfg)
            parent_str = str(fp.parent)
            parents.add(parent_str)
            file_infos.append(
                {
                    "path": raw_p,
                    "filename": fp.name,
                    "parent": parent_str,
                    "ext": normalize_ext(fp),
                    "score": sc,
                    "reasons": reasons,
                }
            )

        # Pick recommended keeper (highest score, tie-break by filename length desc)
        best_idx = max(
            range(len(file_infos)),
            key=lambda i: (file_infos[i]["score"], len(file_infos[i]["filename"])),
        )
        best_f = file_infos[best_idx]
        kind = "same_dir_diff_name" if len(parents) == 1 else "cross_dir"
        summary_reasons = "、".join(best_f["reasons"][:2]) if best_f["reasons"] else "综合评分最优"
        recommend_summary = f"推荐保留「{best_f['filename']}」（{summary_reasons}）"

        enriched_warnings.append(
            {
                "group_id": g_idx,
                "sha256": w.get("sha256", ""),
                "size": int(w.get("size", 0)),
                "kind": kind,
                "paths": raw_paths,
                "files": file_infos,
                "recommended_keep_index": best_idx,
                "recommend_summary": recommend_summary,
            }
        )

        # Accumulate cross-directory folder pairs
        if len(parents) >= 2:
            by_parent = defaultdict(list)
            for fi in file_infos:
                by_parent[fi["parent"]].append(fi)
            sorted_parents = sorted(by_parent.keys())
            sz = int(w.get("size", 0))
            for i in range(len(sorted_parents)):
                for j in range(i + 1, len(sorted_parents)):
                    da, db = sorted_parents[i], sorted_parents[j]
                    fa = by_parent[da][0]
                    fb = by_parent[db][0]
                    bucket = pair_buckets[(da, db)]
                    if fa["path"] not in bucket["a_files"] or fb["path"] not in bucket["b_files"]:
                        bucket["a_files"].add(fa["path"])
                        bucket["b_files"].add(fb["path"])
                        bucket["pairs"].append(
                            {
                                "file_a": fa["path"],
                                "name_a": fa["filename"],
                                "score_a": fa["score"],
                                "file_b": fb["path"],
                                "name_b": fb["filename"],
                                "score_b": fb["score"],
                                "size": sz,
                            }
                        )
                        bucket["size_sum"] += sz

    def dir_weak_penalty(d_str: str) -> int:
        parts = [p.lower() for p in Path(d_str).parts if p and not p.endswith(":\\")]
        hits = sum(1 for p in parts if any(kw in p for kw in weak_dir_kws))
        return hits

    folder_pairs = []
    for (da, db), bucket in pair_buckets.items():
        dup_cnt = len(bucket["pairs"])
        a_total = max(len(bucket["a_files"]), get_dir_count(da))
        b_total = max(len(bucket["b_files"]), get_dir_count(db))
        a_unique = max(0, a_total - len(bucket["a_files"]))
        b_unique = max(0, b_total - len(bucket["b_files"]))
        is_a_subset = a_unique == 0 and a_total > 0
        is_b_subset = b_unique == 0 and b_total > 0

        # Include pairs with >= 2 duplicate files, or where either folder is a 100% subset
        if dup_cnt < 2 and not (is_a_subset or is_b_subset):
            continue

        avg_sa = sum(p["score_a"] for p in bucket["pairs"]) / dup_cnt
        avg_sb = sum(p["score_b"] for p in bucket["pairs"]) / dup_cnt
        weak_a = dir_weak_penalty(da)
        weak_b = dir_weak_penalty(db)

        if is_b_subset and not is_a_subset:
            rec_keep = "a"
            rec_reason = "右侧目录 100% 重复且无独有文件，建议保留左侧"
        elif is_a_subset and not is_b_subset:
            rec_keep = "b"
            rec_reason = "左侧目录 100% 重复且无独有文件，建议保留右侧"
        elif weak_a != weak_b:
            rec_keep = "a" if weak_a < weak_b else "b"
            rec_reason = "优先保留不含汇总/反馈/临时等弱归集词的目录"
        elif a_unique != b_unique:
            rec_keep = "a" if a_unique > b_unique else "b"
            rec_reason = "优先保留独有文件更多的目录，减少目录碎片"
        elif abs(avg_sa - avg_sb) >= 1.0:
            rec_keep = "a" if avg_sa >= avg_sb else "b"
            rec_reason = "优先保留文件命名与目录语义契合度更高的一侧"
        else:
            rec_keep = "a" if len(Path(da).parts) <= len(Path(db).parts) else "b"
            rec_reason = "优先保留目录层级更浅的一侧"

        folder_pairs.append(
            {
                "dir_a": da,
                "dir_b": db,
                "dup_count": dup_cnt,
                "dup_size": bucket["size_sum"],
                "a_total": a_total,
                "b_total": b_total,
                "a_unique": a_unique,
                "b_unique": b_unique,
                "is_a_subset": is_a_subset,
                "is_b_subset": is_b_subset,
                "recommended_keep": rec_keep,
                "recommend_reason": rec_reason,
                "files_a": sorted(bucket["a_files"]),
                "files_b": sorted(bucket["b_files"]),
                "sample_pairs": bucket["pairs"][:30],
            }
        )

    folder_pairs.sort(key=lambda x: (x["dup_count"], x["dup_size"]), reverse=True)
    for idx, fp_item in enumerate(folder_pairs, start=1):
        fp_item["pair_id"] = idx

    return enriched_warnings, folder_pairs


def win_long_path(p: Path) -> str:
    """Return Windows extended-length path (\\\\?\\...) when needed to bypass MAX_PATH (260)."""
    s = os.path.abspath(str(p))
    if os.name == "nt" and len(s) >= 240 and not s.startswith("\\\\?\\"):
        if s.startswith("\\\\"):
            return "\\\\?\\UNC\\" + s[2:]
        return "\\\\?\\" + s
    return s


def make_quarantine_target(src: Path, quarantine_root: Path, date_tag: str) -> Path:
    drive = src.drive.replace(":", "").strip() or "DRIVE"
    rel_parts = src.parts[1:] if src.drive else src.parts
    candidate = quarantine_root / date_tag / drive / Path(*rel_parts)
    if os.name == "nt" and len(str(candidate)) > 235:
        h8 = hashlib.sha1(str(src).encode("utf-8", errors="replace")).hexdigest()[:8]
        max_name_len = 120
        stem = src.stem
        suffix = src.suffix
        if len(stem) + len(suffix) > max_name_len:
            stem = stem[: max(20, max_name_len - len(suffix))]
        return quarantine_root / date_tag / "_超长路径隔离" / f"{h8}_{stem}{suffix}"
    return candidate


def scan_authority_dedup(
    t1_files: list, t2_files: list, t3_files: list, cfg: dict, date_tag: str
):
    """
    Engine 2: Cross-directory authority-weighted deduplication (SHA-256 exact match).
    T1 (100) > T2 (50) > T3 (10).
    """
    all_entries = []
    for tier_name, weight, flist in [
        ("T1_core", 100, t1_files),
        ("T2_sync", 50, t2_files),
        ("T3_cache", 10, t3_files),
    ]:
        for fp in flist:
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            if sz == 0:
                continue
            all_entries.append({"path": fp, "tier": tier_name, "weight": weight, "size": sz})

    # Fast size pre-filter
    by_size = defaultdict(list)
    for ent in all_entries:
        by_size[ent["size"]].append(ent)

    by_hash = defaultdict(list)
    for sz, group in by_size.items():
        if len(group) < 2:
            continue
        for ent in group:
            try:
                h = sha256_file(ent["path"])
            except OSError:
                continue
            ent["sha256"] = h
            by_hash[h].append(ent)

    quarantine_root = Path(cfg.get("quarantine_root", r"D:\_安全隔离待删区"))
    dedup_proposals = []
    t1_internal_warnings = []
    matched_t3_paths = set()

    for h, group in by_hash.items():
        if len(group) < 2:
            continue
        t1s = [e for e in group if e["tier"] == "T1_core"]
        t2s = [e for e in group if e["tier"] == "T2_sync"]
        t3s = [e for e in group if e["tier"] == "T3_cache"]

        # Rule 1: T1 vs T3 -> Keep T1, quarantine T3 (checked by default)
        if t1s and t3s:
            keeper = t1s[0]
            for e in t3s:
                matched_t3_paths.add(str(e["path"]))
                dedup_proposals.append(
                    {
                        "engine": "authority_dedup",
                        "group_label": h[:10],
                        "source": str(e["path"]),
                        "target": str(make_quarantine_target(e["path"], quarantine_root, date_tag)),
                        "keep_ref": str(keeper["path"]),
                        "keep_names": keeper["path"].name,
                        "size": e["size"],
                        "sha256": h,
                        "default_checked": True,
                        "reason": f"T3缓存与T1正式区内容100%一致（保留T1：{keeper['path']}）",
                    }
                )

        # Rule 2: T1 vs T2 -> Keep T1, prompt T2 (unchecked by default)
        if t1s and t2s:
            keeper = t1s[0]
            for e in t2s:
                dedup_proposals.append(
                    {
                        "engine": "authority_dedup",
                        "group_label": h[:10],
                        "source": str(e["path"]),
                        "target": str(make_quarantine_target(e["path"], quarantine_root, date_tag)),
                        "keep_ref": str(keeper["path"]),
                        "keep_names": keeper["path"].name,
                        "size": e["size"],
                        "sha256": h,
                        "default_checked": False,
                        "reason": f"T2云盘与T1正式区内容一致（默认不勾选，防云盘同步误删）",
                    }
                )

        # Rule 3: T1 internal duplicates -> Read-only warning, never auto-move
        if len(t1s) >= 2:
            t1_internal_warnings.append(
                {
                    "sha256": h[:12],
                    "size": t1s[0]["size"],
                    "paths": [str(e["path"]) for e in t1s],
                }
            )

        # T3-only internal duplicates (no T1/T2) -> keep newest T3, quarantine extra T3 copies
        if not t1s and not t2s and len(t3s) >= 2:
            t3_sorted = sorted(
                t3s,
                key=lambda x: (
                    0 if re.search(r"[\(（]\s*\d+\s*[\)）]\s*$", x["path"].stem) else 1,
                    x["path"].stat().st_mtime if x["path"].exists() else 0,
                ),
                reverse=True,
            )
            keeper = t3_sorted[0]
            for e in t3_sorted[1:]:
                matched_t3_paths.add(str(e["path"]))
                dedup_proposals.append(
                    {
                        "engine": "authority_dedup",
                        "group_label": h[:10],
                        "source": str(e["path"]),
                        "target": str(make_quarantine_target(e["path"], quarantine_root, date_tag)),
                        "keep_ref": str(keeper["path"]),
                        "keep_names": keeper["path"].name,
                        "size": e["size"],
                        "sha256": h,
                        "default_checked": True,
                        "reason": f"T3缓存区内重复副本（保留1份孤本：{keeper['path'].name}）",
                    }
                )

    # Rule 4: T3 orphans (not present in T1 or T2) -> never auto-move, list for review
    t3_orphans = []
    for fp in t3_files:
        if str(fp) not in matched_t3_paths:
            try:
                sz = fp.stat().st_size
                mt = datetime.datetime.fromtimestamp(fp.stat().st_mtime).strftime("%Y-%m-%d")
            except OSError:
                sz, mt = 0, "-"
            t3_orphans.append({"path": str(fp), "size": sz, "mtime": mt})

    return dedup_proposals, t1_internal_warnings, t3_orphans


def generate_html_report(plan: dict, report_path: Path):
    items = plan["items"]
    t1_warns = plan["t1_internal_warnings"]
    t3_orphans = plan["t3_orphans"]
    missing = plan["missing_roots"]

    ver_items = [i for i in items if i["engine"] == "version_archive"]
    dedup_items = [i for i in items if i["engine"] == "authority_dedup"]
    total_move_bytes = sum(i["size"] for i in items if i["default_checked"])

    def row_html(it):
        checked = "checked" if it["default_checked"] else ""
        badge = (
            '<span class="badge badge-ver">版本冷归档</span>'
            if it["engine"] == "version_archive"
            else '<span class="badge badge-dedup">权重去重</span>'
        )
        if it.get("is_annotated"):
            badge += ' <span class="badge badge-note">含批注</span>'
        return f"""
        <tr data-id="{it['id']}" data-engine="{it['engine']}">
          <td style="text-align:center;">
            <input type="checkbox" class="item-cb" data-id="{it['id']}" data-engine="{it['engine']}" {checked} onchange="updateStats()">
          </td>
          <td>{badge}</td>
          <td class="path-cell">
            <div class="src-path">{html.escape(it['source'])}</div>
            <div class="reason">{html.escape(it['reason'])}</div>
          </td>
          <td class="path-cell">
            <div class="dst-path">{html.escape(it['target'])}</div>
          </td>
          <td class="num-cell">{format_size(it['size'])}</td>
        </tr>"""

    rows_html = "\n".join(row_html(i) for i in items) or (
        '<tr><td colspan="5" style="text-align:center;color:#64748b;padding:24px;">未发现需要归档或去重的文档，目录非常整洁！</td></tr>'
    )

    t1_warn_html = ""
    if t1_warns:
        w_rows = []
        for w in t1_warns:
            paths_li = "".join(f"<li>{html.escape(p)}</li>" for p in w["paths"])
            w_rows.append(
                f"<tr><td><code>{w['sha256']}</code></td><td>{format_size(w['size'])}</td><td><ul>{paths_li}</ul></td></tr>"
            )
        t1_warn_html = f"""
        <section class="card">
          <h2>T1 正式工作区内部重复提醒（只看不动，请人工确认）</h2>
          <p class="hint">以下文件在正式工作区内存在多份内容完全一致的副本，可能分属不同项目引用，程序绝不自动移动。</p>
          <table>
            <thead><tr><th>指纹</th><th>大小</th><th>重复路径列表</th></tr></thead>
            <tbody>{''.join(w_rows)}</tbody>
          </table>
        </section>"""

    orphan_html = ""
    if t3_orphans:
        o_rows = "".join(
            f"<tr><td class='path-cell'>{html.escape(o['path'])}</td><td>{o['mtime']}</td><td class='num-cell'>{format_size(o['size'])}</td></tr>"
            for o in t3_orphans[:200]
        )
        more_note = (
            f"<p class='hint'>共发现 {len(t3_orphans)} 个未归档孤本，页面仅展示前 200 条。</p>"
            if len(t3_orphans) > 200
            else ""
        )
        orphan_html = f"""
        <section class="card">
          <h2>T3 缓存区未归档孤本清单（绝不移动，建议择机收编）</h2>
          <p class="hint">以下文档仅存在于缓存/下载区，在 T1/T2 正式目录中未找到副本，已自动保护。</p>
          {more_note}
          <table>
            <thead><tr><th>文件路径</th><th>修改日期</th><th>大小</th></tr></thead>
            <tbody>{o_rows}</tbody>
          </table>
        </section>"""

    missing_html = ""
    if missing:
        m_items = "、".join(html.escape(m) for m in missing)
        missing_html = f'<div class="alert">提示：以下配置路径在当前电脑未找到（已自动跳过，可在 docguard_config.json 中修改）：{m_items}</div>'

    plan_json_str = json.dumps(plan, ensure_ascii=False)

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>DocGuard 体检报告 - {plan['generated_at']}</title>
<style>
  body {{ font-family: "Microsoft YaHei", "Segoe UI", sans-serif; background:#f8fafc; color:#0f172a; margin:0; padding:24px; }}
  .container {{ max-width: 1320px; margin: 0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:center; margin-bottom:20px; }}
  h1 {{ margin:0; font-size:22px; color:#0f172a; }}
  .meta {{ color:#475569; font-size:13px; margin-top:4px; }}
  .kpi-grid {{ display:grid; grid-template-columns: repeat(5, 1fr); gap:12px; margin-bottom:20px; }}
  .kpi {{ background:#fff; border:1px solid #e2e8f0; border-radius:10px; padding:14px 16px; }}
  .kpi-label {{ font-size:12px; color:#64748b; }}
  .kpi-val {{ font-size:22px; font-weight:700; margin-top:4px; color:#0f172a; }}
  .kpi-val.accent {{ color:#0369a1; }}
  .alert {{ background:#fffbeb; border:1px solid #fcd34d; color:#92400e; padding:12px 16px; border-radius:8px; margin-bottom:16px; font-size:13px; }}
  .toolbar {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:12px; }}
  button {{ border:1px solid #cbd5e1; background:#fff; color:#0f172a; padding:7px 13px; border-radius:6px; cursor:pointer; font-size:13px; }}
  button:hover {{ background:#f1f5f9; }}
  button.primary {{ background:#0369a1; color:#fff; border-color:#0369a1; font-weight:600; }}
  button.primary:hover {{ background:#075985; }}
  .card {{ background:#fff; border:1px solid #e2e8f0; border-radius:10px; padding:18px; margin-bottom:20px; }}
  h2 {{ margin:0 0 8px 0; font-size:16px; }}
  .hint {{ color:#64748b; font-size:13px; margin:0 0 12px 0; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ border-bottom:1px solid #e2e8f0; padding:10px 8px; text-align:left; vertical-align:top; }}
  th {{ background:#f8fafc; color:#334155; font-weight:600; }}
  .path-cell {{ word-break:break-all; max-width:460px; }}
  .src-path {{ font-weight:600; color:#0f172a; }}
  .dst-path {{ color:#0369a1; }}
  .reason {{ color:#64748b; font-size:12px; margin-top:3px; }}
  .num-cell {{ text-align:right; white-space:nowrap; }}
  .badge {{ display:inline-block; padding:2px 7px; border-radius:4px; font-size:11px; font-weight:600; white-space:nowrap; }}
  .badge-ver {{ background:#e0f2fe; color:#0369a1; }}
  .badge-dedup {{ background:#fef3c7; color:#92400e; }}
  .badge-note {{ background:#fce7f3; color:#9d174d; }}
  ul {{ margin:0; padding-left:18px; }}
</style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>DocGuard 本地文档安全体检报告（只读预览）</h1>
      <div class="meta">生成时间：{plan['generated_at']} ｜ 全程 0 物理删除，确认后仅执行安全移动并附带一键还原脚本</div>
    </div>
    <div>
      <button class="primary" onclick="exportApproved()">导出勾选清单 (approved_plan.json)</button>
    </div>
  </header>

  {missing_html}

  <div class="kpi-grid">
    <div class="kpi"><div class="kpi-label">已扫描文档总数</div><div class="kpi-val">{plan['stats']['total_scanned']}</div></div>
    <div class="kpi"><div class="kpi-label">版本冷归档建议</div><div class="kpi-val accent">{len(ver_items)}</div></div>
    <div class="kpi"><div class="kpi-label">权重去重待隔离</div><div class="kpi-val accent">{len(dedup_items)}</div></div>
    <div class="kpi"><div class="kpi-label">当前勾选待移动</div><div class="kpi-val" id="checkedCount">{sum(1 for i in items if i['default_checked'])}</div></div>
    <div class="kpi"><div class="kpi-label">预计瘦身空间</div><div class="kpi-val">{format_size(total_move_bytes)}</div></div>
  </div>

  <section class="card">
    <h2>待移动操作清单（可逐条勾选/取消）</h2>
    <p class="hint">如果不做任何修改，直接双击 <code>2_双击执行（安全移动）.bat</code> 将按默认勾选执行；若你手动调整了勾选，请点击右上角“导出勾选清单”保存到 DocGuard 文件夹后再双击执行。</p>
    <div class="toolbar">
      <button onclick="selectMode('all')">全选</button>
      <button onclick="selectMode('none')">全不选</button>
      <button onclick="selectMode('version_archive')">仅选版本冷归档</button>
      <button onclick="selectMode('authority_dedup')">仅选权重去重</button>
      <button onclick="selectMode('default')">恢复默认勾选</button>
    </div>
    <table>
      <thead>
        <tr>
          <th style="width:48px;text-align:center;">执行</th>
          <th style="width:110px;">引擎类型</th>
          <th>原文件路径与判定依据</th>
          <th>目标归档 / 隔离路径</th>
          <th style="width:90px;text-align:right;">大小</th>
        </tr>
      </thead>
      <tbody>{rows_html}</tbody>
    </table>
  </section>

  {t1_warn_html}
  {orphan_html}
</div>

<script>
const PLAN = {plan_json_str};

function updateStats() {{
  const cbs = document.querySelectorAll('.item-cb');
  let count = 0;
  cbs.forEach(cb => {{ if (cb.checked) count++; }});
  document.getElementById('checkedCount').textContent = count;
}}

function selectMode(mode) {{
  const defaultMap = new Map(PLAN.items.map(i => [String(i.id), !!i.default_checked]));
  document.querySelectorAll('.item-cb').forEach(cb => {{
    if (mode === 'all') cb.checked = true;
    else if (mode === 'none') cb.checked = false;
    else if (mode === 'default') cb.checked = defaultMap.get(cb.dataset.id);
    else cb.checked = (cb.dataset.engine === mode);
  }});
  updateStats();
}}

function exportApproved() {{
  const checkedIds = new Set();
  document.querySelectorAll('.item-cb').forEach(cb => {{
    if (cb.checked) checkedIds.add(Number(cb.dataset.id));
  }});
  const approved = {{
    generated_at: PLAN.generated_at,
    exported_at: new Date().toISOString(),
    items: PLAN.items.filter(i => checkedIds.has(i.id))
  }};
  const blob = new Blob([JSON.stringify(approved, null, 2)], {{type: 'application/json;charset=utf-8'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'approved_plan.json';
  a.click();
  alert('已导出 approved_plan.json（共 ' + approved.items.length + ' 项）。请将该文件放到 DocGuard 同级目录，再双击「2_双击执行（安全移动）.bat」。');
}}
</script>
</body>
</html>
"""
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(doc)


def unique_target_path(target: Path) -> Path:
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    idx = 1
    while True:
        cand = target.parent / f"{stem}_dup{idx}{suffix}"
        if not cand.exists():
            return cand
        idx += 1


def cmd_scan(
    config_path: Path = DEFAULT_CONFIG_PATH,
    open_browser: bool = True,
    generate_html: bool = True,
) -> dict:
    cfg = load_config(config_path)
    allowed_exts = {e.lower() for e in cfg.get("allowed_extensions", [])}
    excluded_names = {d.lower() for d in cfg.get("excluded_dir_names", [])}
    excluded_paths = cfg.get("excluded_paths", [])
    tiers = cfg.get("tiers", {})

    print("=" * 60)
    print("DocGuard v1.0 - 正在执行只读体检（绝不修改任何文件）...")
    print("=" * 60)

    t1_files, miss1 = iter_tier_files(tiers.get("T1_core", []), allowed_exts, excluded_names, excluded_paths)
    t2_files, miss2 = iter_tier_files(tiers.get("T2_sync", []), allowed_exts, excluded_names, excluded_paths)
    t3_files, miss3 = iter_tier_files(tiers.get("T3_cache", []), allowed_exts, excluded_names, excluded_paths)
    missing_roots = miss1 + miss2 + miss3

    print(f"[扫描完成] T1核心区: {len(t1_files)} 份 | T2同步区: {len(t2_files)} 份 | T3缓存区: {len(t3_files)} 份")
    if missing_roots:
        print(f"[提示] 以下目录未找到，已自动跳过: {', '.join(missing_roots)}")

    now = datetime.datetime.now()
    date_tag = now.strftime("%Y%m%d")
    ts_tag = now.strftime("%Y%m%d_%H%M%S")

    items = []
    if cfg.get("enable_version_archive", True):
        ver_items = scan_version_chains(t1_files, cfg)
        items.extend(ver_items)
        print(f"[引擎1 · 版本冷归档] 发现可归档旧版本: {len(ver_items)} 份")

    t1_warnings, t3_orphans, t1_folder_pairs = [], [], []
    if cfg.get("enable_authority_dedup", True):
        dedup_items, raw_t1_warnings, t3_orphans = scan_authority_dedup(
            t1_files, t2_files, t3_files, cfg, date_tag
        )
        items.extend(dedup_items)
        t1_dir_counts = defaultdict(int)
        for fp in t1_files:
            t1_dir_counts[str(fp.parent)] += 1
        t1_warnings, t1_folder_pairs = enrich_t1_duplicates(
            raw_t1_warnings, cfg, t1_dir_counts=t1_dir_counts
        )
        print(
            f"[引擎2 · 权重去重] 发现可隔离重复副本: {len(dedup_items)} 份 | "
            f"T1内部重复: {len(t1_warnings)} 组（聚合目录对 {len(t1_folder_pairs)} 组） | "
            f"T3孤本保护: {len(t3_orphans)} 份"
        )

    for idx, it in enumerate(items, start=1):
        it["id"] = idx
        src_p = Path(it["source"])
        it["ext"] = normalize_ext(src_p)
        it["filename"] = src_p.name

    plan = {
        "version": "1.0",
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date_tag": date_tag,
        "missing_roots": missing_roots,
        "stats": {
            "total_scanned": len(t1_files) + len(t2_files) + len(t3_files),
            "t1_count": len(t1_files),
            "t2_count": len(t2_files),
            "t3_count": len(t3_files),
        },
        "items": items,
        "t1_internal_warnings": t1_warnings,
        "t1_folder_pairs": t1_folder_pairs,
        "t3_orphans": t3_orphans,
    }

    with open(PLAN_PATH, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)

    if generate_html:
        report_path = SCRIPT_DIR / f"体检报告_{ts_tag}.html"
        generate_html_report(plan, report_path)
        plan["report_path"] = str(report_path)
        print(f"\n[完成] 体检报告已生成: {report_path}")
        if open_browser:
            try:
                webbrowser.open(report_path.as_uri())
            except Exception:
                pass
    return plan


def execute_move_items(to_move: list) -> dict:
    """Execute safe moves for the selected items and generate CSV + undo manifest/script."""
    if not to_move:
        return {
            "moved_count": 0,
            "skipped_count": 0,
            "failed": [],
            "csv_path": None,
            "manifest_name": None,
            "undo_bat_path": None,
            "moved_ids": [],
        }

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = LOGS_DIR / f"操作台账_{ts_tag}.csv"
    manifest_path = LOGS_DIR / f"undo_manifest_{ts_tag}.json"
    undo_bat_path = LOGS_DIR / f"一键还原_{ts_tag}.bat"

    moved_records = []
    moved_ids = []
    skipped = 0
    failed = []

    for it in to_move:
        src = Path(it["source"])
        src_lp = win_long_path(src)
        if not os.path.exists(src_lp):
            skipped += 1
            continue
        dst = unique_target_path(Path(it["target"]))
        dst_lp = win_long_path(dst)
        try:
            os.makedirs(win_long_path(dst.parent), exist_ok=True)
            try:
                shutil.move(src_lp, dst_lp)
            except PermissionError:
                # Retry once after clearing read-only attribute (common on cross-drive move)
                try:
                    os.chmod(src_lp, stat.S_IWRITE)
                except OSError:
                    pass
                shutil.move(src_lp, dst_lp)
            moved_records.append(
                {
                    "engine": it.get("engine", "unknown"),
                    "source": str(src),
                    "target": str(dst),
                    "reason": it.get("reason", ""),
                    "size": it.get("size", 0),
                    "moved_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
            )
            if "id" in it:
                moved_ids.append(it["id"])
        except OSError as e:
            print(f"[移动失败] {src} -> {e}")
            failed.append({"source": str(src), "target": str(dst), "error": str(e)})

    if moved_records:
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=["moved_at", "engine", "source", "target", "size", "reason"]
            )
            writer.writeheader()
            writer.writerows(moved_records)

        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(
                {"created_at": ts_tag, "records": moved_records},
                f,
                ensure_ascii=False,
                indent=2,
            )

        undo_bat_content = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            f'python "%~dp0..\\docguard.py" undo "%~dp0{manifest_path.name}"\r\n'
            "pause\r\n"
        )
        with open(undo_bat_path, "w", encoding="utf-8") as f:
            f.write(undo_bat_content)

    return {
        "moved_count": len(moved_records),
        "skipped_count": skipped,
        "failed": failed,
        "csv_path": str(csv_path) if moved_records else None,
        "manifest_name": manifest_path.name if moved_records else None,
        "undo_bat_path": str(undo_bat_path) if moved_records else None,
        "moved_ids": moved_ids,
    }


def cmd_apply(auto_yes: bool = False):
    plan_file = None
    using_approved = False
    if APPROVED_PLAN_PATH.exists():
        if not PLAN_PATH.exists() or APPROVED_PLAN_PATH.stat().st_mtime >= PLAN_PATH.stat().st_mtime:
            plan_file = APPROVED_PLAN_PATH
            using_approved = True
    if plan_file is None:
        if not PLAN_PATH.exists():
            print("[错误] 未找到体检清单 plan_latest.json，请先双击运行「1_双击体检（只读）.bat」。")
            return 1
        plan_file = PLAN_PATH

    with open(plan_file, "r", encoding="utf-8") as f:
        plan = json.load(f)

    if using_approved:
        to_move = plan.get("items", [])
        source_desc = "人工勾选导出清单 (approved_plan.json)"
    else:
        to_move = [i for i in plan.get("items", []) if i.get("default_checked", False)]
        source_desc = "默认体检清单 (plan_latest.json)"

    if not to_move:
        print("[提示] 当前清单中没有待移动的文件，无需执行。")
        return 0

    ver_cnt = sum(1 for i in to_move if i["engine"] == "version_archive")
    dedup_cnt = sum(1 for i in to_move if i["engine"] == "authority_dedup")

    print("=" * 60)
    print(f"即将执行安全移动（来源：{source_desc}）")
    print(f"  - 项目内版本冷归档: {ver_cnt} 份 -> 移入各目录 _历史版本归档\\")
    print(f"  - 跨目录权重去重:   {dedup_cnt} 份 -> 移入安全隔离待删区")
    print("  - 物理删除数量:     0 份（全程可一键还原）")
    print("=" * 60)

    if not auto_yes:
        ans = input("请输入 YES 确认开始移动（输入其他任意内容取消）: ").strip()
        if ans.upper() != "YES":
            print("已取消，未移动任何文件。")
            return 0

    res = execute_move_items(to_move)
    print(f"\n[执行完成] 成功移动: {res['moved_count']} 份 | 跳过(已不存在): {res['skipped_count']} 份 | 失败(可能被占用): {len(res['failed'])} 份")
    if res["csv_path"]:
        print(f"  - 操作台账: {res['csv_path']}")
        print(f"  - 一键还原: {res['undo_bat_path']}")
    for fail in res["failed"]:
        print(f"  [失败] {fail['source']} -> {fail['error']}")
    return 0


T3_ADOPT_STOPWORDS = {
    "关于", "通知", "方案", "报告", "工作", "材料", "附件", "文件", "汇总",
    "定稿", "修改", "草稿", "初稿", "文档", "资料", "清单", "明细", "情况",
    "说明", "总结", "计划", "会议", "纪要", "表格", "模板", "副本", "备份",
    "新建", "测试", "相关", "内容", "项目", "部门", "公司", "集团", "管理",
    "pdf", "docx", "doc", "xlsx", "xls", "pptx", "ppt", "txt", "copy", "final",
}


def _extract_adopt_tokens(text: str) -> set:
    """Extract informative keywords for T3 -> T1 directory matching."""
    raw = _extract_semantic_tokens(text)
    return {t for t in raw if t.lower() not in T3_ADOPT_STOPWORDS}


def recommend_t3_adoption(t3_orphans: list, cfg: dict, top_k: int = 3) -> list:
    """
    Index T1 directory structure & existing filenames, then score and recommend
    top-K T1 destination folders for each T3 orphan document.
    """
    allowed_exts = {e.lower() for e in cfg.get("allowed_extensions", [])}
    excluded_names = {d.lower() for d in cfg.get("excluded_dir_names", [])}
    excluded_paths = cfg.get("excluded_paths", [])
    excluded_path_norms = {
        normalize_dir_path(Path(p.strip()))
        for p in excluded_paths
        if p and str(p).strip()
    }
    t1_roots = cfg.get("tiers", {}).get("T1_core", [])

    # Build directory feature index across T1
    dir_entries = []
    token_to_dirs = defaultdict(list)  # token -> list of (dir_idx, weight)

    for raw_root in t1_roots:
        if not raw_root or not raw_root.strip():
            continue
        root_p = Path(raw_root)
        if not root_p.exists() or is_excluded_path(root_p, excluded_path_norms):
            continue
        for dirpath, dirnames, filenames in os.walk(root_p):
            dirnames[:] = [
                d
                for d in dirnames
                if not is_excluded_dir(d, excluded_names)
                and not is_excluded_path(Path(dirpath) / d, excluded_path_norms)
            ]
            dp = Path(dirpath)
            rel_parts = dp.parts[len(root_p.parts) :] if len(dp.parts) >= len(root_p.parts) else dp.parts
            dir_text = " ".join(rel_parts[-3:]) if rel_parts else dp.name
            dir_tokens = _extract_adopt_tokens(dir_text)

            file_tokens = set()
            doc_count = 0
            for fn in filenames:
                fp = dp / fn
                if is_valid_doc_file(fp, allowed_exts):
                    doc_count += 1
                    if doc_count <= 40:
                        file_tokens.update(_extract_adopt_tokens(fp.stem))

            if not dir_tokens and not file_tokens:
                continue

            years = set(re.findall(r"20\d{2}", dirpath))
            idx = len(dir_entries)
            dir_entries.append(
                {
                    "dir": dirpath,
                    "doc_count": doc_count,
                    "years": years,
                    "depth": len(dp.parts),
                }
            )
            for tk in dir_tokens:
                token_to_dirs[tk].append((idx, 4.0))
            for tk in file_tokens - dir_tokens:
                token_to_dirs[tk].append((idx, 1.5))

    results = []
    for o in t3_orphans:
        raw_path = o.get("path", "")
        fp = Path(raw_path)
        name_tokens = _extract_adopt_tokens(fp.stem)
        parent_tokens = _extract_adopt_tokens(fp.parent.name) - name_tokens
        file_years = set(re.findall(r"20\d{2}", fp.stem))

        scores = defaultdict(float)
        matched_map = defaultdict(set)

        for tk in name_tokens:
            for d_idx, w in token_to_dirs.get(tk, ()):
                scores[d_idx] += w
                matched_map[d_idx].add(tk)
        for tk in parent_tokens:
            for d_idx, w in token_to_dirs.get(tk, ()):
                scores[d_idx] += w * 0.4
                matched_map[d_idx].add(tk)

        ranked = []
        for d_idx, sc in scores.items():
            ent = dir_entries[d_idx]
            if file_years and (file_years & ent["years"]):
                sc += 5.0
            # Slight preference for directories that already hold documents
            if ent["doc_count"] > 0:
                sc += 0.5
            if sc >= 3.5:
                ranked.append((sc, -ent["depth"], d_idx))

        ranked.sort(reverse=True)
        suggestions = []
        for sc, _, d_idx in ranked[:top_k]:
            ent = dir_entries[d_idx]
            kws = sorted(matched_map[d_idx], key=len, reverse=True)[:4]
            suggestions.append(
                {
                    "dir": ent["dir"],
                    "score": round(sc, 1),
                    "matched": kws,
                }
            )

        results.append(
            {
                "path": raw_path,
                "filename": fp.name,
                "size": o.get("size", 0),
                "mtime": o.get("mtime", "-"),
                "suggestions": suggestions,
                "recommended_dir": suggestions[0]["dir"] if suggestions else "",
            }
        )
    return results


def scan_empty_dirs(cfg: dict) -> list:
    """
    Strictly read-only scan for pure empty directories (containing ZERO files of any kind,
    including hidden or non-document files, recursively). Never includes configured root dirs.
    """
    excluded_names = {d.lower() for d in cfg.get("excluded_dir_names", [])}
    excluded_path_norms = {
        normalize_dir_path(Path(p.strip()))
        for p in cfg.get("excluded_paths", [])
        if p and str(p).strip()
    }
    tiers = cfg.get("tiers", {})

    empty_list = []
    seen = set()

    for tier_name in ("T1_core", "T2_sync", "T3_cache"):
        for raw_root in tiers.get(tier_name, []):
            if not raw_root or not str(raw_root).strip():
                continue
            root_p = Path(raw_root)
            if not root_p.exists() or is_excluded_path(root_p, excluded_path_norms):
                continue
            root_norm = normalize_dir_path(root_p)

            # Track which directories are confirmed pure-empty (bottom-up)
            pure_empty_norms = set()

            for dirpath, dirnames, filenames in os.walk(root_p, topdown=False):
                dp = Path(dirpath)
                dp_norm = normalize_dir_path(dp)
                if dp_norm == root_norm:
                    continue
                if is_excluded_path(dp, excluded_path_norms):
                    continue
                # Skip if any relative path component is an excluded directory name
                try:
                    rel_parts = dp.relative_to(root_p).parts
                except ValueError:
                    rel_parts = dp.parts
                if any(is_excluded_dir(part, excluded_names) for part in rel_parts):
                    continue

                # Double-check actual directory entries via scandir (catches hidden/system files)
                has_any_file = False
                has_non_empty_child = False
                child_empty_cnt = 0
                try:
                    with os.scandir(win_long_path(dp)) as it:
                        for entry in it:
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    child_norm = normalize_dir_path(dp / entry.name)
                                    if child_norm in pure_empty_norms:
                                        child_empty_cnt += 1
                                    else:
                                        has_non_empty_child = True
                                        break
                                else:
                                    has_any_file = True
                                    break
                            except OSError:
                                has_any_file = True
                                break
                except OSError:
                    continue

                if not has_any_file and not has_non_empty_child:
                    pure_empty_norms.add(dp_norm)
                    if dp_norm not in seen:
                        seen.add(dp_norm)
                        empty_list.append(
                            {
                                "path": str(dp),
                                "tier": tier_name,
                                "depth": len(dp.parts),
                                "child_empty_count": child_empty_cnt,
                            }
                        )

    # Sort deepest first so cleanup naturally removes leaf folders before parents
    empty_list.sort(key=lambda x: (-x["depth"], x["path"]))
    return empty_list


def clean_empty_dirs(dir_paths: list) -> dict:
    """
    Safely remove ONLY genuinely empty directories using os.rmdir (OS-level guarantee
    that non-empty directories can NEVER be removed).
    """
    unique_paths = list({str(p).strip() for p in dir_paths if p and str(p).strip()})
    # Remove deepest directories first
    unique_paths.sort(key=lambda s: (-len(Path(s).parts), s))

    removed = []
    skipped = []
    failed = []

    for raw in unique_paths:
        p = Path(raw)
        lp = win_long_path(p)
        if not os.path.exists(lp):
            skipped.append({"path": raw, "reason": "目录已不存在"})
            continue
        if not os.path.isdir(lp):
            skipped.append({"path": raw, "reason": "不是目录"})
            continue
        try:
            os.rmdir(lp)
            removed.append(raw)
        except OSError as e:
            failed.append({"path": raw, "error": str(e)})

    log_path = None
    if removed:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        ts_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        log_file = LOGS_DIR / f"empty_dirs_cleaned_{ts_tag}.json"
        with open(log_file, "w", encoding="utf-8") as f:
            json.dump(
                {"cleaned_at": ts_tag, "count": len(removed), "dirs": removed},
                f,
                ensure_ascii=False,
                indent=2,
            )
        log_path = str(log_file)

    return {
        "removed_count": len(removed),
        "skipped_count": len(skipped),
        "failed": failed,
        "log_path": log_path,
    }


def execute_undo(manifest_path: Path) -> dict:
    if not manifest_path.exists():
        raise FileNotFoundError(f"未找到还原清单: {manifest_path}")
    with open(manifest_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    records = data.get("records", [])
    restored = 0
    skipped = 0
    failed = []
    for rec in reversed(records):
        src = Path(rec["source"])
        dst = Path(rec["target"])
        src_lp = win_long_path(src)
        dst_lp = win_long_path(dst)
        if not os.path.exists(dst_lp):
            skipped += 1
            continue
        if os.path.exists(src_lp):
            skipped += 1
            continue
        try:
            os.makedirs(win_long_path(src.parent), exist_ok=True)
            shutil.move(dst_lp, src_lp)
            restored += 1
        except OSError as e:
            failed.append({"source": str(src), "target": str(dst), "error": str(e)})
    return {"restored": restored, "skipped": skipped, "failed": failed}


def cmd_undo(manifest_path: Path):
    try:
        res = execute_undo(manifest_path)
    except FileNotFoundError as e:
        print(f"[错误] {e}")
        return 1
    print(f"[还原完成] 成功恢复原位: {res['restored']} 份 | 跳过: {res['skipped']} 份 | 失败: {len(res['failed'])} 份")
    for fail in res["failed"]:
        print(f"  [失败] {fail['target']} -> {fail['error']}")
    return 0


def main():
    if len(sys.argv) < 2:
        print("用法: python docguard.py [scan|apply|undo <manifest.json>]")
        sys.exit(1)

    cmd = sys.argv[1].lower()
    if cmd == "scan":
        no_browser = "--no-browser" in sys.argv
        cfg_path = DEFAULT_CONFIG_PATH
        for i, arg in enumerate(sys.argv):
            if arg == "--config" and i + 1 < len(sys.argv):
                cfg_path = Path(sys.argv[i + 1])
        cmd_scan(cfg_path, open_browser=not no_browser)
    elif cmd == "apply":
        auto_yes = "--yes" in sys.argv
        sys.exit(cmd_apply(auto_yes=auto_yes))
    elif cmd == "undo":
        if len(sys.argv) < 3:
            print("请指定 undo_manifest_*.json 路径")
            sys.exit(1)
        sys.exit(cmd_undo(Path(sys.argv[2])))
    else:
        print(f"未知命令: {cmd}")
        sys.exit(1)


if __name__ == "__main__":
    main()
