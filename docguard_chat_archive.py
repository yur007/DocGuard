#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智档 ZhiDang · 多 AI 工具本地对话定时归档引擎（零第三方依赖）
支持自动只读解析并增量归档为 Obsidian 标准 Markdown（单会话一文件 + 内部按天分节 + 无损保留手写批注）：
  1. Antigravity：~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl
  2. WorkBuddy：~/.workbuddy/workbuddy.db (mode=ro) + projects/**/*.jsonl
  3. Kimi 桌面端：%APPDATA%/kimi-desktop/daimon-share/**/wire.jsonl + conversation-titles.json
  4. Codex（ChatGPT 桌面端）：~/.codex/sessions/**/*.jsonl
  5. Gemini / IMA 收件箱：自动维护导入目录与导出提示词模板，自动补全 Frontmatter 与 Obsidian 语义双链
自动生成：
  - 按工具分区的子目录与规范 YAML Frontmatter
  - 基于 03_Assets_Index 的自动 [[项目主控卡]] 语义关联双链
  - Obsidian Bases 全局看板 (_AI对话全景看板.base)
"""

import datetime
import json
import os
import re
import sqlite3
from pathlib import Path

import docguard
import docguard_obsidian

MARKER_START = "<!-- ZHIDANG-CONV:START -->"
MARKER_END = "<!-- ZHIDANG-CONV:END -->"
STATE_PATH = docguard.LOGS_DIR / ".chat_archive_state.json"

DEFAULT_CHAT_ARCHIVE_CFG = {
    "enabled": True,
    "archive_dir": "",  # Empty -> auto <obsidian.vault_path>\<agent_subfolder>\00_对话归档
    "schedule_interval_min": 60,
    "enable_antigravity": True,
    "enable_workbuddy": True,
    "enable_kimi": True,
    "enable_codex": True,
    "skip_background_automations": True,
    "max_chars_per_turn": 12000,
    "auto_link_projects": True,
}

GEMINI_PROMPT_TEMPLATE = """---
type: guide
title: "Gemini 对话导出提示词模板（复制到 Gemini 使用）"
tags:
  - ai-conversation
  - guide
---

# Gemini 对话快速归档指南

由于 Gemini 桌面端为纯云端网页壳（本地不落盘明文聊天库），每次完成重要讨论后，把下面这段提示词发给 Gemini，将它输出的 Markdown 直接复制保存为本目录下的 `.md` 文件（例如 `2026-12-30_主题名称.md`），**智档 ZhiDang 会在下次定时归档时自动为你补齐 Obsidian `[[项目双链]]` 并纳入离线语义检索**：

```text
请把我们刚才的完整讨论整理为一份结构清晰的 Markdown 复盘文档，要求：
1. 顶部包含核心结论、关键数据与待办行动项（如有）；
2. 按议题分二级标题（##），保留关键问答逻辑与最终定稿建议；
3. 语言精炼、便于长期存档到 Obsidian 知识库检索。
```
"""

IMA_GUIDE_TEMPLATE = """---
type: guide
title: "IMA 对话导入说明"
tags:
  - ai-conversation
  - guide
---

# IMA 对话导入收件箱

将你在 **ima.copilot** 中导出的 Markdown 或笔记文本保存到本目录，**智档 ZhiDang** 会在定时归档时自动补齐统一属性、挂载 Obsidian `[[项目主控卡]]` 双链，并纳入离线语义检索库。
"""


def get_chat_archive_config(cfg: dict) -> dict:
    merged = dict(DEFAULT_CHAT_ARCHIVE_CFG)
    raw = cfg.get("chat_archive")
    if isinstance(raw, dict):
        merged.update(raw)
    return merged


def resolve_archive_root(cfg: dict) -> Path:
    ca = get_chat_archive_config(cfg)
    custom = str(ca.get("archive_dir") or "").strip()
    if custom:
        return Path(custom)
    obs = docguard_obsidian.get_obsidian_config(cfg)
    vault = str(obs.get("vault_path") or "").strip()
    agent_sub = str(obs.get("agent_subfolder") or "04_AI_Agent_Memory").strip() or "04_AI_Agent_Memory"
    if vault:
        return Path(vault) / agent_sub / "00_对话归档"
    return docguard.SCRIPT_DIR / "chat_archive"


def _load_state() -> dict:
    if not STATE_PATH.exists():
        return {"files": {}, "last_run": ""}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("files"), dict):
            return data
    except Exception:
        pass
    return {"files": {}, "last_run": ""}


def _save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _safe_filename(text: str, max_len: int = 38) -> str:
    s = re.sub(r"[\r\n\t]+", " ", str(text or "")).strip()
    s = re.sub(r'[\\/:*?"<>|#\[\]^`]+', "", s)
    s = re.sub(r"\s+", " ", s).strip(" ._-")
    if len(s) > max_len:
        s = s[:max_len].rstrip(" ._-")
    return s or "未命名对话"


def _parse_iso_to_local(ts_val) -> datetime.datetime:
    """Convert ISO string or epoch seconds/milliseconds to local datetime."""
    if isinstance(ts_val, (int, float)) and ts_val > 0:
        sec = ts_val / 1000.0 if ts_val > 1e11 else float(ts_val)
        try:
            return datetime.datetime.fromtimestamp(sec)
        except Exception:
            pass
    s = str(ts_val or "").strip()
    if s:
        try:
            if s.endswith("Z"):
                dt = datetime.datetime.fromisoformat(s[:-1] + "+00:00")
                return dt.astimezone().replace(tzinfo=None)
            dt = datetime.datetime.fromisoformat(s)
            if dt.tzinfo is not None:
                return dt.astimezone().replace(tzinfo=None)
            return dt
        except Exception:
            pass
    return datetime.datetime.now()


def _extract_text_from_content(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                if item.strip():
                    parts.append(item.strip())
            elif isinstance(item, dict):
                itype = str(item.get("type", "")).lower()
                if itype in ("think", "thinking", "reasoning", "tool_use", "tool_result", "tool_call", "image", "image_url"):
                    continue
                txt = item.get("text") or item.get("content") or ""
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return "\n\n".join(parts).strip()
    return ""


def _clean_user_text(raw: str) -> str:
    if not raw:
        return ""
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.DOTALL)
    if m:
        raw = m.group(1)
    # Strip internal system wrapper tags
    raw = re.sub(r"<system-reminder>.*?</system-reminder>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"<CONTEXT_SUMMARY>.*?</CONTEXT_SUMMARY>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"<environment_context>.*?</environment_context>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"<INSTRUCTIONS>.*?</INSTRUCTIONS>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"<meta\b[^>]*/>\s*", "", raw, flags=re.IGNORECASE)
    return raw.strip()


def _infer_title(turns: list, fallback_title: str = "") -> str:
    t = str(fallback_title or "").strip()
    if t and len(t) >= 2 and not re.fullmatch(r"[0-9a-f-]{16,}", t.lower()):
        return t[:60]
    for turn in turns:
        if turn["role"] == "user" and turn["text"]:
            first_line = turn["text"].splitlines()[0].strip()
            first_line = re.sub(r"^(你好[，,、\s]*|请问[，,、\s]*)", "", first_line).strip()
            if len(first_line) >= 3:
                return first_line[:48]
    return "对话记录"


# =====================================================================
# PARSER 1: ANTIGRAVITY
# =====================================================================
def _parse_antigravity_file(jsonl_path: Path, max_chars: int = 12000) -> dict | None:
    conv_id = jsonl_path.parent.parent.parent.name
    turns = []
    explicit_user_seen = False
    try:
        with open(jsonl_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                typ = obj.get("type")
                dt = _parse_iso_to_local(obj.get("created_at"))
                if typ == "USER_INPUT":
                    src = obj.get("source", "")
                    raw = str(obj.get("content") or "")
                    if src == "USER_EXPLICIT" or "<USER_REQUEST>" in raw:
                        explicit_user_seen = True
                        txt = _clean_user_text(raw)
                        if txt:
                            turns.append({"role": "user", "speaker": "我", "dt": dt, "text": txt[:max_chars]})
                elif typ == "PLANNER_RESPONSE":
                    content = str(obj.get("content") or "").strip()
                    if content:
                        turns.append({"role": "assistant", "speaker": "Antigravity", "dt": dt, "text": content[:max_chars]})
    except OSError:
        return None

    # Ignore internal subagent transcripts that have no explicit user prompt
    if not explicit_user_seen or len(turns) < 2:
        return None
    return {
        "tool": "Antigravity",
        "tool_tag": "Antigravity",
        "conv_id": conv_id,
        "title": _infer_title(turns),
        "turns": turns,
        "source_file": str(jsonl_path),
    }


def _collect_antigravity_sources() -> list:
    brain = Path.home() / ".gemini" / "antigravity" / "brain"
    if not brain.exists():
        return []
    out = []
    for d in brain.iterdir():
        if not d.is_dir():
            continue
        p = d / ".system_generated" / "logs" / "transcript.jsonl"
        if p.is_file() and p.stat().st_size > 200:
            out.append(("Antigravity", d.name, p, ""))
    return out


# =====================================================================
# PARSER 2: WORKBUDDY
# =====================================================================
def _load_workbuddy_meta() -> dict:
    db = Path.home() / ".workbuddy" / "workbuddy.db"
    meta = {}
    if not db.exists():
        return meta
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0)
        rows = conn.execute(
            "SELECT id, COALESCE(custom_title, title, ''), is_background_automation, deleted_at FROM sessions"
        ).fetchall()
        conn.close()
        for sid, title, is_bg, deleted_at in rows:
            meta[str(sid)] = {
                "title": str(title or "").strip(),
                "is_bg": bool(is_bg),
                "deleted": bool(deleted_at),
            }
    except Exception:
        pass
    return meta


def _parse_workbuddy_file(jsonl_path: Path, title_hint: str = "", max_chars: int = 12000) -> dict | None:
    conv_id = jsonl_path.stem
    turns = []
    try:
        with open(jsonl_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"message"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if obj.get("type") != "message":
                    continue
                role = str(obj.get("role", "")).lower()
                if role not in ("user", "assistant"):
                    continue
                txt = _extract_text_from_content(obj.get("content"))
                if role == "user":
                    txt = _clean_user_text(txt)
                if not txt or len(txt) < 2:
                    continue
                dt = _parse_iso_to_local(obj.get("timestamp"))
                turns.append(
                    {
                        "role": role,
                        "speaker": "我" if role == "user" else "WorkBuddy",
                        "dt": dt,
                        "text": txt[:max_chars],
                    }
                )
    except OSError:
        return None

    has_user = any(t["role"] == "user" for t in turns)
    has_asst = any(t["role"] == "assistant" for t in turns)
    if not (has_user and has_asst):
        return None
    return {
        "tool": "WorkBuddy",
        "tool_tag": "WorkBuddy",
        "conv_id": conv_id,
        "title": _infer_title(turns, title_hint),
        "turns": turns,
        "source_file": str(jsonl_path),
    }


def _collect_workbuddy_sources(skip_bg: bool = True) -> list:
    proj_dir = Path.home() / ".workbuddy" / "projects"
    if not proj_dir.exists():
        return []
    meta = _load_workbuddy_meta()
    out = []
    for p in proj_dir.rglob("*.jsonl"):
        if not p.is_file():
            continue
        try:
            if p.stat().st_size < 1500:
                continue
        except OSError:
            continue
        sid = p.stem
        if skip_bg and sid.lower().startswith("agent-"):
            continue
        m = meta.get(sid, {})
        if m.get("deleted"):
            continue
        if skip_bg and (m.get("is_bg") or "automation-" in str(p.parent.name).lower()):
            continue
        out.append(("WorkBuddy", sid, p, m.get("title", "")))
    return out


# =====================================================================
# PARSER 3: KIMI DESKTOP
# =====================================================================
def _load_kimi_titles() -> dict:
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return {}
    tf = Path(appdata) / "kimi-desktop" / "kimi-agent" / "conversation-titles.json"
    titles = {}
    if not tf.exists():
        return titles
    try:
        raw = json.loads(tf.read_text(encoding="utf-8", errors="ignore"))
        if isinstance(raw, dict):
            for k, v in raw.items():
                cid = str(k).split(":")[-1].strip()
                t = v.get("title", "") if isinstance(v, dict) else str(v)
                if cid and t:
                    titles[cid] = t.strip()
    except Exception:
        pass
    return titles


def _parse_kimi_file(wire_path: Path, title_hint: str = "", max_chars: int = 12000) -> dict | None:
    # Folder name is typically conv-<id>
    conv_id = wire_path.parent.parent.parent.name
    turns = []
    last_key = None
    try:
        with open(wire_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if "context.append_message" not in line and "agent.message.appended" not in line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                ev_type = obj.get("type")
                if ev_type not in ("context.append_message", "agent.message.appended"):
                    continue
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue
                # agent.message.appended wraps payload in {"message": {"role": ..., "content": ...}, "meta": ...}
                if isinstance(msg.get("message"), dict):
                    msg = msg["message"]
                role = str(msg.get("role", "")).lower()
                if role not in ("user", "assistant"):
                    continue
                # In wire.jsonl, user turns arrive in context.append_message (avoid duplicating if mirrored)
                origin = msg.get("origin")
                if role == "user" and isinstance(origin, dict):
                    okind = str(origin.get("kind", "")).lower()
                    if okind and okind not in ("user", "steer"):
                        continue
                txt = _extract_text_from_content(msg.get("content"))
                if role == "user":
                    txt = _clean_user_text(txt)
                if not txt or len(txt) < 2:
                    continue
                dedup_key = (role, txt[:160])
                if dedup_key == last_key:
                    continue
                last_key = dedup_key
                dt = _parse_iso_to_local(obj.get("time"))
                turns.append(
                    {
                        "role": role,
                        "speaker": "我" if role == "user" else "Kimi",
                        "dt": dt,
                        "text": txt[:max_chars],
                    }
                )
    except OSError:
        return None

    has_user = any(t["role"] == "user" for t in turns)
    has_asst = any(t["role"] == "assistant" for t in turns)
    if not (has_user and has_asst):
        return None
    return {
        "tool": "Kimi",
        "tool_tag": "Kimi",
        "conv_id": conv_id,
        "title": _infer_title(turns, title_hint),
        "turns": turns,
        "source_file": str(wire_path),
    }


def _parse_kimi_transcript_files(day_paths: list, conv_id: str, title_hint: str = "", max_chars: int = 12000) -> dict | None:
    """Parse Kimi daily transcript JSONL files (supports multi-day conversations cleanly)."""
    turns = []
    last_key = None
    for dp in sorted(day_paths, key=lambda x: str(x)):
        try:
            with open(dp, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    role = str(obj.get("role", "")).lower()
                    if role not in ("user", "assistant"):
                        continue
                    txt = _extract_text_from_content(obj.get("content"))
                    if role == "user":
                        txt = _clean_user_text(txt)
                    if not txt or len(txt) < 2:
                        continue
                    dedup_key = (role, txt[:160])
                    if dedup_key == last_key:
                        continue
                    last_key = dedup_key
                    dt = _parse_iso_to_local(obj.get("ts") or obj.get("time"))
                    turns.append(
                        {
                            "role": role,
                            "speaker": "我" if role == "user" else "Kimi",
                            "dt": dt,
                            "text": txt[:max_chars],
                        }
                    )
        except OSError:
            continue

    has_user = any(t["role"] == "user" for t in turns)
    has_asst = any(t["role"] == "assistant" for t in turns)
    if not (has_user and has_asst):
        return None
    turns.sort(key=lambda t: t["dt"])
    return {
        "tool": "Kimi",
        "tool_tag": "Kimi",
        "conv_id": conv_id,
        "title": _infer_title(turns, title_hint),
        "turns": turns,
        "source_file": str(day_paths[-1]),
    }


def _collect_kimi_sources() -> list:
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return []
    base = Path(appdata) / "kimi-desktop" / "daimon-share"
    if not base.exists():
        return []
    titles = _load_kimi_titles()
    out = []
    seen_cids = set()

    # Primary: clean daily transcripts (covers both old & new Kimi protocol versions + multi-day sessions)
    days_root = base / "daimon" / "agents" / "main" / "memory" / "transcripts" / "days"
    if days_root.exists():
        grouped = {}
        for p in days_root.rglob("*.jsonl"):
            if not p.is_file():
                continue
            cid = p.stem
            if cid.lower().startswith("ctitle-"):
                continue
            grouped.setdefault(cid, []).append(p)
        for cid, paths in grouped.items():
            seen_cids.add(cid)
            clean_cid = cid[5:] if cid.startswith("conv-") else cid
            out.append(("Kimi", cid, sorted(paths, key=lambda x: str(x)), titles.get(clean_cid, titles.get(cid, ""))))

    # Fallback: wire.jsonl for brand-new sessions not yet flushed to transcripts/days
    for p in base.rglob("wire.jsonl"):
        if not p.is_file():
            continue
        try:
            if p.stat().st_size < 1000:
                continue
        except OSError:
            continue
        cid = p.parent.parent.parent.name
        if cid.lower().startswith("ctitle-") or cid in seen_cids:
            continue
        seen_cids.add(cid)
        clean_cid = cid[5:] if cid.startswith("conv-") else cid
        out.append(("Kimi", cid, p, titles.get(clean_cid, titles.get(cid, ""))))
    return out


# =====================================================================
# PARSER 4: CODEX (ChatGPT Desktop)
# =====================================================================
def _parse_codex_file(jsonl_path: Path, max_chars: int = 12000) -> dict | None:
    conv_id = jsonl_path.stem
    turns = []
    try:
        with open(jsonl_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"message"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
                if payload.get("type") != "message":
                    continue
                role = str(payload.get("role", "")).lower()
                if role not in ("user", "assistant"):
                    continue
                txt = _extract_text_from_content(payload.get("content"))
                if role == "user":
                    txt = _clean_user_text(txt)
                if not txt or len(txt) < 2:
                    continue
                dt = _parse_iso_to_local(obj.get("timestamp"))
                turns.append(
                    {
                        "role": role,
                        "speaker": "我" if role == "user" else "Codex",
                        "dt": dt,
                        "text": txt[:max_chars],
                    }
                )
    except OSError:
        return None

    if not (any(t["role"] == "user" for t in turns) and any(t["role"] == "assistant" for t in turns)):
        return None
    return {
        "tool": "Codex",
        "tool_tag": "Codex",
        "conv_id": conv_id,
        "title": _infer_title(turns),
        "turns": turns,
        "source_file": str(jsonl_path),
    }


def _collect_codex_sources() -> list:
    base = Path.home() / ".codex" / "sessions"
    if not base.exists():
        return []
    out = []
    for p in base.rglob("*.jsonl"):
        if p.is_file() and p.stat().st_size > 800:
            out.append(("Codex", p.stem, p, ""))
    return out


# =====================================================================
# OBSIDIAN PROJECT CARD MATCHER (FOR AUTO [[WIKI_LINKS]])
# =====================================================================
def _load_project_cards(cfg: dict) -> list:
    """Load existing project master cards recursively from Obsidian 03_Assets_Index for auto-linking."""
    obs = docguard_obsidian.get_obsidian_config(cfg)
    vault = str(obs.get("vault_path") or "").strip()
    if not vault:
        return []
    assets_dir = Path(vault) / (obs.get("assets_subfolder") or "03_Assets_Index")
    if not assets_dir.exists():
        return []

    stop_tokens = {
        "项目", "工作", "管理", "资料", "文档", "文件夹", "资产", "索引", "综合文档",
        "年度计划", "年度工作计划", "周工作计划", "工作计划", "工作规划", "工作手册",
        "职位说明书", "专项工作", "其他", "综合", "总览", "数据资产总览", "汇总",
        "报告", "汇报", "模板", "方案", "会议", "记录", "附件", "材料", "通知", "文件",
    }

    md_files = [m for m in assets_dir.rglob("*.md") if not m.name.startswith(("00_", "_"))]
    stem_counts = {}
    for md in md_files:
        stem_counts[md.stem] = stem_counts.get(md.stem, 0) + 1

    cards = []
    for md in md_files:
        stem = md.stem
        if stem.endswith("_综合文档"):
            continue
        clean = re.sub(r"^(项目主控卡_|资产卡_|\d+(?:\.\d+)*\s*[-_.]?\s*)", "", stem).strip()
        if not clean or len(clean) < 3 or clean in stop_tokens:
            continue
        tokens = [
            tok.lower()
            for tok in re.findall(r"[\u4e00-\u9fff]{3,}|[A-Za-z][A-Za-z0-9_-]{3,}", clean)
            if tok.lower() not in stop_tokens and not re.fullmatch(r"20\d{2}", tok)
        ]
        if not tokens:
            continue
        # Disambiguate duplicate card basenames using relative path in Obsidian
        if stem_counts.get(stem, 1) > 1:
            rel_no_ext = md.relative_to(assets_dir).with_suffix("").as_posix()
            link_target = f"{(obs.get('assets_subfolder') or '03_Assets_Index')}/{rel_no_ext}|{stem}"
        else:
            link_target = stem
        cards.append({"link": link_target, "stem": stem, "clean": clean.lower(), "tokens": tokens})
    return cards


def _match_related_projects(title: str, sample_text: str, project_cards: list, top_n: int = 3) -> list:
    if not project_cards:
        return []
    hay = f"{title}\n{title}\n{sample_text[:3000]}".lower()
    scored = []
    for card in project_cards:
        score = 0.0
        if len(card["clean"]) >= 4 and card["clean"] in hay:
            score += 10.0 + min(5.0, len(card["clean"]) * 0.5)
        else:
            for tok in card["tokens"]:
                if tok in hay:
                    score += 4.0 + min(4.0, len(tok) * 0.6)
        if score >= 6.0:
            scored.append((score, card["link"]))
    scored.sort(key=lambda x: -x[0])
    return [lnk for _, lnk in scored[:top_n]]


# =====================================================================
# MARKDOWN RENDERER (SINGLE FILE PER SESSION + DATE SUBHEADINGS + LOSSLESS NOTES)
# =====================================================================
def _render_conversation_markdown(conv: dict, related_cards: list, existing_text: str = "") -> str:
    turns = conv["turns"]
    first_dt = turns[0]["dt"]
    last_dt = turns[-1]["dt"]
    created_str = first_dt.strftime("%Y-%m-%d")
    updated_str = last_dt.strftime("%Y-%m-%d")
    updated_ts = last_dt.strftime("%Y-%m-%d %H:%M")

    title_safe = conv["title"].replace('"', '\\"')
    related_yaml = ""
    if related_cards:
        related_yaml = "related_projects:\n" + "\n".join(f'  - "[[{c}]]"' for c in related_cards) + "\n"
    else:
        related_yaml = "related_projects: []\n"

    frontmatter = (
        "---\n"
        "type: ai_conversation\n"
        f'tool: "{conv["tool"]}"\n'
        f'conversation_id: "{conv["conv_id"]}"\n'
        f'title: "{title_safe}"\n'
        f'created: "{created_str}"\n'
        f'updated: "{updated_str}"\n'
        f"turns: {len(turns)}\n"
        f"{related_yaml}"
        "tags:\n"
        "  - ai-conversation\n"
        f'  - ai/{conv["tool_tag"]}\n'
        "---\n"
    )

    # Build auto-managed body grouped by date (## YYYY-MM-DD)
    rel_links_line = (
        " · ".join(f"[[{c}]]" for c in related_cards)
        if related_cards
        else "暂无自动匹配项目（可在上方批注区手工添加 `[[双链]]`）"
    )
    body_lines = [
        MARKER_START,
        f"> **来源工具**：{conv['tool']} · **对话轮数**：{len(turns)} 轮 · **时间跨度**：{created_str} ~ {updated_ts}",
        f"> **关联项目主控卡**：{rel_links_line}",
        "",
    ]

    current_day = None
    for turn in turns:
        day_str = turn["dt"].strftime("%Y-%m-%d")
        hm_str = turn["dt"].strftime("%H:%M")
        if day_str != current_day:
            current_day = day_str
            body_lines.append(f"## {day_str}")
            body_lines.append("")
        icon = "🧑" if turn["role"] == "user" else "🤖"
        body_lines.append(f"### {icon} {turn['speaker']} · {hm_str}")
        body_lines.append("")
        body_lines.append(turn["text"])
        body_lines.append("")

    body_lines.append(MARKER_END)
    auto_block = "\n".join(body_lines)

    # Preserve user handwritten notes outside MARKER_START..MARKER_END!
    if existing_text and MARKER_START in existing_text and MARKER_END in existing_text:
        pre, rest = existing_text.split(MARKER_START, 1)
        _, post = rest.split(MARKER_END, 1)
        # Replace old frontmatter in pre while keeping any custom notes between --- and MARKER_START
        fm_match = re.match(r"^---\r?\n.*?\r?\n---\r?\n", pre, flags=re.DOTALL)
        user_notes_above = pre[fm_match.end() :] if fm_match else pre
        return frontmatter + user_notes_above + auto_block + post

    default_notes = (
        "\n> [!tip] 个人复盘与批注区（定时刷新时永久保留，绝不覆盖）\n"
        "> 可在此记录本次对话的核心结论、行动项或手工补充 `[[双链]]`。\n\n"
    )
    return frontmatter + default_notes + auto_block + "\n"


def _write_bases_dashboard(archive_root: Path, cfg: dict) -> Path:
    """Create/refresh Obsidian Bases (.base) global conversation dashboard."""
    obs = docguard_obsidian.get_obsidian_config(cfg)
    vault = str(obs.get("vault_path") or "").strip()
    rel_folder = ""
    if vault:
        try:
            rel_folder = archive_root.resolve().relative_to(Path(vault).resolve()).as_posix()
        except Exception:
            rel_folder = ""

    folder_filter = f'    - file.inFolder("{rel_folder}")\n' if rel_folder else ""
    base_yaml = (
        "filters:\n"
        "  and:\n"
        f"{folder_filter}"
        '    - note.type == "ai_conversation"\n'
        "properties:\n"
        "  note.tool:\n"
        '    displayName: "AI 工具"\n'
        "  note.title:\n"
        '    displayName: "对话主题"\n'
        "  note.turns:\n"
        '    displayName: "轮数"\n'
        "  note.created:\n"
        '    displayName: "开始日期"\n'
        "  note.updated:\n"
        '    displayName: "最近更新"\n'
        "  note.related_projects:\n"
        '    displayName: "关联项目"\n'
        "views:\n"
        "  - type: table\n"
        '    name: "全部 AI 对话（按最近更新）"\n'
        "    order:\n"
        "      - note.tool\n"
        "      - file.name\n"
        "      - note.turns\n"
        "      - note.updated\n"
        "      - note.related_projects\n"
        "    sort:\n"
        "      - property: note.updated\n"
        "        direction: DESC\n"
        "  - type: table\n"
        '    name: "按 AI 工具分类"\n'
        "    groupBy:\n"
        "      property: note.tool\n"
        "      direction: ASC\n"
        "    order:\n"
        "      - file.name\n"
        "      - note.turns\n"
        "      - note.updated\n"
        "      - note.related_projects\n"
        "    sort:\n"
        "      - property: note.updated\n"
        "        direction: DESC\n"
    )
    bp = archive_root / "_AI对话全景看板.base"
    bp.write_text(base_yaml, encoding="utf-8")
    return bp


def _ensure_inbox_folders(archive_root: Path, project_cards: list, auto_link: bool) -> int:
    """Ensure Gemini_收件箱 & IMA_收件箱 exist with guides, and enrich user-dropped .md files without frontmatter."""
    gem_dir = archive_root / "Gemini_收件箱"
    ima_dir = archive_root / "IMA_收件箱"
    gem_dir.mkdir(parents=True, exist_ok=True)
    ima_dir.mkdir(parents=True, exist_ok=True)

    gem_guide = gem_dir / "_Gemini_对话导出提示词模板.md"
    if not gem_guide.exists():
        gem_guide.write_text(GEMINI_PROMPT_TEMPLATE, encoding="utf-8")
    ima_guide = ima_dir / "_IMA_对话导出说明.md"
    if not ima_guide.exists():
        ima_guide.write_text(IMA_GUIDE_TEMPLATE, encoding="utf-8")

    enriched = 0
    for tool_name, tool_tag, folder in (("Gemini", "Gemini", gem_dir), ("IMA", "IMA", ima_dir)):
        for md in folder.glob("*.md"):
            if md.name.startswith("_"):
                continue
            try:
                raw = md.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if raw.lstrip().startswith("---"):
                continue
            st = md.stat()
            d_str = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
            rel = _match_related_projects(md.stem, raw, project_cards) if auto_link else []
            rel_yaml = (
                "related_projects:\n" + "\n".join(f'  - "[[{c}]]"' for c in rel) + "\n"
                if rel
                else "related_projects: []\n"
            )
            fm = (
                "---\n"
                "type: ai_conversation\n"
                f'tool: "{tool_name}"\n'
                f'title: "{md.stem.replace(chr(34), "")}"\n'
                f'created: "{d_str}"\n'
                f'updated: "{d_str}"\n'
                "turns: 1\n"
                f"{rel_yaml}"
                "tags:\n"
                "  - ai-conversation\n"
                f"  - ai/{tool_tag}\n"
                "---\n\n"
            )
            md.write_text(fm + raw, encoding="utf-8")
            enriched += 1
    return enriched


def sync_chat_archives(cfg: dict = None, force: bool = False) -> dict:
    """Incrementally parse local AI tool conversations into unified Obsidian Markdown archive."""
    if cfg is None:
        cfg = docguard.load_config()
    ca = get_chat_archive_config(cfg)
    archive_root = resolve_archive_root(cfg)
    archive_root.mkdir(parents=True, exist_ok=True)

    state = _load_state()
    files_state = state.setdefault("files", {})
    max_chars = int(ca.get("max_chars_per_turn") or 12000)
    auto_link = bool(ca.get("auto_link_projects", True))
    project_cards = _load_project_cards(cfg) if auto_link else []

    # Collect all candidate sources across enabled tools
    sources = []
    if ca.get("enable_antigravity", True):
        sources.extend(_collect_antigravity_sources())
    if ca.get("enable_workbuddy", True):
        sources.extend(_collect_workbuddy_sources(skip_bg=bool(ca.get("skip_background_automations", True))))
    if ca.get("enable_kimi", True):
        sources.extend(_collect_kimi_sources())
    if ca.get("enable_codex", True):
        sources.extend(_collect_codex_sources())

    stats = {
        "written": 0,
        "skipped_unchanged": 0,
        "skipped_empty": 0,
        "inbox_enriched": 0,
        "by_tool": {},
    }

    for tool_name, conv_id, src_path, title_hint in sources:
        tool_stat = stats["by_tool"].setdefault(tool_name, {"written": 0, "skipped": 0, "total_valid": 0})
        try:
            if isinstance(src_path, list):
                sigs = []
                for sp in src_path:
                    st = sp.stat()
                    sigs.append(f"{int(st.st_mtime)}:{st.st_size}")
                fp_sig = "|".join(sigs)
            else:
                st = src_path.stat()
                fp_sig = f"{int(st.st_mtime)}:{st.st_size}"
        except OSError:
            continue

        state_key = f"{tool_name}|{conv_id}"
        prev = files_state.get(state_key)
        if not force and isinstance(prev, dict) and prev.get("sig") == fp_sig:
            prev_out = prev.get("out_path", "")
            if prev_out == "__empty__":
                stats["skipped_empty"] += 1
                continue
            if prev_out and Path(prev_out).exists():
                stats["skipped_unchanged"] += 1
                tool_stat["skipped"] += 1
                tool_stat["total_valid"] += 1
                continue

        # Parse by tool adapter
        conv = None
        if tool_name == "Antigravity":
            conv = _parse_antigravity_file(src_path, max_chars=max_chars)
        elif tool_name == "WorkBuddy":
            conv = _parse_workbuddy_file(src_path, title_hint=title_hint, max_chars=max_chars)
        elif tool_name == "Kimi":
            if isinstance(src_path, list):
                conv = _parse_kimi_transcript_files(src_path, conv_id, title_hint=title_hint, max_chars=max_chars)
            else:
                conv = _parse_kimi_file(src_path, title_hint=title_hint, max_chars=max_chars)
        elif tool_name == "Codex":
            conv = _parse_codex_file(src_path, max_chars=max_chars)

        if not conv or not conv.get("turns"):
            files_state[state_key] = {"sig": fp_sig, "out_path": "__empty__"}
            stats["skipped_empty"] += 1
            continue

        tool_dir = archive_root / tool_name
        tool_dir.mkdir(parents=True, exist_ok=True)

        # Reuse previous output path if it already exists so Obsidian links never break!
        out_path = None
        if isinstance(prev, dict) and prev.get("out_path") and prev["out_path"] != "__empty__":
            cand = Path(prev["out_path"])
            if cand.exists() and cand.parent == tool_dir:
                out_path = cand
        if out_path is None:
            date_prefix = conv["turns"][0]["dt"].strftime("%Y-%m-%d")
            short_id = re.sub(r"[^A-Za-z0-9]", "", conv_id)[-6:] or "000000"
            fname = f"{date_prefix}_{_safe_filename(conv['title'])}_{short_id}.md"
            out_path = tool_dir / fname

        existing_text = ""
        if out_path.exists():
            try:
                existing_text = out_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                existing_text = ""

        sample_text = "\n".join(t["text"][:400] for t in conv["turns"][:8])
        related = _match_related_projects(conv["title"], sample_text, project_cards) if auto_link else []
        md_content = _render_conversation_markdown(conv, related, existing_text=existing_text)
        out_path.write_text(md_content, encoding="utf-8")

        files_state[state_key] = {"sig": fp_sig, "out_path": str(out_path)}
        stats["written"] += 1
        tool_stat["written"] += 1
        tool_stat["total_valid"] += 1

    stats["inbox_enriched"] = _ensure_inbox_folders(archive_root, project_cards, auto_link)
    base_path = _write_bases_dashboard(archive_root, cfg)

    state["last_run"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _save_state(state)

    return {
        "ok": True,
        "archive_root": str(archive_root),
        "base_path": str(base_path),
        "synced_at": state["last_run"],
        **stats,
    }


def get_chat_archive_status(cfg: dict = None) -> dict:
    if cfg is None:
        cfg = docguard.load_config()
    ca = get_chat_archive_config(cfg)
    root = resolve_archive_root(cfg)
    state = _load_state()
    counts = {}
    total_md = 0
    if root.exists():
        for sub in sorted(root.iterdir()):
            if sub.is_dir():
                c = sum(1 for f in sub.glob("*.md") if not f.name.startswith("_"))
                counts[sub.name] = c
                total_md += c
    return {
        "archive_root": str(root),
        "last_run": state.get("last_run", ""),
        "total_archived": total_md,
        "by_folder": counts,
        "config": ca,
    }
