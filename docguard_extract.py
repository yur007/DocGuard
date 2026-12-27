#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DocGuard <-> Google LangExtract 结构化文档要点抽取模块
特点:
  1. 优先使用 Google LangExtract (lx.extract) 调用 Gemini 或本地 Ollama 模型，
     从 Word/PDF/PPT/Excel/Markdown 中抽取结构化要素并保留精确原文溯源区间。
  2. 当尚未安装 langextract 或未配置 API Key 时，自动降级为本地离线启发式规则抽取，
     保证功能随时可用，同时给出清晰升级指引。
  3. 支持将抽取结果一键生成符合用户「会议与决策纪要」模板的 Obsidian Markdown 卡片。
"""

import datetime
import os
import re
from pathlib import Path

import docguard
import docguard_obsidian
import docsearch_engine

try:
    import langextract as lx
    HAS_LANGEXTRACT = True
except ImportError:
    lx = None
    HAS_LANGEXTRACT = False

DEFAULT_LANGEXTRACT_CFG = {
    "model_id": "gemini-2.5-flash",
    "api_key": "",
    "model_url": "",
    "max_input_chars": 12000,
}


def get_langextract_config(cfg: dict) -> dict:
    merged = dict(DEFAULT_LANGEXTRACT_CFG)
    raw = cfg.get("langextract")
    if isinstance(raw, dict):
        merged.update(raw)
    return merged


def _build_lx_examples():
    return [
        lx.data.ExampleData(
            text=(
                "2026年5月18日，项目管理部召开年度战略项目推进会。会议明确由李华牵头，"
                "在2026年6月15日前完成年度项目执行方案终稿报送，目标压降运营成本1200万元。"
                "主要风险在于部分外部接口联调周期较长，需研发部同步跟进。"
            ),
            extractions=[
                lx.data.Extraction(
                    extraction_class="核心结论与口径",
                    extraction_text="在2026年6月15日前完成年度项目执行方案终稿报送，目标压降运营成本1200万元",
                    attributes={"类型": "核心目标"},
                ),
                lx.data.Extraction(
                    extraction_class="牵头人",
                    extraction_text="李华",
                    attributes={"部门": "项目管理部"},
                ),
                lx.data.Extraction(
                    extraction_class="截止日期",
                    extraction_text="2026年6月15日",
                    attributes={"事项": "完成年度项目执行方案终稿报送"},
                ),
                lx.data.Extraction(
                    extraction_class="行动项",
                    extraction_text="完成年度项目执行方案终稿报送",
                    attributes={"责任人": "李华", "截止日期": "2026年6月15日"},
                ),
                lx.data.Extraction(
                    extraction_class="关键指标",
                    extraction_text="压降运营成本1200万元",
                    attributes={"类型": "金额"},
                ),
                lx.data.Extraction(
                    extraction_class="关键风险",
                    extraction_text="部分外部接口联调周期较长，需研发部同步跟进",
                    attributes={"跟进方": "研发部"},
                ),
            ],
        )
    ]


def _extract_with_langextract(text: str, lx_cfg: dict) -> list:
    prompt = (
        "从这份中文办公文档（方案、报告、请示或会议纪要）中精准抽取以下结构化信息，"
        "务必严格摘取原文中的真实表述（不要改写）："
        "核心结论与口径、牵头人、截止日期、行动项、关键指标、关键风险。"
    )
    model_id = str(lx_cfg.get("model_id", "gemini-2.5-flash")).strip() or "gemini-2.5-flash"
    api_key = str(lx_cfg.get("api_key", "")).strip() or os.environ.get("LANGEXTRACT_API_KEY") or os.environ.get("GEMINI_API_KEY") or ""
    model_url = str(lx_cfg.get("model_url", "")).strip()

    kwargs = {
        "text_or_documents": text,
        "prompt_description": prompt,
        "examples": _build_lx_examples(),
        "model_id": model_id,
    }
    if model_url:
        kwargs["model_url"] = model_url
        kwargs["fence_output"] = False
        kwargs["use_schema_constraints"] = False
    elif api_key:
        kwargs["api_key"] = api_key
    else:
        raise RuntimeError("未配置 LANGEXTRACT_API_KEY / GEMINI_API_KEY 或本地 Ollama model_url")

    result = lx.extract(**kwargs)
    items = []
    for ext in getattr(result, "extractions", []) or []:
        ci = getattr(ext, "char_interval", None)
        start_pos = getattr(ci, "start_pos", None) if ci else None
        end_pos = getattr(ci, "end_pos", None) if ci else None
        items.append(
            {
                "category": str(getattr(ext, "extraction_class", "其他")),
                "text": str(getattr(ext, "extraction_text", "")).strip(),
                "attributes": getattr(ext, "attributes", None) or {},
                "char_interval": [start_pos, end_pos] if start_pos is not None else None,
            }
        )
    return items


def _extract_local_heuristic(text: str) -> list:
    """Offline zero-dependency fallback extractor for dates, metrics, owners, actions, and risks."""
    items = []
    seen = set()

    def add(cat: str, val: str, attrs: dict = None):
        v = re.sub(r"\s+", " ", val).strip(" ，。；：,.;:")
        if not v or len(v) < 2:
            return
        key = (cat, v)
        if key in seen:
            return
        seen.add(key)
        items.append({"category": cat, "text": v[:160], "attributes": attrs or {}, "char_interval": None})

    sentences = [s.strip() for s in re.split(r"[。！？\n]+", text) if len(s.strip()) >= 6]

    for s in sentences:
        # Dates / deadlines
        for m in re.finditer(r"(20\d{2}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?(?:前|底)?)", s):
            if any(k in s for k in ("前", "截止", "完成", "报送", "节点", "召开", "印发")):
                add("截止日期", m.group(1), {"上下文": s[:60]})

        # Key metrics / numbers
        for m in re.finditer(r"(\d+(?:\.\d+)?\s*(?:亿元|万元|元|%|个百分点|家|份|人))", s):
            if len([i for i in items if i["category"] == "关键指标"]) < 8:
                add("关键指标", s[:90] if len(s) <= 90 else m.group(1))

        # Owners / departments
        m_owner = re.search(r"(?:由|牵头人[：:]|责任人[：:]|牵头部门[：:])\s*([\u4e00-\u9fff]{2,10})", s)
        if m_owner:
            add("牵头人", m_owner.group(1))

        # Action items
        if any(k in s for k in ("负责", "牵头", "完成", "推进", "落实", "跟进", "提交", "报送")) and len(s) <= 120:
            if len([i for i in items if i["category"] == "行动项"]) < 6:
                add("行动项", s)

        # Risks
        if any(k in s for k in ("风险", "分歧", "难点", "瓶颈", "问题", "障碍", "滞后")) and len(s) <= 140:
            if len([i for i in items if i["category"] == "关键风险"]) < 5:
                add("关键风险", s)

        # Conclusions
        if any(k in s for k in ("明确", "决定", "同意", "结论", "原则通过", "总体目标", "核心口径")) and len(s) <= 140:
            if len([i for i in items if i["category"] == "核心结论与口径"]) < 5:
                add("核心结论与口径", s)

    return items


def extract_document_structured(file_path: str, cfg: dict) -> dict:
    fp = Path(file_path)
    if not os.path.exists(docguard.win_long_path(fp)):
        raise FileNotFoundError(f"文件不存在: {file_path}")

    lx_cfg = get_langextract_config(cfg)
    max_chars = max(2000, int(lx_cfg.get("max_input_chars", 12000)))
    raw_text, is_scanned = docsearch_engine.extract_document_text(fp, max_pdf_pages=25)
    clean_text = docsearch_engine.sanitize_for_tokenizer(raw_text)

    if not clean_text:
        return {
            "path": str(fp),
            "filename": fp.name,
            "engine": "none",
            "has_langextract": HAS_LANGEXTRACT,
            "is_scanned": is_scanned,
            "extractions": [],
            "notice": "该文档未能提取到正文文本（可能是纯图片扫描件 PDF 或旧版加密格式）。",
        }

    truncated = clean_text[:max_chars]
    api_key = str(lx_cfg.get("api_key", "")).strip() or os.environ.get("LANGEXTRACT_API_KEY") or os.environ.get("GEMINI_API_KEY") or ""
    model_url = str(lx_cfg.get("model_url", "")).strip()

    if HAS_LANGEXTRACT and (api_key or model_url):
        try:
            exts = _extract_with_langextract(truncated, lx_cfg)
            return {
                "path": str(fp),
                "filename": fp.name,
                "engine": f"langextract ({lx_cfg.get('model_id', 'gemini-2.5-flash')})",
                "has_langextract": True,
                "is_scanned": is_scanned,
                "extractions": exts,
                "notice": f"已通过 Google LangExtract 精准抽取 {len(exts)} 条结构化要素（含原文溯源）。",
            }
        except Exception as e:
            # Graceful fallback to local heuristic so user always gets output
            exts = _extract_local_heuristic(truncated)
            return {
                "path": str(fp),
                "filename": fp.name,
                "engine": "local_heuristic_fallback",
                "has_langextract": HAS_LANGEXTRACT,
                "is_scanned": is_scanned,
                "extractions": exts,
                "notice": f"LangExtract 调用失败（{e}），已自动降级为本地离线规则抽取。",
            }

    exts = _extract_local_heuristic(truncated)
    reason = (
        "尚未安装 langextract（可双击「安装_langextract.bat」）"
        if not HAS_LANGEXTRACT
        else "尚未配置 Gemini API Key 或本地 Ollama 地址"
    )
    return {
        "path": str(fp),
        "filename": fp.name,
        "engine": "local_heuristic",
        "has_langextract": HAS_LANGEXTRACT,
        "is_scanned": is_scanned,
        "extractions": exts,
        "notice": f"当前使用本地离线规则抽取（{reason}；配置后可自动升级为 Google LangExtract 大模型精准溯源抽取）。",
    }


def save_extraction_to_obsidian_note(extract_res: dict, cfg: dict) -> dict:
    """Save structured extraction result as an Obsidian '会议与决策纪要' note."""
    obs_cfg = docguard_obsidian.get_obsidian_config(cfg)
    vault_raw = str(obs_cfg.get("vault_path", "")).strip()
    if not vault_raw or not Path(vault_raw).exists():
        raise FileNotFoundError(f"未找到 Obsidian Vault 路径: {vault_raw}")

    vault_path = Path(vault_raw)
    assets_sub = obs_cfg.get("assets_subfolder", "03_Assets_Index")
    notes_dir = vault_path / assets_sub / "_智能抽取纪要"
    notes_dir.mkdir(parents=True, exist_ok=True)

    today = datetime.datetime.now().strftime("%Y-%m-%d")
    src_path = Path(extract_res["path"])
    title = f"{today} {src_path.stem}"
    note_file = notes_dir / f"{docguard_obsidian.safe_md_filename(title)}.md"

    exts = extract_res.get("extractions", [])
    conclusions = [e["text"] for e in exts if e["category"] == "核心结论与口径"]
    owners = [e["text"] for e in exts if e["category"] == "牵头人"]
    actions = [e for e in exts if e["category"] == "行动项"]
    risks = [e["text"] for e in exts if e["category"] == "关键风险"]
    metrics = [e["text"] for e in exts if e["category"] == "关键指标"]
    deadlines = [e["text"] for e in exts if e["category"] == "截止日期"]

    file_uri = docguard_obsidian.path_to_obsidian_uri(src_path)
    dir_uri = docguard_obsidian.path_to_obsidian_uri(src_path.parent)

    lines = [
        "---",
        '类型: "会议纪要"',
        '关联项目: ""',
        f"会议日期: {today}",
        f'参会方: "{"、".join(owners[:5])}"',
        '状态: "待跟进"',
        f'抽取引擎: "{extract_res.get("engine", "")}"',
        "tags:",
        "  - 纪要",
        "  - LangExtract",
        "---",
        "",
        f"# {title}",
        "",
        "## 一、核心结论与已定口径",
    ]
    if conclusions:
        for i, c in enumerate(conclusions, 1):
            lines.append(f"{i}. {c}")
    else:
        lines.append("1. （待补充）")

    if metrics:
        lines.append("")
        lines.append("### 关键数据与指标")
        for m in metrics:
            lines.append(f"- {m}")

    lines.append("")
    lines.append("## 二、行动项拆解（Action Items）")
    if actions:
        for a in actions:
            attrs = a.get("attributes") or {}
            who = attrs.get("责任人") or (owners[0] if owners else "待指定")
            due = attrs.get("截止日期") or (deadlines[0] if deadlines else "待定")
            lines.append(f"- [ ] {a['text']} — {who} — {due}")
    else:
        lines.append("- [ ] 具体事项 — 责任人 — 截止日期")

    lines.append("")
    lines.append("## 三、关键风险与未决分歧")
    if risks:
        for r in risks:
            lines.append(f"- {r}")
    else:
        lines.append("- （暂无明显风险项）")

    lines.append("")
    lines.append("## 四、会议涉及原件")
    lines.append(f"- 附件原件：[{src_path.name}]({file_uri})")
    lines.append(f"- 所在目录：[打开本地文件夹]({dir_uri})")
    lines.append("")

    note_file.write_text("\n".join(lines), encoding="utf-8")
    return {
        "note_path": str(note_file),
        "title": title,
    }
