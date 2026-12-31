#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DocSearch 整合引擎模块（供 DocGuard 可视化控制台直接调用）
特点:
  1. 与 DocGuard 共享 docguard_config.json（自动继承 T1_core、excluded_dir_names 与 excluded_paths）。
  2. 复用 DocSearch_v1.0/docsearch.db 与 DocSearch_v1.0/models/，与独立脚本完全互通。
  3. 支持 Windows 超长路径 (win_long_path) 与懒加载 ONNX 模型，未装 fastembed 时自动降级为 SQLite FTS5 全文检索。
  4. 内置线程安全的后台异步增量建库与断点续建管理器，前端可实时查看进度并随时安全暂停。
"""

import ctypes
import datetime
import gc
import json
import os
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import docguard

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

SCRIPT_DIR = Path(__file__).resolve().parent
SEARCH_DIR = SCRIPT_DIR / "DocSearch_v1.0"
SEARCH_CONFIG_PATH = SEARCH_DIR / "docsearch_config.json"
DB_PATH = SEARCH_DIR / "docsearch.db"
MODELS_DIR = SEARCH_DIR / "models"

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    np = None
    HAS_NUMPY = False

try:
    from pypdf import PdfReader
    HAS_PYPDF = True
except ImportError:
    PdfReader = None
    HAS_PYPDF = False

try:
    from fastembed import TextEmbedding
    HAS_FASTEMBED = True
except ImportError:
    TextEmbedding = None
    HAS_FASTEMBED = False

try:
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    HAS_RERANKER = True
except ImportError:
    TextCrossEncoder = None
    HAS_RERANKER = False


def load_search_config() -> dict:
    cfg = {
        "inherit_docguard_config": True,
        "index_roots": [],
        "ai_agent_dirs": [],
        "allowed_extensions": [".docx", ".pdf", ".pptx", ".xlsx", ".txt", ".md", ".doc", ".xls", ".ppt"],
        "excluded_dir_names": [],
        "excluded_paths": [],
        "embedding_model": "BAAI/bge-small-zh-v1.5",
        "reranker_model": "BAAI/bge-reranker-v2-m3-int8",
        "search_synonyms": [
            "年终, 年度总结, 年中总结",
            "纪要, 会议纪要, 决策纪要",
        ],
        "max_file_size_mb": 50,
        "max_pdf_pages": 40,
        "chunk_size": 450,
        "chunk_overlap": 80,
        "max_chunks_per_doc": 18,
    }
    if SEARCH_CONFIG_PATH.exists():
        try:
            with open(SEARCH_CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass

    if cfg.get("inherit_docguard_config", True) and (
        docguard.DEFAULT_CONFIG_PATH.exists() or docguard.EXAMPLE_CONFIG_PATH.exists()
    ):
        try:
            dg = docguard.load_config()
            t1 = dg.get("tiers", {}).get("T1_core", [])
            if t1:
                cfg["index_roots"] = t1
            dg_agents = list(dg.get("ai_agent_dirs", [])) if isinstance(dg.get("ai_agent_dirs"), list) else []
            # Automatically include the unified AI Chat Archive folder in semantic search!
            try:
                import docguard_chat_archive
                ca_root = docguard_chat_archive.resolve_archive_root(dg)
                if ca_root.exists():
                    ca_norm = str(ca_root).lower()
                    if not any(str(a.get("path", "")).strip().lower() == ca_norm for a in dg_agents if isinstance(a, dict)):
                        dg_agents.append({"name": "AI对话归档", "path": str(ca_root)})
            except Exception:
                pass
            cfg["ai_agent_dirs"] = dg_agents
            dg_ex_dirs = dg.get("excluded_dir_names", [])
            if dg_ex_dirs:
                cfg["excluded_dir_names"] = sorted(
                    set(cfg.get("excluded_dir_names", []) + dg_ex_dirs)
                )
            dg_ex_paths = dg.get("excluded_paths", [])
            if dg_ex_paths:
                cfg["excluded_paths"] = sorted(
                    set(cfg.get("excluded_paths", []) + dg_ex_paths)
                )
            dg_exts = dg.get("allowed_extensions", [])
            if dg_exts:
                cfg["allowed_extensions"] = sorted(
                    set([e.lower() for e in dg_exts] + [".txt", ".md"])
                )
            if isinstance(dg.get("search_synonyms"), list):
                cfg["search_synonyms"] = dg["search_synonyms"]
            if dg.get("reranker_model"):
                cfg["reranker_model"] = str(dg["reranker_model"]).strip()
        except Exception:
            pass
    return cfg


def cjk_tokenize(text: str) -> str:
    if not text:
        return ""
    tokens = []
    for part in re.findall(r"[\u4e00-\u9fff]+|[A-Za-z0-9]+", text):
        if "\u4e00" <= part[0] <= "\u9fff":
            n = len(part)
            if n == 1:
                tokens.append(part)
            else:
                for i in range(n - 1):
                    tokens.append(part[i : i + 2])
                if n <= 4:
                    tokens.append(part)
        else:
            tokens.append(part.lower())
    return " ".join(tokens)


def extract_docx_text(path_str: str) -> str:
    texts = []
    with zipfile.ZipFile(path_str, "r") as zf:
        for name in ("word/document.xml", "word/header1.xml", "word/footer1.xml"):
            if name not in zf.namelist():
                continue
            root = ET.fromstring(zf.read(name))
            for p in root.iter():
                if p.tag.endswith("}p"):
                    para = "".join(t.text for t in p.iter() if t.tag.endswith("}t") and t.text)
                    if para.strip():
                        texts.append(para.strip())
    return "\n".join(texts)


def extract_pptx_text(path_str: str) -> str:
    texts = []
    with zipfile.ZipFile(path_str, "r") as zf:
        slides = sorted(
            n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")
        )
        for sname in slides:
            root = ET.fromstring(zf.read(sname))
            bits = [t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip()]
            if bits:
                texts.append(" ".join(bits))
    return "\n".join(texts)


def extract_xlsx_text(path_str: str) -> str:
    texts = []
    with zipfile.ZipFile(path_str, "r") as zf:
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si"):
                    s = "".join(t.text for t in si.iter() if t.tag.endswith("}t") and t.text)
                    if s.strip():
                        texts.append(s.strip())
    return "\n".join(texts[:2000])


def is_garbled_text(text: str) -> bool:
    """Detect broken PDF font-encoding (missing ToUnicode CMap) gibberish."""
    if not text:
        return False
    compact = re.sub(r"\s+", "", text)
    if len(compact) < 20:
        return False
    # Count normal CJK, ASCII alnum, and standard Chinese/English punctuation
    valid = len(
        re.findall(
            r"[\u4e00-\u9fffA-Za-z0-9，。、；：！？（）《》“”‘’【】—·\-.,:;!?()\[\]/%+=@#&*$¥￥]",
            compact,
        )
    )
    return (valid / len(compact)) < 0.62


def extract_pdf_text(path_str: str, max_pages: int = 40) -> tuple:
    if not HAS_PYPDF:
        return "", False
    reader = PdfReader(path_str)
    parts = []
    pages = reader.pages[:max_pages]
    for pg in pages:
        try:
            txt = pg.extract_text() or ""
            if txt.strip():
                parts.append(txt.strip())
        except Exception:
            continue
    full = "\n".join(parts)
    if is_garbled_text(full[:1500]):
        return "", True
    is_scanned = len(pages) > 0 and len(full.strip()) < 25
    return full, is_scanned


def extract_plain_text(path_str: str) -> str:
    for enc in ("utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            with open(path_str, "r", encoding=enc) as f:
                return f.read()
        except Exception:
            continue
    return ""


def extract_legacy_office_text(path_str: str, ext: str, max_chars: int = 12000) -> str:
    """
    Pure-Python zero-dependency text extractor for legacy .doc / .xls / .ppt / .wps files:
      - Handles HTML/XML-disguised exports (e.g., Qichacha .xls)
      - Handles ZIP-based files misnamed as legacy extensions
      - Uses dual-phase UTF-16LE CJK stream extraction for OLE2 binary documents
    """
    with open(path_str, "rb") as f:
        data = f.read(4 * 1024 * 1024)
    if not data:
        return ""

    head = data[:512].lstrip()
    # 1. Misnamed OOXML ZIP file
    if head.startswith(b"PK\x03\x04"):
        if ext == ".doc":
            return extract_docx_text(path_str)
        if ext == ".xls":
            return extract_xlsx_text(path_str)
        if ext == ".ppt":
            return extract_pptx_text(path_str)

    # 2. HTML / XML disguised .xls or .doc
    head_l = head.lower()
    if head_l.startswith((b"<html", b"<!doctype", b"<?xml", b"<table", b"\xef\xbb\xbf<")):
        for enc in ("utf-8", "gb18030", "utf-16", "latin-1"):
            try:
                raw = data.decode(enc)
                cleaned = re.sub(r"<(?:script|style)[^>]*>.*?</(?:script|style)>", " ", raw, flags=re.S | re.I)
                cleaned = re.sub(r"<[^>]+>", " ", cleaned)
                cleaned = re.sub(r"\s+", " ", cleaned).strip()
                if cleaned:
                    return cleaned[:max_chars]
            except Exception:
                continue

    # 3. Optional xlrd for .xls if available
    if ext == ".xls":
        try:
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(path_str)
            cells = []
            for sh in wb.sheets()[:8]:
                for rx in range(min(sh.nrows, 400)):
                    row_vals = [str(v).strip() for v in sh.row_values(rx) if str(v).strip()]
                    if row_vals:
                        cells.append(" ".join(row_vals))
                    if sum(len(x) for x in cells) >= max_chars:
                        break
            if cells:
                return "\n".join(cells)[:max_chars]
        except Exception:
            pass

    # 4. Dual-phase UTF-16LE extraction for OLE2 binary (.doc / .xls / .ppt / .wps)
    noise_re = re.compile(
        r"^(?:宋体|黑体|微软雅黑|仿宋|楷体|等线|Calibri|Times New Roman|Arial|Normal|Heading|"
        r"Default Paragraph|Root Entry|WordDocument|SummaryInformation|DocumentSummary|Workbook|PowerPoint)",
        re.I,
    )
    run_re = re.compile(r"[\u4e00-\u9fff][\u4e00-\u9fff0-9A-Za-z，。、；：！？（）《》“”‘’\-—·.,:%/\s]{3,}")

    def parse_phase(buf: bytes) -> list:
        txt = buf.decode("utf-16-le", errors="ignore")
        out = []
        seen = set()
        total = 0
        for m in run_re.finditer(txt):
            s = re.sub(r"[ \t]+", " ", m.group(0)).strip()
            if len(s) < 4 or noise_re.search(s):
                continue
            # Reject random binary decoded as rare isolated CJK by checking common punctuation/alnum or coherent CJK length
            good = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", s))
            if good / max(1, len(s)) < 0.6:
                continue
            if s in seen:
                continue
            seen.add(s)
            out.append(s)
            total += len(s)
            if total >= max_chars:
                break
        return out

    p0 = parse_phase(data)
    p1 = parse_phase(data[1:])
    best = p0 if sum(len(x) for x in p0) >= sum(len(x) for x in p1) else p1
    return "\n".join(best)[:max_chars]


def extract_document_text(path: Path, max_pdf_pages: int = 40) -> tuple:
    ext = path.suffix.lower()
    lp = docguard.win_long_path(path)
    try:
        if ext == ".docx":
            return extract_docx_text(lp), False
        elif ext == ".pptx":
            return extract_pptx_text(lp), False
        elif ext == ".xlsx":
            return extract_xlsx_text(lp), False
        elif ext == ".pdf":
            return extract_pdf_text(lp, max_pages=max_pdf_pages)
        elif ext in (".txt", ".md"):
            return extract_plain_text(lp), False
        elif ext in (".doc", ".xls", ".ppt", ".wps"):
            return extract_legacy_office_text(lp, ext), False
        else:
            return "", False
    except Exception:
        return "", False


def expand_query_synonyms(terms: list, cfg: dict) -> list:
    """Return extra synonym terms configured by the user (preserving original terms separately)."""
    raw_groups = cfg.get("search_synonyms", [])
    groups = []
    for line in raw_groups:
        items = [s.strip() for s in re.split(r"[,，=＝/\s]+", str(line)) if s.strip()]
        if len(items) >= 2:
            groups.append(items)

    extras = []
    seen = {t.lower() for t in terms}
    for t in terms:
        tl = t.lower()
        for grp in groups:
            grp_l = [g.lower() for g in grp]
            if tl in grp_l:
                for g in grp:
                    if g.lower() not in seen:
                        seen.add(g.lower())
                        extras.append(g)
    return extras[:8]


def build_centered_snippet(content: str, query: str, terms: list, max_len: int = 340) -> str:
    """Center the preview snippet around the first matched keyword so users immediately see the hit."""
    body = content or ""
    if body.startswith("文件名："):
        nl = body.find("\n")
        body = body[nl + 1 :].strip() if nl >= 0 else ""
    if not body:
        return (content or "")[:max_len]
    if len(body) <= max_len:
        return body

    body_l = body.lower()
    hit_pos = -1
    for needle in [query] + list(terms):
        nl = (needle or "").strip().lower()
        if len(nl) >= 2:
            idx = body_l.find(nl)
            if idx != -1:
                hit_pos = idx
                break

    if hit_pos == -1 or hit_pos < 110:
        return body[:max_len].rstrip() + "..."

    start = max(0, hit_pos - 110)
    end = min(len(body), start + max_len)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(body) else ""
    return prefix + body[start:end].strip() + suffix


def sanitize_for_tokenizer(text: str) -> str:
    """Strip lone UTF-16 surrogates, NUL bytes, and control chars that crash Rust tokenizers."""
    if not text:
        return ""
    cleaned = text.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore")
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", cleaned)
    return cleaned.strip()


def chunk_text(title_prefix: str, text: str, chunk_size: int = 450, overlap: int = 80, max_chunks: int = 18) -> list:
    title_prefix = sanitize_for_tokenizer(title_prefix)
    clean = re.sub(r"[ \t]+", " ", sanitize_for_tokenizer(text or ""))
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    if not clean:
        return [title_prefix]

    chunks = []
    step = max(100, chunk_size - overlap)
    pos = 0
    n = len(clean)
    while pos < n and len(chunks) < max_chunks:
        piece = clean[pos : pos + chunk_size].strip()
        if piece:
            if len(chunks) == 0:
                chunks.append(f"{title_prefix}\n{piece}"[: chunk_size + 160])
            else:
                chunks.append(piece[: chunk_size + 80])
        pos += step
    return chunks or [title_prefix]


def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            parent_dir TEXT NOT NULL,
            ext TEXT NOT NULL,
            size INTEGER NOT NULL,
            mtime REAL NOT NULL,
            is_scanned INTEGER DEFAULT 0,
            chunk_count INTEGER DEFAULT 0,
            indexed_at TEXT NOT NULL,
            source_type TEXT DEFAULT 't1_formal',
            source_label TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id INTEGER NOT NULL,
            chunk_idx INTEGER NOT NULL,
            content TEXT NOT NULL,
            embedding BLOB,
            FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_chunks_doc_id ON chunks(doc_id);

        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            chunk_id UNINDEXED,
            doc_id UNINDEXED,
            tokens,
            detail=column
        );
        """
    )
    # Smoothly migrate existing DBs that predate source_type / source_label
    cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
    if "source_type" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN source_type TEXT DEFAULT 't1_formal'")
    if "source_label" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN source_label TEXT DEFAULT ''")
    conn.commit()
    return conn


def remove_doc_from_db(conn: sqlite3.Connection, doc_id: int):
    conn.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))


def iter_index_files(cfg: dict) -> tuple:
    roots = cfg.get("index_roots", [])
    ai_dirs = cfg.get("ai_agent_dirs", [])
    allowed_exts = {e.lower() for e in cfg.get("allowed_extensions", [])}
    excluded_dirs = {d.lower() for d in cfg.get("excluded_dir_names", [])}
    excluded_paths = cfg.get("excluded_paths", [])
    excluded_path_norms = {
        docguard.normalize_dir_path(Path(p.strip()))
        for p in excluded_paths
        if p and str(p).strip()
    }
    max_mb = float(cfg.get("max_file_size_mb", 50))
    max_bytes = int(max_mb * 1024 * 1024)

    scan_specs = []
    for raw in roots:
        if raw and str(raw).strip():
            p = Path(str(raw).strip())
            scan_specs.append((p, "t1_formal", p.name or str(p)))
    for ent in ai_dirs:
        if isinstance(ent, dict):
            raw_p = str(ent.get("path", "")).strip()
            name = str(ent.get("name", "")).strip()
            if raw_p:
                p = Path(raw_p)
                scan_specs.append((p, "ai_agent", name or p.name or "AI助手"))

    found = []
    missing = []
    seen = set()
    for p, src_type, src_label in scan_specs:
        if not p.exists():
            missing.append(str(p))
            continue
        if docguard.is_excluded_path(p, excluded_path_norms):
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = [
                d
                for d in dirnames
                if not docguard.is_excluded_dir(d, excluded_dirs)
                and not docguard.is_excluded_path(Path(dirpath) / d, excluded_path_norms)
            ]
            for fn in filenames:
                if fn.startswith("~$") or fn.startswith("."):
                    continue
                fp = Path(dirpath) / fn
                if fp.suffix.lower() not in allowed_exts:
                    continue
                try:
                    st = os.stat(docguard.win_long_path(fp))
                except OSError:
                    continue
                if st.st_size == 0 or st.st_size > max_bytes:
                    continue
                try:
                    rp = str(fp.resolve())
                except OSError:
                    rp = str(fp)
                if rp not in seen:
                    seen.add(rp)
                    found.append((fp, st.st_size, st.st_mtime, src_type, src_label))
    return found, missing


class IntegratedSearchManager:
    """Lazy-loaded search engine + thread-safe background incremental indexer."""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self.lock = threading.Lock()
        self.conn = None
        self.embedder = None
        self.reranker = None
        self.chunk_ids = []
        self.chunk_doc_ids = []
        self.matrix = None
        self._vectors_loaded = False
        self._query_cache = {}
        self._opt_threads = min(8, max(4, (os.cpu_count() or 8) // 2))
        self._last_rerank_ts = 0.0
        self._rerank_idle_ttl = 600  # 10 min idle -> auto-unload ~800MB reranker model
        threading.Thread(target=self._idle_reaper_loop, daemon=True).start()

        # Background indexing state
        self._task_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._task = {
            "running": False,
            "phase": "idle",
            "total": 0,
            "processed": 0,
            "removed": 0,
            "skipped_unchanged": 0,
            "current_file": "",
            "speed": 0.0,
            "eta_sec": 0,
            "message": "",
            "error": "",
        }

    def _ensure_conn(self):
        if self.conn is None:
            self.conn = init_db(self.db_path)

    def _get_embedder(self, cfg: dict):
        if not HAS_FASTEMBED or not HAS_NUMPY:
            return None
        if self.embedder is None:
            model_name = cfg.get("embedding_model", "BAAI/bge-small-zh-v1.5")
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            print(f"[DocSearch] 正在加载本地 ONNX 中文语义模型: {model_name} (threads={self._opt_threads}) ...")
            self.embedder = TextEmbedding(
                model_name=model_name, cache_dir=str(MODELS_DIR), threads=self._opt_threads
            )
        return self.embedder

    @staticmethod
    def _trim_working_set():
        """Ask Windows to trim idle working-set pages after releasing large arrays/models."""
        if os.name == "nt":
            try:
                from ctypes import wintypes
                k32 = ctypes.windll.kernel32
                k32.GetCurrentProcess.restype = wintypes.HANDLE
                k32.SetProcessWorkingSetSize.argtypes = [wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t]
                k32.SetProcessWorkingSetSize.restype = wintypes.BOOL
                h = k32.GetCurrentProcess()
                k32.SetProcessWorkingSetSize(h, ctypes.c_size_t(-1), ctypes.c_size_t(-1))
            except Exception:
                pass

    def _idle_reaper_loop(self):
        while True:
            time.sleep(60)
            try:
                if (
                    self.reranker is not None
                    and self._last_rerank_ts > 0
                    and (time.time() - self._last_rerank_ts) >= self._rerank_idle_ttl
                ):
                    with self.lock:
                        if (
                            self.reranker is not None
                            and (time.time() - self._last_rerank_ts) >= self._rerank_idle_ttl
                        ):
                            self.reranker = None
                            gc.collect()
                            self._trim_working_set()
                            print("[DocSearch] AI 深度精排模型空闲超时，已自动释放常驻内存。")
            except Exception:
                pass

    def _get_reranker(self, cfg: dict):
        if not HAS_RERANKER:
            return None
        if self.reranker is None:
            model_name = cfg.get("reranker_model", "BAAI/bge-reranker-v2-m3-int8")
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            print(f"[DocSearch] 正在按需加载本地 AI 深度精排模型: {model_name} (threads={self._opt_threads}) ...")
            self.reranker = TextCrossEncoder(
                model_name=model_name, cache_dir=str(MODELS_DIR), threads=self._opt_threads
            )
        self._last_rerank_ts = time.time()
        return self.reranker

    def warmup_background(self):
        """Quietly pre-load compact float16 vector matrix & lightweight embedder (keep heavy reranker on-demand)."""
        def _worker():
            try:
                self.reload_vectors(load_model=True)
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def _dot_matrix(self, q_vec):
        """Chunked FP32 cosine similarity over compact float16 matrix (half RAM, zero precision loss)."""
        n = self.matrix.shape[0]
        sims = np.empty(n, dtype=np.float32)
        chunk = 32768
        for start in range(0, n, chunk):
            end = min(n, start + chunk)
            sims[start:end] = self.matrix[start:end].astype(np.float32) @ q_vec
        return sims

    def reload_vectors(self, load_model: bool = False):
        cfg = load_search_config()
        with self.lock:
            self._ensure_conn()
            self.chunk_ids = []
            self.chunk_doc_ids = []
            self.matrix = None
            self._vectors_loaded = True
            self._query_cache.clear()
            if not HAS_NUMPY:
                return
            total = self.conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL"
            ).fetchone()[0]
            if not total:
                return
            cur = self.conn.execute(
                "SELECT id, doc_id, embedding FROM chunks WHERE embedding IS NOT NULL"
            )
            mat = None
            idx = 0
            cids = [0] * total
            dids = [0] * total
            for cid, did, blob in cur:
                v = np.frombuffer(blob, dtype=np.float16).astype(np.float32)
                if mat is None:
                    mat = np.empty((total, v.shape[0]), dtype=np.float16)
                elif v.shape[0] != mat.shape[1]:
                    continue
                norm = np.linalg.norm(v)
                if norm > 0:
                    v = v / norm
                mat[idx] = v.astype(np.float16)
                cids[idx] = cid
                dids[idx] = did
                idx += 1
            if mat is not None and idx > 0:
                self.matrix = mat[:idx]
                self.chunk_ids = cids[:idx]
                self.chunk_doc_ids = dids[:idx]
            if load_model and HAS_FASTEMBED:
                self._get_embedder(cfg)
            gc.collect()
            self._trim_working_set()

    def get_status(self) -> dict:
        with self.lock:
            self._ensure_conn()
            docs = self.conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            chunks = self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            vecs = self.conn.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
            scanned = self.conn.execute("SELECT COUNT(*) FROM documents WHERE is_scanned = 1").fetchone()[0]
            legacy_empty = self.conn.execute(
                "SELECT COUNT(*) FROM documents WHERE ext IN ('.doc', '.xls', '.ppt', '.wps') AND chunk_count <= 1"
            ).fetchone()[0]
        with self._task_lock:
            task_copy = dict(self._task)
        return {
            "total_docs": docs,
            "total_chunks": chunks,
            "vectorized_chunks": vecs,
            "scanned_pdfs": scanned,
            "legacy_empty_count": legacy_empty,
            "semantic_ready": bool(HAS_FASTEMBED and HAS_NUMPY and vecs > 0),
            "has_numpy": HAS_NUMPY,
            "has_pypdf": HAS_PYPDF,
            "has_fastembed": HAS_FASTEMBED,
            "has_reranker": HAS_RERANKER,
            "db_path": str(self.db_path),
            "task": task_copy,
        }

    def search(
        self,
        query: str,
        mode: str = "hybrid",
        ext_filter: str = "",
        source_filter: str = "",
        use_rerank: bool = False,
        min_rerank: float = 25.0,
        top_k: int = 30,
    ) -> dict:
        t0 = time.time()
        q = (query or "").strip()
        if not q:
            return {"results": [], "elapsed_ms": 0, "mode_used": mode}

        min_rerank = max(0.0, min(95.0, float(min_rerank)))
        cache_key = (q, mode, ext_filter, source_filter, bool(use_rerank), round(min_rerank, 1), top_k)
        cached = self._query_cache.get(cache_key)
        if cached is not None:
            out_copy = dict(cached)
            out_copy["elapsed_ms"] = max(1, int((time.time() - t0) * 1000))
            return out_copy

        cfg = load_search_config()
        if not self._vectors_loaded:
            self.reload_vectors(load_model=False)

        terms = [t for t in re.split(r"\s+", q) if t]
        terms_lower = [t.lower() for t in terms]
        syn_terms = expand_query_synonyms(terms, cfg)
        all_highlight_terms = list(dict.fromkeys([q] + terms + syn_terms))
        q_lower = q.lower()

        want_semantic = mode in ("hybrid", "semantic") and HAS_FASTEMBED and HAS_NUMPY and self.matrix is not None
        embedder = self._get_embedder(cfg) if want_semantic else None
        use_semantic = bool(want_semantic and embedder is not None and self.matrix is not None)

        sem_scores = {}     # doc_id -> (rank, cos_sim, best_chunk_id)
        bm25_scores = {}    # doc_id -> (rank, best_chunk_id, is_strict_and)
        exact_boost = {}    # doc_id -> (boost_score, best_chunk_id_or_None, tags_list)

        # 1. Semantic vector search (with official BGE Chinese query instruction prefix)
        if use_semantic:
            model_name = str(cfg.get("embedding_model", "")).lower()
            embed_q = (
                f"为这个句子生成表示以用于检索相关文章：{q}"
                if ("bge" in model_name and "zh" in model_name)
                else q
            )
            q_vec = np.asarray(next(embedder.embed([embed_q])), dtype=np.float32)
            q_norm = np.linalg.norm(q_vec)
            if q_norm > 0:
                q_vec = q_vec / q_norm
            with self.lock:
                if self.matrix is not None and len(self.chunk_ids) == self.matrix.shape[0]:
                    sims = self._dot_matrix(q_vec)
                    cand_n = min(len(sims), max(120, top_k * 8))
                    top_idx = np.argpartition(-sims, cand_n - 1)[:cand_n]
                    top_idx = top_idx[np.argsort(-sims[top_idx])]
                    min_sim = 0.48 if mode == "semantic" else 0.54
                    for rank, idx in enumerate(top_idx, start=1):
                        sc = float(sims[idx])
                        if sc < min_sim:
                            break
                        did = self.chunk_doc_ids[idx]
                        cid = self.chunk_ids[idx]
                        if did not in sem_scores:
                            sem_scores[did] = (rank, sc, cid)

        # 2. Exact filename / path match + Two-stage FTS5 (Strict AND first, then relaxed OR)
        use_bm25 = mode in ("hybrid", "keyword") or not use_semantic
        if use_bm25:
            with self.lock:
                self._ensure_conn()

                # 2A. Direct filename & parent_dir exact substring match (Everything-grade precision)
                like_clauses = []
                like_params = []
                for t in terms:
                    like_clauses.append("(name LIKE ? OR parent_dir LIKE ?)")
                    like_params.extend([f"%{t}%", f"%{t}%"])
                sql_meta = f"SELECT id, name, parent_dir FROM documents WHERE {' AND '.join(like_clauses)} LIMIT ?"
                like_params.append(top_k * 4)
                for did, dname, pdir in self.conn.execute(sql_meta, like_params).fetchall():
                    nl = (dname or "").lower()
                    pl = (pdir or "").lower()
                    tags = []
                    boost = 0.0
                    if q_lower in nl:
                        boost += 1200.0
                        tags.append("文件名精确命中")
                    elif all(t in nl for t in terms_lower):
                        boost += 950.0
                        tags.append("文件名全词命中")
                    if q_lower in pl:
                        boost += 680.0
                        tags.append("目录路径命中")
                    elif all(t in pl for t in terms_lower) and not tags:
                        boost += 550.0
                        tags.append("路径全词命中")
                    if boost > 0:
                        c_row = self.conn.execute(
                            "SELECT id FROM chunks WHERE doc_id = ? ORDER BY chunk_idx ASC LIMIT 1", (did,)
                        ).fetchone()
                        exact_boost[did] = (boost, c_row[0] if c_row else None, tags)

                # 2B. FTS5 Strict AND query (all terms must appear in the same chunk)
                and_parts = []
                for t in terms:
                    t_toks = cjk_tokenize(t).split()
                    if t_toks:
                        # For CJK terms, require all bigrams so "项目管理" -> ("项目" AND "目管" AND "管理")
                        uniq_toks = list(dict.fromkeys(t_toks))[:8]
                        and_parts.append("(" + " AND ".join(f'"{tk}"' for tk in uniq_toks) + ")")

                if and_parts:
                    fts_and_expr = " AND ".join(and_parts)
                    try:
                        rows = self.conn.execute(
                            """
                            SELECT f.chunk_id, f.doc_id, bm25(chunks_fts) AS score, c.content
                            FROM chunks_fts f
                            JOIN chunks c ON c.id = f.chunk_id
                            WHERE chunks_fts MATCH ?
                            ORDER BY score ASC
                            LIMIT ?
                            """,
                            (fts_and_expr, top_k * 6),
                        ).fetchall()
                        for rank, (cid, did, _, c_content) in enumerate(rows, start=1):
                            if did not in bm25_scores:
                                bm25_scores[did] = (rank, cid, True)
                            cl = (c_content or "").lower()
                            content_boost = 0.0
                            content_tag = ""
                            if q_lower in cl:
                                content_boost = 780.0
                                content_tag = "正文精确命中"
                            elif all(t in cl for t in terms_lower):
                                content_boost = 520.0
                                content_tag = "正文全词命中"
                            if content_boost > 0:
                                prev = exact_boost.get(did)
                                if prev:
                                    p_boost, p_cid, p_tags = prev
                                    if content_tag not in p_tags:
                                        p_tags.append(content_tag)
                                        exact_boost[did] = (p_boost + content_boost * 0.4, cid, p_tags)
                                    else:
                                        # Mild frequency bonus (capped) so multi-chunk hits never outweigh filename exact matches
                                        exact_boost[did] = (min(p_boost + 25.0, 920.0 if p_boost < 1000.0 else p_boost + 25.0), p_cid or cid, p_tags)
                                else:
                                    exact_boost[did] = (content_boost, cid, [content_tag])
                    except sqlite3.OperationalError:
                        pass

                # 2C. Synonym expansion recall (gentler weight so original terms always rank first)
                if syn_terms:
                    syn_toks = list(dict.fromkeys(cjk_tokenize(" ".join(syn_terms)).split()))[:16]
                    if syn_toks:
                        fts_syn_expr = " OR ".join(f'"{tk}"' for tk in syn_toks)
                        try:
                            s_rows = self.conn.execute(
                                """
                                SELECT f.chunk_id, f.doc_id, bm25(chunks_fts) AS score, c.content
                                FROM chunks_fts f
                                JOIN chunks c ON c.id = f.chunk_id
                                WHERE chunks_fts MATCH ?
                                ORDER BY score ASC
                                LIMIT ?
                                """,
                                (fts_syn_expr, top_k * 3),
                            ).fetchall()
                            for rank, (cid, did, _, c_content) in enumerate(s_rows, start=1):
                                if did not in bm25_scores:
                                    bm25_scores[did] = (rank + 15, cid, False)
                                cl = (c_content or "").lower()
                                if any(st.lower() in cl for st in syn_terms) and did not in exact_boost:
                                    exact_boost[did] = (320.0, cid, ["同义词正文命中"])
                        except sqlite3.OperationalError:
                            pass

                # 2D. Relaxed OR fallback only if strict AND + exact found fewer than top_k * 2
                if len(bm25_scores) + len(exact_boost) < top_k * 2:
                    all_toks = list(dict.fromkeys(cjk_tokenize(q).split()))[:20]
                    if all_toks:
                        fts_or_expr = " OR ".join(f'"{tk}"' for tk in all_toks)
                        try:
                            rows = self.conn.execute(
                                """
                                SELECT chunk_id, doc_id, bm25(chunks_fts) AS score
                                FROM chunks_fts
                                WHERE chunks_fts MATCH ?
                                ORDER BY score ASC
                                LIMIT ?
                                """,
                                (fts_or_expr, top_k * 5),
                            ).fetchall()
                            for rank, (cid, did, _) in enumerate(rows, start=1):
                                if did not in bm25_scores:
                                    bm25_scores[did] = (rank + 40, cid, False)
                        except sqlite3.OperationalError:
                            pass

        # 3. Tiered RRF Fusion (Exact matches strictly lead; semantic + BM25 rank cleanly beneath)
        RRF_K = 60.0
        combined = {}
        all_dids = set(sem_scores.keys()) | set(bm25_scores.keys()) | set(exact_boost.keys())
        for did in all_dids:
            score = 0.0
            best_cid = None
            sem_sim = 0.0
            tags = []

            if did in exact_boost:
                eb, e_cid, e_tags = exact_boost[did]
                score += eb
                best_cid = e_cid
                tags.extend(e_tags)

            if did in bm25_scores:
                r, cid, is_and = bm25_scores[did]
                weight = 140.0 if is_and else 60.0
                score += weight / (RRF_K + r)
                if best_cid is None or mode == "keyword":
                    best_cid = cid

            if did in sem_scores:
                r, sc, cid = sem_scores[did]
                score += (120.0 * sc) / (RRF_K + r) + sc * 40.0
                sem_sim = sc
                if best_cid is None:
                    best_cid = cid

            combined[did] = (score, sem_sim, best_cid, tags)

        ranked_dids = sorted(combined.keys(), key=lambda d: combined[d][0], reverse=True)
        # Collect & deduplicate identical copies BEFORE reranking (T1_formal always wins over AI copies)
        fetch_cap = 12 if use_rerank else top_k
        scan_limit = max(fetch_cap * 3, 45)
        raw_candidates = []
        with self.lock:
            self._ensure_conn()
            for did in ranked_dids:
                if len(raw_candidates) >= scan_limit:
                    break
                doc = self.conn.execute(
                    "SELECT id, path, name, parent_dir, ext, size, mtime, is_scanned, source_type, source_label FROM documents WHERE id = ?",
                    (did,),
                ).fetchone()
                if not doc:
                    continue
                if ext_filter and doc[4] != ext_filter.lower():
                    continue
                if source_filter and (doc[8] or "t1_formal") != source_filter:
                    continue
                score, sem_sim, best_cid, tags = combined[did]
                if not use_rerank and not tags and (sem_sim or 0.0) < 0.56 and score < 2.2:
                    continue
                chunk_row = self.conn.execute(
                    "SELECT content FROM chunks WHERE id = ?", (best_cid,)
                ).fetchone()
                raw_snippet = chunk_row[0] if chunk_row else ""
                centered = build_centered_snippet(raw_snippet, q, terms + syn_terms, max_len=340)
                parent_leaf = Path(doc[3]).name if doc[3] else ""
                is_garbled = is_garbled_text(centered)
                if is_garbled:
                    centered = "[该 PDF 内部字体映射缺失，无法直接提取文字预览，请点击右上角「打开文件」查看原件]"
                    rr_input = f"{doc[2]}（目录：{parent_leaf}）"
                else:
                    rr_input = f"{doc[2]}（{parent_leaf}）\n{centered[:95]}"

                snip_fp = re.sub(r"\s+", "", centered)[:60]
                raw_candidates.append(
                    {
                        "doc_id": doc[0],
                        "path": doc[1],
                        "name": doc[2],
                        "parent_dir": doc[3],
                        "ext": doc[4],
                        "size": doc[5],
                        "mtime": datetime.datetime.fromtimestamp(doc[6]).strftime("%Y-%m-%d %H:%M"),
                        "is_scanned": bool(doc[7] or is_garbled),
                        "source_type": doc[8] or "t1_formal",
                        "source_label": doc[9] or "",
                        "score": round(score, 1),
                        "semantic_sim": round(sem_sim * 100, 1) if sem_sim else None,
                        "rerank_score": None,
                        "match_tags": list(tags),
                        "duplicates": [],
                        "snippet": centered,
                        "_rerank_text": rr_input,
                        "_snip_fp": snip_fp if (len(snip_fp) >= 30 and not is_garbled) else "",
                    }
                )

        # Merge identical copies (same filename + size, or same size + identical snippet)
        # Prefer T1_formal over ai_agent as the primary card
        deduped = []
        key_to_idx = {}
        merged_dup_count = 0

        def _is_better_primary(cand_new, cand_old):
            n_t1 = 1 if cand_new["source_type"] == "t1_formal" else 0
            o_t1 = 1 if cand_old["source_type"] == "t1_formal" else 0
            if n_t1 != o_t1:
                return n_t1 > o_t1
            return cand_new["score"] > cand_old["score"]

        for cand in raw_candidates:
            name_size_key = ("ns", cand["name"].lower(), cand["size"])
            snip_size_key = ("ss", cand["size"], cand["_snip_fp"]) if cand["_snip_fp"] else None
            hit_idx = key_to_idx.get(name_size_key)
            if hit_idx is None and snip_size_key is not None:
                hit_idx = key_to_idx.get(snip_size_key)

            if hit_idx is None:
                if len(deduped) >= fetch_cap:
                    continue
                new_idx = len(deduped)
                deduped.append(cand)
                key_to_idx[name_size_key] = new_idx
                if snip_size_key is not None:
                    key_to_idx[snip_size_key] = new_idx
            else:
                merged_dup_count += 1
                existing = deduped[hit_idx]
                if _is_better_primary(cand, existing):
                    # Swap: promote cand to primary and demote existing into duplicates
                    demoted = {
                        "path": existing["path"],
                        "name": existing["name"],
                        "source_type": existing["source_type"],
                        "source_label": existing["source_label"],
                    }
                    cand["duplicates"] = [demoted] + existing["duplicates"]
                    for t in existing["match_tags"]:
                        if t not in cand["match_tags"]:
                            cand["match_tags"].append(t)
                    cand["score"] = max(cand["score"], existing["score"])
                    deduped[hit_idx] = cand
                else:
                    existing["duplicates"].append(
                        {
                            "path": cand["path"],
                            "name": cand["name"],
                            "source_type": cand["source_type"],
                            "source_label": cand["source_label"],
                        }
                    )
                    for t in cand["match_tags"]:
                        if t not in existing["match_tags"]:
                            existing["match_tags"].append(t)

        candidates = deduped

        rerank_used = False
        filtered_low_count = 0
        if use_rerank and candidates and HAS_RERANKER:
            try:
                import math

                reranker = self._get_reranker(cfg)
                if reranker is not None:
                    rr_scores = list(reranker.rerank(q, [c["_rerank_text"] for c in candidates]))
                    self._last_rerank_ts = time.time()
                    kept = []
                    for cand, raw_sc in zip(candidates, rr_scores):
                        prob = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, float(raw_sc)))))
                        rr_pct = round(prob * 100.0, 1)
                        cand["rerank_score"] = rr_pct

                        has_exact = bool(cand["match_tags"])
                        if not has_exact and rr_pct < min_rerank:
                            filtered_low_count += 1
                            continue

                        base_exact = 900.0 if any("文件名" in t for t in cand["match_tags"]) else (
                            320.0 if any("精确" in t for t in cand["match_tags"]) else (
                                180.0 if has_exact else 0.0
                            )
                        )
                        t1_bonus = 12.0 if cand["source_type"] == "t1_formal" else 0.0
                        cand["score"] = round(base_exact + rr_pct * 5.0 + t1_bonus, 1)
                        kept.append(cand)

                    kept.sort(key=lambda c: c["score"], reverse=True)
                    candidates = kept
                    rerank_used = True
            except Exception as rr_err:
                print(f"[DocSearch 精排降级] {rr_err}")

        results = []
        for c in candidates[:top_k]:
            c.pop("_rerank_text", None)
            c.pop("_snip_fp", None)
            results.append(c)

        actual_mode = mode if (use_semantic or mode == "keyword") else "keyword_fallback"
        if rerank_used:
            actual_mode = f"{actual_mode}+rerank"
        resp = {
            "results": results,
            "highlight_terms": all_highlight_terms,
            "synonyms_used": syn_terms,
            "rerank_used": rerank_used,
            "min_rerank": min_rerank,
            "merged_dup_count": merged_dup_count,
            "filtered_low_count": filtered_low_count,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "mode_used": actual_mode,
        }
        if len(self._query_cache) >= 50:
            self._query_cache.clear()
        self._query_cache[cache_key] = resp
        return resp

    def start_index(self, bm25_only: bool = False, reextract_legacy: bool = False) -> dict:
        with self._task_lock:
            if self._task["running"]:
                return {"started": False, "message": "索引任务正在运行中"}
            self._stop_event.clear()
            self._task.update(
                {
                    "running": True,
                    "phase": "scanning",
                    "total": 0,
                    "processed": 0,
                    "removed": 0,
                    "skipped_unchanged": 0,
                    "current_file": "",
                    "speed": 0.0,
                    "eta_sec": 0,
                    "message": "正在扫描旧版 .doc/.xls/.ppt 文档..." if reextract_legacy else "正在扫描 T1 核心工作区文档...",
                    "error": "",
                }
            )
            self._thread = threading.Thread(
                target=self._run_index_worker, args=(bm25_only, reextract_legacy), daemon=True
            )
            self._thread.start()
        return {"started": True}

    def stop_index(self) -> dict:
        self._stop_event.set()
        with self._task_lock:
            if self._task["running"]:
                self._task["message"] = "正在安全保存当前进度并暂停..."
        return {"stopping": True}

    def _update_task(self, **kwargs):
        with self._task_lock:
            self._task.update(kwargs)

    def _run_index_worker(self, bm25_only: bool, reextract_legacy: bool = False):
        conn = None
        try:
            cfg = load_search_config()
            with self.lock:
                self._ensure_conn()
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
            conn.execute("PRAGMA busy_timeout=30000;")
            conn.execute("PRAGMA synchronous=NORMAL;")

            files, _ = iter_index_files(cfg)
            existing = {}
            for row in conn.execute("SELECT id, path, size, mtime, source_type, source_label, chunk_count FROM documents"):
                existing[row[1]] = (row[0], row[2], row[3], row[4], row[5], row[6])

            current_paths = {str(fp) for fp, _, _, _, _ in files}
            removed_count = 0
            for old_path, (old_id, _, _, _, _, _) in list(existing.items()):
                if old_path not in current_paths:
                    remove_doc_from_db(conn, old_id)
                    removed_count += 1
            if removed_count:
                conn.commit()

            legacy_exts = {".doc", ".xls", ".ppt", ".wps"}
            to_process = []
            for fp, sz, mt, src_type, src_label in files:
                sp = str(fp)
                if sp in existing:
                    old_id, old_sz, old_mt, old_st, old_sl, old_cc = existing[sp]
                    need_legacy_backfill = reextract_legacy and (fp.suffix.lower() in legacy_exts) and (old_cc <= 1)
                    if not need_legacy_backfill and old_sz == sz and abs(old_mt - mt) < 1.0:
                        if old_st != src_type or old_sl != src_label:
                            conn.execute(
                                "UPDATE documents SET source_type = ?, source_label = ? WHERE id = ?",
                                (src_type, src_label, old_id),
                            )
                        continue
                elif reextract_legacy and fp.suffix.lower() not in legacy_exts:
                    continue
                to_process.append((fp, sz, mt, src_type, src_label))
            conn.commit()

            skipped_unchanged = len(files) - len(to_process)
            self._update_task(
                phase="indexing",
                total=len(to_process),
                processed=0,
                removed=removed_count,
                skipped_unchanged=skipped_unchanged,
                message=f"发现 {len(files)} 份文档，需增量处理 {len(to_process)} 份（清理失效 {removed_count} 份）",
            )

            embedder = None
            if not bm25_only and HAS_FASTEMBED and HAS_NUMPY:
                self._update_task(message="正在加载本地中文语义模型...")
                embedder = self._get_embedder(cfg)

            chunk_size = int(cfg.get("chunk_size", 450))
            chunk_overlap = int(cfg.get("chunk_overlap", 80))
            max_chunks = int(cfg.get("max_chunks_per_doc", 18))
            max_pdf_pages = int(cfg.get("max_pdf_pages", 40))

            start_ts = time.time()
            processed = 0

            for fp, sz, mt, src_type, src_label in to_process:
                if self._stop_event.is_set():
                    conn.commit()
                    self._update_task(
                        running=False,
                        phase="stopped",
                        message=f"已安全暂停（本次已完成 {processed}/{len(to_process)} 份，进度已保存，下次可断点续建）",
                    )
                    self.reload_vectors(load_model=False)
                    return

                sp = str(fp)
                if sp in existing:
                    remove_doc_from_db(conn, existing[sp][0])

                raw_text, is_scanned = extract_document_text(fp, max_pdf_pages=max_pdf_pages)
                title_prefix = f"文件名：{fp.name}｜目录：{fp.parent.name}"
                chunks = chunk_text(
                    title_prefix, raw_text, chunk_size=chunk_size, overlap=chunk_overlap, max_chunks=max_chunks
                )

                vectors = [None] * len(chunks)
                if embedder is not None and chunks:
                    try:
                        vecs = list(embedder.embed(chunks))
                        vectors = [np.asarray(v, dtype=np.float16).tobytes() for v in vecs]
                    except Exception as emb_err:
                        print(f"[DocSearch 向量跳过] {fp.name}: {emb_err}")
                        vectors = [None] * len(chunks)

                now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                cur = conn.execute(
                    """
                    INSERT INTO documents (path, name, parent_dir, ext, size, mtime, is_scanned, chunk_count, indexed_at, source_type, source_label)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sp, fp.name, str(fp.parent), fp.suffix.lower(), sz, mt, 1 if is_scanned else 0, len(chunks), now_str, src_type, src_label),
                )
                doc_id = cur.lastrowid

                for c_idx, (c_text, c_vec) in enumerate(zip(chunks, vectors)):
                    c_cur = conn.execute(
                        "INSERT INTO chunks (doc_id, chunk_idx, content, embedding) VALUES (?, ?, ?, ?)",
                        (doc_id, c_idx, c_text, c_vec),
                    )
                    chunk_id = c_cur.lastrowid
                    fts_tokens = cjk_tokenize(f"{fp.name} {c_text}" if c_idx == 0 else c_text)
                    conn.execute(
                        "INSERT INTO chunks_fts (chunk_id, doc_id, tokens) VALUES (?, ?, ?)",
                        (chunk_id, doc_id, fts_tokens),
                    )

                processed += 1
                if processed % 15 == 0 or processed == len(to_process):
                    conn.commit()
                    elapsed = max(0.1, time.time() - start_ts)
                    speed = processed / elapsed
                    eta = int((len(to_process) - processed) / max(0.01, speed))
                    self._update_task(
                        processed=processed,
                        current_file=fp.name,
                        speed=round(speed, 1),
                        eta_sec=eta,
                        message=f"正在索引：{processed}/{len(to_process)} 份（{speed:.1f} 份/秒，预计剩余 {eta} 秒）",
                    )

            # Backfill embeddings if semantic model is available
            if embedder is not None and not self._stop_event.is_set():
                missing_vecs = conn.execute(
                    "SELECT id, content FROM chunks WHERE embedding IS NULL"
                ).fetchall()
                if missing_vecs:
                    self._update_task(
                        phase="vectorizing",
                        total=len(missing_vecs),
                        processed=0,
                        message=f"正在为 {len(missing_vecs)} 个文本块补齐语义向量...",
                    )
                    batch_size = 64
                    for i in range(0, len(missing_vecs), batch_size):
                        if self._stop_event.is_set():
                            conn.commit()
                            self._update_task(
                                running=False,
                                phase="stopped",
                                message=f"向量补齐已安全暂停（已完成 {i}/{len(missing_vecs)}）",
                            )
                            self.reload_vectors(load_model=False)
                            return
                        batch = missing_vecs[i : i + batch_size]
                        clean_batch = [sanitize_for_tokenizer(r[1]) or "空文档" for r in batch]
                        try:
                            vecs = list(embedder.embed(clean_batch))
                            for (cid, _), v in zip(batch, vecs):
                                conn.execute(
                                    "UPDATE chunks SET embedding = ? WHERE id = ?",
                                    (np.asarray(v, dtype=np.float16).tobytes(), cid),
                                )
                        except Exception:
                            # Fallback to per-item embedding so one bad chunk never halts the batch
                            for (cid, _), txt in zip(batch, clean_batch):
                                try:
                                    v = next(embedder.embed([txt]))
                                    conn.execute(
                                        "UPDATE chunks SET embedding = ? WHERE id = ?",
                                        (np.asarray(v, dtype=np.float16).tobytes(), cid),
                                    )
                                except Exception:
                                    continue
                        conn.commit()
                        done_n = min(i + batch_size, len(missing_vecs))
                        self._update_task(
                            processed=done_n,
                            message=f"正在补齐语义向量：{done_n}/{len(missing_vecs)}",
                        )

            conn.commit()
            self.reload_vectors(load_model=False)
            self._update_task(
                running=False,
                phase="done",
                current_file="",
                eta_sec=0,
                message=f"索引更新完成：新增/更新 {processed} 份，清理失效 {removed_count} 份，未变化跳过 {skipped_unchanged} 份。",
            )
        except Exception as e:
            self._update_task(
                running=False,
                phase="error",
                error=str(e),
                message=f"建库出错：{e}",
            )
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


    def recommend_t3_directories(self, t3_orphans: list, top_k: int = 3) -> dict:
        """
        Recommend best T1 destination folders for T3 orphans using DocSearch's
        content index (semantic vectors if available, else FTS5 full-text BM25).
        Uses kNN similar-document directory voting with strict confidence threshold.
        """
        st = self.get_status()
        if st["total_docs"] == 0:
            return {"engine": "fallback_filename", "recommendations": []}

        cfg = load_search_config()
        if not self._vectors_loaded:
            self.reload_vectors(load_model=False)

        use_semantic = bool(HAS_FASTEMBED and HAS_NUMPY and self.matrix is not None and st["vectorized_chunks"] > 0)
        embedder = self._get_embedder(cfg) if use_semantic else None
        use_semantic = bool(use_semantic and embedder is not None and self.matrix is not None)

        # Cache doc metadata (doc_id -> (name, parent_dir))
        doc_meta = {}
        with self.lock:
            self._ensure_conn()
            for did, name, pdir in self.conn.execute("SELECT id, name, parent_dir FROM documents"):
                doc_meta[did] = (name, pdir)

        results = []
        # Pre-extract short content snippets for all T3 orphans
        query_texts = []
        for o in t3_orphans:
            fp = Path(o.get("path", ""))
            raw_txt, _ = extract_document_text(fp, max_pdf_pages=2)
            clean_txt = re.sub(r"\s+", " ", raw_txt or "").strip()[:360]
            q_text = f"{fp.stem} {clean_txt}".strip()
            query_texts.append((o, fp, q_text))

        # Batch embed if semantic mode is ready (much faster than 1-by-1)
        q_vecs = None
        if use_semantic and query_texts:
            q_vecs = [np.asarray(v, dtype=np.float32) for v in embedder.embed([qt for _, _, qt in query_texts])]

        for idx, (o, fp, q_text) in enumerate(query_texts):
            dir_votes = {}  # parent_dir -> {"score": float, "refs": list[(sim_or_rank, name)]}

            if use_semantic and q_vecs is not None:
                qv = q_vecs[idx]
                qn = np.linalg.norm(qv)
                if qn > 0:
                    qv = qv / qn
                with self.lock:
                    if self.matrix is not None and len(self.chunk_ids) == self.matrix.shape[0]:
                        sims = self._dot_matrix(qv)
                        cand_n = min(len(sims), 45)
                        top_i = np.argpartition(-sims, cand_n - 1)[:cand_n]
                        top_i = top_i[np.argsort(-sims[top_i])]
                        seen_dids = set()
                        for ci in top_i:
                            sc = float(sims[ci])
                            if sc < 0.56:
                                break
                            did = self.chunk_doc_ids[ci]
                            if did in seen_dids or did not in doc_meta:
                                continue
                            seen_dids.add(did)
                            dname, pdir = doc_meta[did]
                            entry = dir_votes.setdefault(pdir, {"score": 0.0, "refs": []})
                            entry["score"] += sc * 100.0
                            entry["refs"].append((round(sc * 100, 1), dname))
                            if len(seen_dids) >= 12:
                                break
            else:
                # Full-text BM25 kNN directory voting using filename + content tokens
                q_tokens = [
                    t for t in cjk_tokenize(q_text).split()
                    if t not in docguard.T3_ADOPT_STOPWORDS and len(t) >= 2
                ]
                # Deduplicate preserving order, prioritize filename tokens first
                dedup_tokens = list(dict.fromkeys(q_tokens))[:18]
                if dedup_tokens:
                    fts_expr = " OR ".join(f'"{t}"' for t in dedup_tokens)
                    with self.lock:
                        try:
                            rows = self.conn.execute(
                                """
                                SELECT c.doc_id, bm25(chunks_fts) AS score, c.content
                                FROM chunks_fts
                                JOIN chunks c ON c.id = chunks_fts.chunk_id
                                WHERE chunks_fts MATCH ?
                                ORDER BY score ASC
                                LIMIT 45
                                """,
                                (fts_expr,),
                            ).fetchall()
                        except sqlite3.OperationalError:
                            rows = []
                    seen_dids = set()
                    min_hits = 2 if len(dedup_tokens) >= 3 else 1
                    for rank, (did, bm25_val, c_content) in enumerate(rows, start=1):
                        if did in seen_dids or did not in doc_meta:
                            continue
                        dname, pdir = doc_meta[did]
                        hay = f"{dname} {c_content or ''}".lower()
                        hit_cnt = sum(1 for tk in dedup_tokens if tk.lower() in hay)
                        if hit_cnt < min_hits:
                            continue
                        seen_dids.add(did)
                        vote = max(1.0, (hit_cnt * 3.0 + abs(float(bm25_val))) * (1.0 / (1.0 + 0.12 * rank)))
                        entry = dir_votes.setdefault(pdir, {"score": 0.0, "refs": []})
                        entry["score"] += vote
                        entry["refs"].append((hit_cnt, dname))
                        if len(seen_dids) >= 12:
                            break

            ranked_dirs = sorted(
                dir_votes.items(),
                key=lambda kv: (kv[1]["score"] * (1.0 + 0.15 * min(len(kv[1]["refs"]), 4)), len(kv[1]["refs"])),
                reverse=True,
            )

            suggestions = []
            for pdir, info in ranked_dirs[:top_k]:
                ref_names = [name for _, name in info["refs"][:2]]
                top_val = info["refs"][0][0]
                if use_semantic:
                    reason = f"该目录有 {len(info['refs'])} 份语义相似文档（如《{ref_names[0]}》，相关度 {top_val}%）"
                else:
                    reason = f"该目录有 {len(info['refs'])} 份正文相似文档（如《{ref_names[0]}》）"
                suggestions.append(
                    {
                        "dir": pdir,
                        "score": round(info["score"], 1),
                        "matched": ref_names,
                        "reason": reason,
                    }
                )

            results.append(
                {
                    "path": o.get("path", ""),
                    "filename": fp.name,
                    "size": o.get("size", 0),
                    "mtime": o.get("mtime", "-"),
                    "suggestions": suggestions,
                    "recommended_dir": suggestions[0]["dir"] if suggestions else "",
                }
            )

        return {
            "engine": "semantic_knn" if use_semantic else "fulltext_knn",
            "recommendations": results,
        }


    def get_excerpts_map(self, max_chars: int = 220) -> dict:
        """
        Batch-read first chunk text for all indexed documents from docsearch.db
        so ObsidianSync reuses already-parsed content in milliseconds without re-reading disk.
        Returns {norm_path: clean_excerpt}.
        """
        out = {}
        with self.lock:
            self._ensure_conn()
            rows = self.conn.execute(
                """
                SELECT d.path, c.content
                FROM documents d
                JOIN chunks c ON c.doc_id = d.id AND c.chunk_idx = 0
                """
            ).fetchall()
        for raw_p, content in rows:
            if not content:
                continue
            body = content
            if body.startswith("文件名："):
                parts = body.split("\n", 1)
                body = parts[1] if len(parts) > 1 else ""
            clean = re.sub(r"\s+", " ", body).strip()
            if not clean or is_garbled_text(clean):
                continue
            if len(clean) > max_chars:
                clean = clean[:max_chars].rstrip() + "..."
            out[docguard.normalize_dir_path(Path(raw_p))] = clean
        return out

    def match_agent_group_to_t1_cards(
        self,
        group_text: str,
        t1_root_to_cards: list,
        top_k: int = 2,
    ) -> list:
        """
        Given an AI Agent document/folder's text snippet, query docsearch.db (T1_formal docs)
        to find the most semantically/content-related T1 Obsidian project cards for auto-linking.
        t1_root_to_cards: list of (norm_proj_dir, wiki_link, proj_name).
        """
        if not group_text or not t1_root_to_cards:
            return []
        st = self.get_status()
        if st["total_docs"] == 0:
            return []

        res = self.search(group_text[:280], mode="hybrid", source_filter="t1_formal", top_k=12)
        hits = res.get("results", [])
        if not hits:
            return []

        card_votes = {}
        for rank, h in enumerate(hits, start=1):
            sem = h.get("semantic_sim")
            if sem is not None and sem < 55.0:
                continue
            hp_norm = docguard.normalize_dir_path(Path(h["parent_dir"]))
            matched_card = None
            for proj_norm, wiki_link, proj_name in t1_root_to_cards:
                if hp_norm == proj_norm or hp_norm.startswith(proj_norm + os.sep):
                    matched_card = (wiki_link, proj_name)
                    break
            if not matched_card:
                continue
            wiki_link, proj_name = matched_card
            vote = (sem if sem is not None else max(15.0, 60.0 - rank * 4.0))
            ent = card_votes.setdefault(wiki_link, {"score": 0.0, "proj_name": proj_name, "ref": h["name"]})
            ent["score"] += vote

        ranked = sorted(card_votes.items(), key=lambda kv: kv[1]["score"], reverse=True)
        return [
            {"wiki_link": wk, "proj_name": info["proj_name"], "ref": info["ref"]}
            for wk, info in ranked[:top_k]
        ]


_MANAGER_SINGLETON = None


def get_search_manager() -> IntegratedSearchManager:
    global _MANAGER_SINGLETON
    if _MANAGER_SINGLETON is None:
        _MANAGER_SINGLETON = IntegratedSearchManager()
    return _MANAGER_SINGLETON
