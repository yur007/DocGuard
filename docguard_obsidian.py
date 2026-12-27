#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
DocGuard <-> Obsidian 一体化本地数据资产与 AI 过程记忆同步引擎
特点:
  1. 单一数据源协同：优先从 DocSearch 的 docsearch.db 批量毫秒级读取正文摘要，零重复解析硬盘文档。
  2. 目录指纹增量更新：记录目录签名于 logs/.obsidian_sync_state.json，未变化项目秒级跳过。
  3. 双区账实分离：
     - 03_Assets_Index\    : T1 正式工作区「项目主控卡」+ 00_全局数据资产总览.md
     - 04_AI_Agent_Memory\ : 各 AI 助手（Kimi/GPT/Gemini/豆包等）过程记忆卡 + 00_AI协作记忆总览.md
  4. 自动语义双链：利用 docsearch.db 为 AI 过程卡自动挂载 [[关联的正式项目主控卡]] 双链，让 Obsidian 关系图谱活起来。
  5. 无损手工笔记保护：仅刷新 <!-- DOCGUARD:START --> ... <!-- DOCGUARD:END --> 区块，100% 保留用户手工备注与待办。
"""

import datetime
import hashlib
import json
import os
import re
import urllib.parse
from collections import defaultdict
from pathlib import Path

import docguard
import docsearch_engine

MARKER_START = "<!-- DOCGUARD:START -->"
MARKER_END = "<!-- DOCGUARD:END -->"
STATE_PATH = docguard.LOGS_DIR / ".obsidian_sync_state.json"

DEFAULT_OBSIDIAN_CFG = {
    "enabled": True,
    "vault_path": "",
    "assets_subfolder": "03_Assets_Index",
    "agent_subfolder": "04_AI_Agent_Memory",
    "auto_sync_after_apply": False,
    "include_excerpts": True,
    "excerpt_max_chars": 220,
    "auto_link_agents": True,
    "schedule_interval_min": 0,
    "max_files_per_card": 80,
}


def get_obsidian_config(cfg: dict) -> dict:
    merged = dict(DEFAULT_OBSIDIAN_CFG)
    raw = cfg.get("obsidian")
    if isinstance(raw, dict):
        merged.update(raw)
    return merged


def path_to_obsidian_uri(p: Path) -> str:
    posix = str(p.resolve() if p.exists() else p).replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", posix):
        drive = posix[:2]
        rest = posix[2:]
        encoded = urllib.parse.quote(rest, safe="/:@!$&'()*+,;=-._~")
        return f"file:///{drive}{encoded}"
    encoded = urllib.parse.quote(posix, safe="/:@!$&'()*+,;=-._~")
    return f"file:///{encoded.lstrip('/')}"


def safe_md_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", name).strip(" .")
    if len(cleaned) > 88:
        h = hashlib.md5(name.encode("utf-8", errors="replace")).hexdigest()[:6]
        cleaned = f"{cleaned[:80]}_{h}"
    return cleaned or "未命名项目"


def _escape_md_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def _group_signature(files: list, extra_salt: str = "") -> str:
    parts = [f"{f['path'].name}|{f['size']}|{int(f['mtime'])}" for f in sorted(files, key=lambda x: str(x["path"]))]
    parts.append(extra_salt)
    return hashlib.sha256("\n".join(parts).encode("utf-8", errors="replace")).hexdigest()


def _pick_latest_final(files: list, cfg: dict) -> dict:
    final_kws = [k.lower() for k in cfg.get("final_keywords", [])]
    noise_kws = [k.lower() for k in cfg.get("draft_noise_tokens", [])]

    def rank(item):
        stem_l = item["path"].stem.lower()
        is_final = 1 if any(k in stem_l for k in final_kws) else 0
        is_noise = 1 if any(k in stem_l for k in noise_kws) else 0
        return (is_final, -is_noise, item["mtime"])

    return max(files, key=rank)


def _get_doc_excerpt(fp: Path, excerpts_map: dict, max_chars: int, fallback_extract: bool = True) -> str:
    norm = docguard.normalize_dir_path(fp)
    if norm in excerpts_map:
        return excerpts_map[norm]
    if not fallback_extract:
        return ""
    raw, _ = docsearch_engine.extract_document_text(fp, max_pdf_pages=2)
    clean = re.sub(r"\s+", " ", raw or "").strip()
    if not clean:
        return ""
    if len(clean) > max_chars:
        clean = clean[:max_chars].rstrip() + "..."
    excerpts_map[norm] = clean
    return clean


def _build_t1_auto_block(
    project_dir: Path,
    files: list,
    latest: dict,
    max_files: int,
    include_excerpts: bool,
    excerpts_map: dict,
    excerpt_max_chars: int,
) -> str:
    dir_uri = path_to_obsidian_uri(project_dir)
    latest_uri = path_to_obsidian_uri(latest["path"])
    latest_name = latest["path"].name

    sorted_files = sorted(files, key=lambda x: x["mtime"], reverse=True)
    shown = sorted_files[:max_files]

    lines = [
        MARKER_START,
        f"- **项目主目录**：[打开本地文件夹]({dir_uri})",
        f"- **最新定稿原件**：[{latest_name}]({latest_uri})",
        f"- **收录定稿文档**：共 **{len(files)}** 份（总计 {docguard.format_size(sum(f['size'] for f in files))}）",
        "",
    ]

    if include_excerpts:
        for f in shown:
            fn = f["path"].name
            dt = datetime.datetime.fromtimestamp(f["mtime"]).strftime("%Y-%m-%d")
            sz = docguard.format_size(f["size"])
            uri = path_to_obsidian_uri(f["path"])
            lines.append(f"- **[{fn}]({uri})**（{dt} · {sz}）")
            ex = _get_doc_excerpt(f["path"], excerpts_map, excerpt_max_chars)
            if ex:
                lines.append(f"  > {ex}")
    else:
        lines.append("| 文档名称 | 格式 | 更新日期 | 大小 | 直达原件 |")
        lines.append("| :--- | :---: | :---: | ---: | :---: |")
        for f in shown:
            fn = _escape_md_cell(f["path"].name)
            ext = f["ext"].lstrip(".").upper() or "DOC"
            dt = datetime.datetime.fromtimestamp(f["mtime"]).strftime("%Y-%m-%d")
            sz = docguard.format_size(f["size"])
            uri = path_to_obsidian_uri(f["path"])
            lines.append(f"| {fn} | {ext} | {dt} | {sz} | [打开]({uri}) |")

    if len(sorted_files) > max_files:
        lines.append("")
        lines.append(f"> 注：该项目共 {len(sorted_files)} 份文档，此处展示最近更新的前 {max_files} 份，完整清单请点击上方「打开本地文件夹」。")

    lines.append(MARKER_END)
    return "\n".join(lines)


def _create_new_t1_card(
    title: str,
    biz_line: str,
    latest_name: str,
    today: str,
    auto_block: str,
    workspace_name: str,
) -> str:
    safe_latest = latest_name.replace('"', '\\"')
    safe_biz = biz_line.replace('"', '\\"')
    safe_ws = workspace_name.replace('"', '\\"')
    return (
        "---\n"
        '类型: "项目主控卡"\n'
        f'业务条线: "{safe_biz}"\n'
        f'所属工作区: "{safe_ws}"\n'
        '状态: "进行中"\n'
        '优先级: "中"\n'
        '牵头人: ""\n'
        f'最新定稿: "{safe_latest}"\n'
        f"创建日期: {today}\n"
        f"更新日期: {today}\n"
        "tags:\n"
        "  - 项目\n"
        "  - 资产索引\n"
        "---\n\n"
        f"# {title}\n\n"
        "## 一、核心目标与最新口径\n"
        "- 当前阶段：\n"
        "- 核心口径/关键数据：\n\n"
        "## 二、实体文件直达（挂接本地原件）\n"
        f"{auto_block}\n\n"
        "## 三、关键节点与待办\n"
        "- [ ] 待办事项 1（截止：YYYY-MM-DD）\n\n"
        "## 四、关联纪要与复盘\n"
        "- \n"
    )


def _build_agent_auto_block(
    group_dir: Path,
    files: list,
    related_cards: list,
    max_files: int,
    include_excerpts: bool,
    excerpts_map: dict,
    excerpt_max_chars: int,
) -> str:
    dir_uri = path_to_obsidian_uri(group_dir)
    sorted_files = sorted(files, key=lambda x: x["mtime"], reverse=True)
    shown = sorted_files[:max_files]

    lines = [
        MARKER_START,
        f"- **过程文档目录**：[打开本地文件夹]({dir_uri})",
        f"- **收录过程文件**：共 **{len(files)}** 份（总计 {docguard.format_size(sum(f['size'] for f in files))}）",
    ]
    if related_cards:
        links_str = "、".join(c["wiki_link"] for c in related_cards)
        lines.append(f"- **语义关联正式项目**：{links_str}")
    lines.append("")

    for f in shown:
        fn = f["path"].name
        dt = datetime.datetime.fromtimestamp(f["mtime"]).strftime("%Y-%m-%d")
        sz = docguard.format_size(f["size"])
        uri = path_to_obsidian_uri(f["path"])
        lines.append(f"- **[{fn}]({uri})**（{dt} · {sz}）")
        if include_excerpts:
            ex = _get_doc_excerpt(f["path"], excerpts_map, excerpt_max_chars)
            if ex:
                lines.append(f"  > {ex}")

    if len(sorted_files) > max_files:
        lines.append("")
        lines.append(f"> 注：共 {len(sorted_files)} 份过程文件，此处展示最近更新的前 {max_files} 份。")

    lines.append(MARKER_END)
    return "\n".join(lines)


def _create_new_agent_card(
    title: str,
    agent_name: str,
    latest_name: str,
    today: str,
    related_cards: list,
    auto_block: str,
) -> str:
    safe_agent = agent_name.replace('"', '\\"')
    safe_latest = latest_name.replace('"', '\\"')
    rel_yaml = ""
    if related_cards:
        rel_items = "\n".join(f'  - "{c["wiki_link"]}"' for c in related_cards)
        rel_yaml = f"关联项目:\n{rel_items}\n"
    else:
        rel_yaml = "关联项目: []\n"

    return (
        "---\n"
        '类型: "AI过程记忆"\n'
        f'AI助手: "{safe_agent}"\n'
        f"{rel_yaml}"
        f'最新文件: "{safe_latest}"\n'
        f"创建日期: {today}\n"
        f"更新日期: {today}\n"
        "tags:\n"
        "  - AI记忆\n"
        f"  - {safe_md_filename(agent_name)}\n"
        "---\n\n"
        f"# [{agent_name}] {title}\n\n"
        "## 一、过程文档与核心摘要\n"
        f"{auto_block}\n\n"
        "## 二、人工沉淀与复盘（同步时永久保留）\n"
        "- 核心启发：\n"
        "- 待转正进入 T1 资产的内容：\n"
    )


def _update_existing_card(
    content: str,
    latest_field: str,
    latest_name: str,
    today: str,
    auto_block: str,
) -> str:
    updated = content
    safe_latest = latest_name.replace('"', '\\"')

    fm_match = re.match(r"^---\r?\n(.*?)\r?\n---(\r?\n)", updated, flags=re.S)
    if fm_match:
        fm_body = fm_match.group(1)
        if re.search(rf"^{re.escape(latest_field)}\s*:", fm_body, flags=re.M):
            fm_body = re.sub(
                rf"^{re.escape(latest_field)}\s*:.*$",
                f'{latest_field}: "{safe_latest}"',
                fm_body,
                count=1,
                flags=re.M,
            )
        else:
            fm_body += f'\n{latest_field}: "{safe_latest}"'

        if re.search(r"^更新日期\s*:", fm_body, flags=re.M):
            fm_body = re.sub(
                r"^更新日期\s*:.*$",
                f"更新日期: {today}",
                fm_body,
                count=1,
                flags=re.M,
            )
        else:
            fm_body += f"\n更新日期: {today}"

        updated = f"---\n{fm_body}\n---{fm_match.group(2)}{updated[fm_match.end():]}"

    pattern = re.compile(re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END), flags=re.S)
    if pattern.search(updated):
        updated = pattern.sub(lambda _: auto_block, updated, count=1)
    else:
        updated = updated.rstrip() + "\n\n" + auto_block + "\n"
    return updated


def _load_sync_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_sync_state(state: dict) -> None:
    docguard.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def sync_obsidian_assets(cfg: dict, force: bool = False, search_mgr=None) -> dict:
    """
    Unified sync for both:
      1) 03_Assets_Index/    (T1 formal project asset cards)
      2) 04_AI_Agent_Memory/ (AI Agent process & memory cards with automatic semantic wiki-links)
    Reuses docsearch.db for instant text excerpts & semantic cross-linking, with directory-fingerprint incremental skipping.
    """
    obs_cfg = get_obsidian_config(cfg)
    vault_raw = str(obs_cfg.get("vault_path", "")).strip()
    if not vault_raw:
        raise ValueError("未配置 Obsidian Vault 路径，请先在「目录与规则配置」中设置。")

    vault_path = Path(vault_raw)
    if not vault_path.exists():
        raise FileNotFoundError(f"未找到 Obsidian Vault 目录: {vault_path}")

    assets_sub = str(obs_cfg.get("assets_subfolder", "03_Assets_Index")).strip() or "03_Assets_Index"
    agent_sub = str(obs_cfg.get("agent_subfolder", "04_AI_Agent_Memory")).strip() or "04_AI_Agent_Memory"
    assets_root = vault_path / assets_sub
    agent_root = vault_path / agent_sub
    assets_root.mkdir(parents=True, exist_ok=True)

    max_files = max(10, int(obs_cfg.get("max_files_per_card", 80)))
    include_excerpts = bool(obs_cfg.get("include_excerpts", True))
    excerpt_max_chars = max(80, int(obs_cfg.get("excerpt_max_chars", 220)))
    auto_link_agents = bool(obs_cfg.get("auto_link_agents", True))

    allowed_exts = {e.lower() for e in cfg.get("allowed_extensions", [])} | {".md", ".txt"}
    excluded_names = {d.lower() for d in cfg.get("excluded_dir_names", [])}
    excluded_paths = cfg.get("excluded_paths", [])

    mgr = search_mgr if search_mgr is not None else docsearch_engine.get_search_manager()
    excerpts_map = {}
    if include_excerpts:
        try:
            excerpts_map = mgr.get_excerpts_map(max_chars=excerpt_max_chars)
        except Exception:
            excerpts_map = {}

    prev_state = {} if force else _load_sync_state()
    new_state = {}
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    salt = f"ex={int(include_excerpts)}|len={excerpt_max_chars}|max={max_files}|link={int(auto_link_agents)}"

    # ---------------- PART 1: T1 Formal Assets (03_Assets_Index) ----------------
    t1_roots = cfg.get("tiers", {}).get("T1_core", [])
    t1_files, missing_roots = docguard.iter_tier_files(
        t1_roots, allowed_exts, excluded_names, excluded_paths
    )
    resolved_roots = []
    for r in t1_roots:
        if r and str(r).strip() and Path(r).exists():
            rp = Path(r).resolve()
            resolved_roots.append((rp, rp.name or str(rp)))

    t1_groups = defaultdict(list)
    all_t1_entries = []
    for fp in t1_files:
        try:
            st = os.stat(docguard.win_long_path(fp))
            mtime, size = st.st_mtime, st.st_size
        except OSError:
            continue
        try:
            rfp = fp.resolve()
        except OSError:
            rfp = fp

        matched_root, ws_name = None, "核心工作区"
        for rp, rname in resolved_roots:
            try:
                rel = rfp.relative_to(rp)
                matched_root, ws_name = rp, rname
                break
            except ValueError:
                continue
        if matched_root is None:
            continue

        rel_dirs = rel.parts[:-1]
        if len(rel_dirs) == 0:
            biz_line, proj_name, proj_dir = "根目录综合", f"{ws_name}_根目录文档", matched_root
        elif len(rel_dirs) == 1:
            biz_line, proj_name, proj_dir = rel_dirs[0], f"{rel_dirs[0]}_综合文档", matched_root / rel_dirs[0]
        else:
            biz_line, proj_name, proj_dir = rel_dirs[0], rel_dirs[1], matched_root / rel_dirs[0] / rel_dirs[1]

        ent = {
            "path": rfp,
            "ext": docguard.normalize_ext(rfp),
            "mtime": mtime,
            "size": size,
            "ws_name": ws_name,
            "biz_line": biz_line,
            "proj_name": proj_name,
        }
        t1_groups[(ws_name, biz_line, proj_name, str(proj_dir))].append(ent)
        all_t1_entries.append(ent)

    t1_created = 0
    t1_updated = 0
    t1_skipped = 0
    card_summaries = []
    t1_root_to_cards = []  # (norm_proj_dir, wiki_link, proj_name)

    for (ws_name, biz_line, proj_name, proj_dir_str), flist in sorted(t1_groups.items()):
        proj_dir = Path(proj_dir_str)
        latest = _pick_latest_final(flist, cfg)
        card_dir = assets_root / safe_md_filename(ws_name) / safe_md_filename(biz_line)
        card_dir.mkdir(parents=True, exist_ok=True)
        card_file = card_dir / f"{safe_md_filename(proj_name)}.md"
        rel_card = card_file.relative_to(vault_path).with_suffix("").as_posix()
        wiki_link = f"[[{rel_card}|{proj_name}]]"

        t1_root_to_cards.append((docguard.normalize_dir_path(proj_dir), wiki_link, proj_name))

        state_key = f"t1::{proj_dir_str}::{proj_name}"
        sig = _group_signature(flist, extra_salt=salt)
        new_state[state_key] = sig

        if prev_state.get(state_key) == sig and card_file.exists():
            t1_skipped += 1
        else:
            auto_block = _build_t1_auto_block(
                proj_dir, flist, latest, max_files, include_excerpts, excerpts_map, excerpt_max_chars
            )
            if card_file.exists():
                old_text = card_file.read_text(encoding="utf-8", errors="replace")
                new_text = _update_existing_card(old_text, "最新定稿", latest["path"].name, today, auto_block)
                card_file.write_text(new_text, encoding="utf-8")
                t1_updated += 1
            else:
                new_text = _create_new_t1_card(
                    proj_name, biz_line, latest["path"].name, today, auto_block, ws_name
                )
                card_file.write_text(new_text, encoding="utf-8")
                t1_created += 1

        card_summaries.append(
            {
                "ws_name": ws_name,
                "biz_line": biz_line,
                "proj_name": proj_name,
                "wiki_link": wiki_link,
                "file_count": len(flist),
                "total_size": sum(f["size"] for f in flist),
                "latest_name": latest["path"].name,
                "latest_uri": path_to_obsidian_uri(latest["path"]),
                "latest_mtime": latest["mtime"],
            }
        )

    # Sort t1_root_to_cards deepest first so sub-projects match before root-level cards
    t1_root_to_cards.sort(key=lambda x: len(x[0]), reverse=True)

    # Write 03_Assets_Index/00_全局数据资产总览.md
    overview_path = assets_root / "00_全局数据资产总览.md"
    by_biz = defaultdict(list)
    for cs in card_summaries:
        by_biz[(cs["ws_name"], cs["biz_line"])].append(cs)

    ov_lines = [
        "---",
        '类型: "资产总览"',
        f"更新日期: {today}",
        f"总资产卡数: {len(card_summaries)}",
        f"总定稿文档数: {len(all_t1_entries)}",
        "tags:",
        "  - 资产总览",
        "  - DocGuard",
        "---",
        "",
        "# 全局数据资产总览（DocGuard 自动同步）",
        "",
        f"> 最近同步时间：{now_str} ｜ 覆盖工作区：{len(resolved_roots)} 个 ｜ 项目资产卡：**{len(card_summaries)}** 张 ｜ 最新定稿文档：**{len(all_t1_entries)}** 份",
        "",
        "## 一、按业务条线索引",
        "",
    ]
    for (ws_name, biz_line), cards in sorted(by_biz.items()):
        cards_sorted = sorted(cards, key=lambda x: x["latest_mtime"], reverse=True)
        biz_docs = sum(c["file_count"] for c in cards_sorted)
        ov_lines.append(f"### {ws_name} / {biz_line}（{len(cards_sorted)} 个项目 · {biz_docs} 份文档）")
        ov_lines.append("")
        ov_lines.append("| 项目资产卡 | 文档数 | 最新定稿（点击直达） | 最近更新 |")
        ov_lines.append("| :--- | :---: | :--- | :---: |")
        for c in cards_sorted:
            dt = datetime.datetime.fromtimestamp(c["latest_mtime"]).strftime("%Y-%m-%d")
            ov_lines.append(
                f"| {c['wiki_link']} | {c['file_count']} | [{_escape_md_cell(c['latest_name'])}]({c['latest_uri']}) | {dt} |"
            )
        ov_lines.append("")

    recent_docs = sorted(all_t1_entries, key=lambda x: x["mtime"], reverse=True)[:30]
    ov_lines.append("## 二、最近更新的 30 份定稿原件")
    ov_lines.append("")
    ov_lines.append("| 更新日期 | 业务条线 | 文档名称（点击直达） | 大小 |")
    ov_lines.append("| :---: | :--- | :--- | ---: |")
    for f in recent_docs:
        dt = datetime.datetime.fromtimestamp(f["mtime"]).strftime("%Y-%m-%d")
        uri = path_to_obsidian_uri(f["path"])
        ov_lines.append(
            f"| {dt} | {_escape_md_cell(f['biz_line'])} | [{_escape_md_cell(f['path'].name)}]({uri}) | {docguard.format_size(f['size'])} |"
        )
    ov_lines.append("")
    overview_path.write_text("\n".join(ov_lines), encoding="utf-8")

    # ---------------- PART 2: AI Agent Memory & Process Docs (04_AI_Agent_Memory) ----------------
    ai_agent_dirs = cfg.get("ai_agent_dirs", [])
    agent_created = 0
    agent_updated = 0
    agent_skipped = 0
    agent_total_docs = 0
    agent_links_created = 0
    agent_summaries = []

    if isinstance(ai_agent_dirs, list) and ai_agent_dirs:
        agent_root.mkdir(parents=True, exist_ok=True)
        for agent_ent in ai_agent_dirs:
            if not isinstance(agent_ent, dict):
                continue
            agent_name = str(agent_ent.get("name", "")).strip()
            raw_p = str(agent_ent.get("path", "")).strip()
            if not raw_p or not Path(raw_p).exists():
                continue
            ap = Path(raw_p).resolve()
            agent_name = agent_name or ap.name or "AI助手"

            a_files, _ = docguard.iter_tier_files([str(ap)], allowed_exts, excluded_names, excluded_paths)
            if not a_files:
                continue

            sub_groups = defaultdict(list)
            for fp in a_files:
                try:
                    st = os.stat(docguard.win_long_path(fp))
                    mtime, size = st.st_mtime, st.st_size
                except OSError:
                    continue
                try:
                    rfp = fp.resolve()
                    rel = rfp.relative_to(ap)
                except (OSError, ValueError):
                    rfp = fp
                    rel = Path(fp.name)
                rel_dirs = rel.parts[:-1]
                if len(rel_dirs) == 0:
                    topic_name, topic_dir = f"{agent_name}_根目录记忆", ap
                else:
                    topic_name, topic_dir = rel_dirs[0], ap / rel_dirs[0]
                sub_groups[(topic_name, str(topic_dir))].append(
                    {"path": rfp, "ext": docguard.normalize_ext(rfp), "mtime": mtime, "size": size}
                )
                agent_total_docs += 1

            for (topic_name, topic_dir_str), flist in sorted(sub_groups.items()):
                topic_dir = Path(topic_dir_str)
                latest = max(flist, key=lambda x: x["mtime"])
                card_dir = agent_root / safe_md_filename(agent_name)
                card_dir.mkdir(parents=True, exist_ok=True)
                card_file = card_dir / f"{safe_md_filename(topic_name)}.md"
                rel_card = card_file.relative_to(vault_path).with_suffix("").as_posix()
                wiki_link = f"[[{rel_card}|{topic_name}]]"

                state_key = f"agent::{agent_name}::{topic_dir_str}"
                sig = _group_signature(flist, extra_salt=salt)
                new_state[state_key] = sig

                related_cards = []
                if auto_link_agents and t1_root_to_cards:
                    # Build concise topic query from top filenames + cached excerpts
                    sample_bits = [topic_name]
                    for f in sorted(flist, key=lambda x: x["mtime"], reverse=True)[:4]:
                        sample_bits.append(f["path"].stem)
                        ex = _get_doc_excerpt(f["path"], excerpts_map, 120, fallback_extract=False)
                        if ex:
                            sample_bits.append(ex)
                    related_cards = mgr.match_agent_group_to_t1_cards(
                        " ".join(sample_bits), t1_root_to_cards, top_k=2
                    )
                    agent_links_created += len(related_cards)

                if prev_state.get(state_key) == sig and card_file.exists():
                    agent_skipped += 1
                else:
                    auto_block = _build_agent_auto_block(
                        topic_dir, flist, related_cards, max_files, include_excerpts, excerpts_map, excerpt_max_chars
                    )
                    if card_file.exists():
                        old_text = card_file.read_text(encoding="utf-8", errors="replace")
                        new_text = _update_existing_card(old_text, "最新文件", latest["path"].name, today, auto_block)
                        card_file.write_text(new_text, encoding="utf-8")
                        agent_updated += 1
                    else:
                        new_text = _create_new_agent_card(
                            topic_name, agent_name, latest["path"].name, today, related_cards, auto_block
                        )
                        card_file.write_text(new_text, encoding="utf-8")
                        agent_created += 1

                agent_summaries.append(
                    {
                        "agent_name": agent_name,
                        "topic_name": topic_name,
                        "wiki_link": wiki_link,
                        "file_count": len(flist),
                        "latest_name": latest["path"].name,
                        "latest_uri": path_to_obsidian_uri(latest["path"]),
                        "latest_mtime": latest["mtime"],
                        "related": [c["wiki_link"] for c in related_cards],
                    }
                )

        # Write 04_AI_Agent_Memory/00_AI协作记忆总览.md
        agent_ov_path = agent_root / "00_AI协作记忆总览.md"
        by_agent = defaultdict(list)
        for s in agent_summaries:
            by_agent[s["agent_name"]].append(s)

        aov_lines = [
            "---",
            '类型: "AI记忆总览"',
            f"更新日期: {today}",
            f"AI过程卡数: {len(agent_summaries)}",
            f"过程文件总数: {agent_total_docs}",
            "tags:",
            "  - AI记忆",
            "  - MOC",
            "---",
            "",
            "# AI 助手协作记忆与过程文档总览",
            "",
            f"> 最近同步时间：{now_str} ｜ 接入助手：{len(by_agent)} 个 ｜ 过程记忆卡：**{len(agent_summaries)}** 张 ｜ 自动关联正式项目双链：**{agent_links_created}** 条",
            "",
        ]
        for aname, cards in sorted(by_agent.items()):
            cards_sorted = sorted(cards, key=lambda x: x["latest_mtime"], reverse=True)
            aov_lines.append(f"## {aname}（{len(cards_sorted)} 个主题 · {sum(c['file_count'] for c in cards_sorted)} 份文件）")
            aov_lines.append("")
            aov_lines.append("| 过程记忆卡 | 文件数 | 语义关联正式项目 | 最新文件 | 最近更新 |")
            aov_lines.append("| :--- | :---: | :--- | :--- | :---: |")
            for c in cards_sorted:
                dt = datetime.datetime.fromtimestamp(c["latest_mtime"]).strftime("%Y-%m-%d")
                rel_str = "、".join(c["related"]) if c["related"] else "-"
                aov_lines.append(
                    f"| {c['wiki_link']} | {c['file_count']} | {rel_str} | [{_escape_md_cell(c['latest_name'])}]({c['latest_uri']}) | {dt} |"
                )
            aov_lines.append("")
        agent_ov_path.write_text("\n".join(aov_lines), encoding="utf-8")

    _save_sync_state(new_state)

    # ---------------- PART 3: Generate Obsidian Bases (.base) & JSON Canvas (.canvas) ----------------
    bases_and_canvas = generate_obsidian_bases_and_canvas(
        vault_path=vault_path,
        assets_sub=assets_sub,
        agent_sub=agent_sub,
        card_summaries=card_summaries,
        agent_summaries=agent_summaries,
        total_docs=len(all_t1_entries),
        agent_total_docs=agent_total_docs,
        agent_links_created=agent_links_created,
        now_str=now_str,
    )

    return {
        "assets_root": str(assets_root),
        "agent_root": str(agent_root),
        "overview_path": str(overview_path),
        "bases_files": bases_and_canvas["bases_files"],
        "canvas_file": bases_and_canvas["canvas_file"],
        "created_cards": t1_created,
        "updated_cards": t1_updated,
        "skipped_cards": t1_skipped,
        "total_cards": len(card_summaries),
        "total_docs": len(all_t1_entries),
        "agent_created_cards": agent_created,
        "agent_updated_cards": agent_updated,
        "agent_skipped_cards": agent_skipped,
        "agent_total_cards": len(agent_summaries),
        "agent_total_docs": agent_total_docs,
        "agent_links_created": agent_links_created,
        "missing_roots": missing_roots,
        "synced_at": now_str,
    }


def _hex16(seed: str, used: set) -> str:
    idx = 0
    while True:
        h = hashlib.sha256(f"{seed}#{idx}".encode("utf-8")).hexdigest()[:16]
        if h not in used:
            used.add(h)
            return h
        idx += 1


def generate_obsidian_bases_and_canvas(
    vault_path: Path,
    assets_sub: str,
    agent_sub: str,
    card_summaries: list,
    agent_summaries: list,
    total_docs: int,
    agent_total_docs: int,
    agent_links_created: int,
    now_str: str,
) -> dict:
    """
    Generate valid Obsidian Bases (.base) dashboards and a JSON Canvas 1.0 (.canvas)
    visual relationship graph linking T1 formal projects with AI Agent memory cards.
    """
    assets_root = vault_path / assets_sub
    agent_root = vault_path / agent_sub
    assets_root.mkdir(parents=True, exist_ok=True)
    agent_root.mkdir(parents=True, exist_ok=True)

    # 1. T1 Project Assets Base (01_数据资产总看板.base)
    assets_base_path = assets_root / "01_数据资产总看板.base"
    assets_base_yaml = f"""filters:
  and:
    - 'file.inFolder("{assets_sub}")'
    - '类型 == "项目主控卡"'

properties:
  file.name:
    displayName: "项目名称"
  note.业务条线:
    displayName: "业务条线"
  note.所属工作区:
    displayName: "工作区"
  note.状态:
    displayName: "状态"
  note.优先级:
    displayName: "优先级"
  note.牵头人:
    displayName: "牵头人"
  note.最新定稿:
    displayName: "最新定稿"
  note.更新日期:
    displayName: "更新日期"

views:
  - type: table
    name: "按业务条线分组总表"
    groupBy:
      property: 业务条线
      direction: ASC
    sort:
      - property: 更新日期
        direction: DESC
      - property: file.name
        direction: ASC
    order:
      - file.name
      - 业务条线
      - 状态
      - 优先级
      - 牵头人
      - 最新定稿
      - 更新日期

  - type: kanban
    name: "项目状态看板"
    groupBy:
      property: note.状态
      direction: ASC
    groupOrder:
      - 进行中
      - 待跟进
      - 已上报
      - 已完成
      - 已归档
      - null
    sort:
      - property: 更新日期
        direction: DESC
    order:
      - file.name
      - 业务条线
      - 优先级
      - 最新定稿

  - type: table
    name: "高优先级重点项目"
    filters:
      and:
        - '优先级 == "高"'
    sort:
      - property: 更新日期
        direction: DESC
    order:
      - file.name
      - 业务条线
      - 状态
      - 牵头人
      - 最新定稿
      - 更新日期

  - type: cards
    name: "最近更新资产卡片"
    limit: 30
    sort:
      - property: 更新日期
        direction: DESC
    order:
      - file.name
      - 业务条线
      - 状态
      - 最新定稿
      - 更新日期
"""
    assets_base_path.write_text(assets_base_yaml, encoding="utf-8")

    # 2. Meeting Notes & Action Items Base (03_会议纪要与行动项看板.base)
    meeting_base_path = assets_root / "03_会议纪要与行动项看板.base"
    meeting_base_yaml = """filters:
  and:
    - '类型 == "会议纪要"'

properties:
  file.name:
    displayName: "纪要标题"
  note.关联项目:
    displayName: "关联项目"
  note.会议日期:
    displayName: "会议日期"
  note.参会方:
    displayName: "参会方/牵头人"
  note.状态:
    displayName: "跟进状态"
  note.抽取引擎:
    displayName: "抽取引擎"

views:
  - type: table
    name: "全部会议与决策纪要"
    sort:
      - property: 会议日期
        direction: DESC
    order:
      - file.name
      - 关联项目
      - 会议日期
      - 参会方
      - 状态
      - 抽取引擎

  - type: kanban
    name: "纪要跟进状态看板"
    groupBy:
      property: note.状态
      direction: ASC
    groupOrder:
      - 待跟进
      - 进行中
      - 已闭环
      - null
    order:
      - file.name
      - 会议日期
      - 参会方
"""
    meeting_base_path.write_text(meeting_base_yaml, encoding="utf-8")

    # 3. AI Agent Memory Base (04_AI_Agent_Memory/01_AI协作记忆看板.base)
    agent_base_path = agent_root / "01_AI协作记忆看板.base"
    agent_base_yaml = f"""filters:
  and:
    - 'file.inFolder("{agent_sub}")'
    - '类型 == "AI过程记忆"'

properties:
  file.name:
    displayName: "过程主题"
  note.AI助手:
    displayName: "AI 助手"
  note.关联项目:
    displayName: "语义关联正式项目"
  note.最新文件:
    displayName: "最新过程文件"
  note.更新日期:
    displayName: "更新日期"

views:
  - type: table
    name: "按 AI 助手分组总表"
    groupBy:
      property: AI助手
      direction: ASC
    sort:
      - property: 更新日期
        direction: DESC
    order:
      - file.name
      - AI助手
      - 关联项目
      - 最新文件
      - 更新日期

  - type: cards
    name: "最近 AI 协作产出"
    limit: 30
    sort:
      - property: 更新日期
        direction: DESC
    order:
      - file.name
      - AI助手
      - 关联项目
      - 最新文件
      - 更新日期
"""
    agent_base_path.write_text(agent_base_yaml, encoding="utf-8")

    # 4. JSON Canvas 1.0 Relationship Graph (03_Assets_Index/02_数据资产关联图谱.canvas)
    canvas_path = assets_root / "02_数据资产关联图谱.canvas"
    used_ids = set()
    nodes = []
    edges = []

    top_t1 = sorted(card_summaries, key=lambda x: x["latest_mtime"], reverse=True)[:18]
    top_ai = sorted(agent_summaries, key=lambda x: x["latest_mtime"], reverse=True)[:14]

    # Layout constants (CJK 1.5x wide cards, aligned to 20px grid)
    card_w, card_h = 440, 220
    gap_x, gap_y = 60, 50
    t1_cols = 2
    t1_rows = max(1, (len(top_t1) + t1_cols - 1) // t1_cols)
    t1_group_w = t1_cols * card_w + (t1_cols + 1) * gap_x
    t1_group_h = max(360, t1_rows * card_h + (t1_rows + 1) * gap_y + 40)
    t1_group_x = -t1_group_w - 160
    t1_group_y = -t1_group_h // 2

    ai_cols = 2
    ai_rows = max(1, (len(top_ai) + ai_cols - 1) // ai_cols)
    ai_group_w = ai_cols * card_w + (ai_cols + 1) * gap_x
    ai_group_h = max(360, ai_rows * card_h + (ai_rows + 1) * gap_y + 40)
    ai_group_x = 640
    ai_group_y = -ai_group_h // 2

    # Background group nodes first (lowest z-index)
    t1_group_id = _hex16("group_t1", used_ids)
    nodes.append(
        {
            "id": t1_group_id,
            "type": "group",
            "x": t1_group_x,
            "y": t1_group_y,
            "width": t1_group_w,
            "height": t1_group_h,
            "label": f"T1 正式核心项目资产（最近活跃 {len(top_t1)} / 共 {len(card_summaries)} 项）",
            "color": "5",
        }
    )

    ai_group_id = _hex16("group_ai", used_ids)
    nodes.append(
        {
            "id": ai_group_id,
            "type": "group",
            "x": ai_group_x,
            "y": ai_group_y,
            "width": ai_group_w,
            "height": ai_group_h,
            "label": f"AI 助手过程与记忆（最近活跃 {len(top_ai)} / 共 {len(agent_summaries)} 项）",
            "color": "6",
        }
    )

    # Central Hub Text Node
    hub_id = _hex16("hub_center", used_ids)
    hub_text = (
        "# 本地数据资产中枢\n\n"
        f"- **同步时间**：{now_str}\n"
        f"- **T1 正式资产卡**：{len(card_summaries)} 张（{total_docs} 份定稿）\n"
        f"- **AI 过程记忆卡**：{len(agent_summaries)} 张（{agent_total_docs} 份过程文件）\n"
        f"- **自动语义双链**：{agent_links_created} 条\n\n"
        "双击任意节点可直接预览或编辑卡片。"
    )
    nodes.append(
        {
            "id": hub_id,
            "type": "text",
            "x": 0,
            "y": -140,
            "width": 480,
            "height": 280,
            "color": "#0B63A8",
            "text": hub_text,
        }
    )

    # T1 Project File Nodes
    wiki_to_node_id = {}
    for idx, c in enumerate(top_t1):
        col = idx % t1_cols
        row = idx // t1_cols
        nx = t1_group_x + gap_x + col * (card_w + gap_x)
        ny = t1_group_y + 40 + gap_y + row * (card_h + gap_y)
        nid = _hex16(f"t1_node_{c['wiki_link']}", used_ids)
        # Extract relative path from [[path|alias]]
        m = re.match(r"^\[\[([^|\]]+)", c["wiki_link"])
        rel_md = f"{m.group(1)}.md" if m else ""
        if not rel_md:
            continue
        wiki_to_node_id[c["wiki_link"]] = nid
        nodes.append(
            {
                "id": nid,
                "type": "file",
                "x": nx,
                "y": ny,
                "width": card_w,
                "height": card_h,
                "file": rel_md,
            }
        )
        if col == t1_cols - 1 or idx < 4:
            edges.append(
                {
                    "id": _hex16(f"edge_hub_t1_{nid}", used_ids),
                    "fromNode": nid,
                    "fromSide": "right",
                    "toNode": hub_id,
                    "toSide": "left",
                    "toEnd": "arrow",
                    "color": "5",
                }
            )

    # AI Agent File Nodes + Semantic Cross-Links to T1 Project Nodes
    for idx, a in enumerate(top_ai):
        col = idx % ai_cols
        row = idx // ai_cols
        nx = ai_group_x + gap_x + col * (card_w + gap_x)
        ny = ai_group_y + 40 + gap_y + row * (card_h + gap_y)
        nid = _hex16(f"ai_node_{a['wiki_link']}", used_ids)
        m = re.match(r"^\[\[([^|\]]+)", a["wiki_link"])
        rel_md = f"{m.group(1)}.md" if m else ""
        if not rel_md:
            continue
        nodes.append(
            {
                "id": nid,
                "type": "file",
                "x": nx,
                "y": ny,
                "width": card_w,
                "height": card_h,
                "file": rel_md,
            }
        )

        linked_t1 = False
        for rel_wiki in a.get("related", []):
            target_nid = wiki_to_node_id.get(rel_wiki)
            if target_nid:
                edges.append(
                    {
                        "id": _hex16(f"edge_ai_t1_{nid}_{target_nid}", used_ids),
                        "fromNode": nid,
                        "fromSide": "left",
                        "toNode": target_nid,
                        "toSide": "right",
                        "toEnd": "arrow",
                        "color": "2",
                        "label": "语义关联",
                    }
                )
                linked_t1 = True
        if not linked_t1:
            edges.append(
                {
                    "id": _hex16(f"edge_ai_hub_{nid}", used_ids),
                    "fromNode": nid,
                    "fromSide": "left",
                    "toNode": hub_id,
                    "toSide": "right",
                    "toEnd": "arrow",
                    "color": "6",
                }
            )

    canvas_obj = {"nodes": nodes, "edges": edges}
    canvas_path.write_text(json.dumps(canvas_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "bases_files": [
            str(assets_base_path),
            str(meeting_base_path),
            str(agent_base_path),
        ],
        "canvas_file": str(canvas_path),
    }
