#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DocGuard v1.0 - 本地可视化控制台 Web 后端（零第三方依赖）
仅监听 127.0.0.1，为前端提供配置管理、文件夹选择、只读体检、筛选移动、操作台账与一键还原接口。
"""

import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import docguard
import docguard_chat_archive
import docguard_extract
import docguard_obsidian
import docguard_sysclean
import docsearch_engine

SCRIPT_DIR = Path(__file__).resolve().parent
WEB_DIR = SCRIPT_DIR / "web"

DEFAULT_PORT = 8765


def find_available_port(start_port: int = DEFAULT_PORT, max_tries: int = 30) -> int:
    for port in range(start_port, start_port + max_tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def check_paths_status(cfg: dict) -> dict:
    status = {}
    tiers = cfg.get("tiers", {})
    for key in ("T1_core", "T2_sync", "T3_cache"):
        for raw in tiers.get(key, []):
            if raw and raw not in status:
                status[raw] = Path(raw).exists()
    for raw in cfg.get("excluded_paths", []):
        if raw and raw not in status:
            status[raw] = Path(raw).exists()
    q_root = cfg.get("quarantine_root", "")
    if q_root:
        status[q_root] = Path(q_root).exists()
    obs_vault = (cfg.get("obsidian") or {}).get("vault_path", "")
    if obs_vault:
        status[obs_vault] = Path(obs_vault).exists()
    for ent in cfg.get("ai_agent_dirs", []):
        if isinstance(ent, dict):
            rp = str(ent.get("path", "")).strip()
            if rp and rp not in status:
                status[rp] = Path(rp).exists()
    return status


def sanitize_config(raw: dict) -> dict:
    base = docguard.load_config() if docguard.DEFAULT_CONFIG_PATH.exists() else {}

    def clean_str_list(val, normalize_ext_flag: bool = False):
        if not isinstance(val, list):
            return []
        out = []
        seen = set()
        for item in val:
            s = str(item).strip()
            if not s:
                continue
            if normalize_ext_flag:
                if not s.startswith("."):
                    s = "." + s
                s = s.lower()
            key = s.lower() if normalize_ext_flag else s
            if key not in seen:
                seen.add(key)
                out.append(s)
        return out

    tiers_in = raw.get("tiers", {})
    tiers_out = {
        "T1_core": clean_str_list(tiers_in.get("T1_core", base.get("tiers", {}).get("T1_core", []))),
        "T2_sync": clean_str_list(tiers_in.get("T2_sync", base.get("tiers", {}).get("T2_sync", []))),
        "T3_cache": clean_str_list(tiers_in.get("T3_cache", base.get("tiers", {}).get("T3_cache", []))),
    }

    exts = clean_str_list(
        raw.get("allowed_extensions", base.get("allowed_extensions", [])),
        normalize_ext_flag=True,
    )
    if not exts:
        raise ValueError("扩展名白名单不能为空，请至少保留一种文档类型。")

    quarantine_root = str(raw.get("quarantine_root", base.get("quarantine_root", r"D:\_安全隔离待删区"))).strip()
    if not quarantine_root:
        raise ValueError("安全隔离区根目录不能为空。")

    archive_folder = str(raw.get("archive_folder_name", base.get("archive_folder_name", "_历史版本归档"))).strip()
    annotated_sub = str(raw.get("annotated_subfolder_name", base.get("annotated_subfolder_name", "批注记录"))).strip()
    if not archive_folder or not annotated_sub:
        raise ValueError("归档子目录与批注子目录名称不能为空。")

    base_obs = docguard_obsidian.get_obsidian_config(base)
    raw_obs = raw.get("obsidian") if isinstance(raw.get("obsidian"), dict) else {}
    obs_out = {
        "enabled": bool(raw_obs.get("enabled", base_obs["enabled"])),
        "vault_path": str(raw_obs.get("vault_path", base_obs["vault_path"])).strip(),
        "assets_subfolder": str(raw_obs.get("assets_subfolder", base_obs["assets_subfolder"])).strip() or "03_Assets_Index",
        "agent_subfolder": str(raw_obs.get("agent_subfolder", base_obs["agent_subfolder"])).strip() or "04_AI_Agent_Memory",
        "auto_sync_after_apply": bool(raw_obs.get("auto_sync_after_apply", base_obs["auto_sync_after_apply"])),
        "include_excerpts": bool(raw_obs.get("include_excerpts", base_obs["include_excerpts"])),
        "excerpt_max_chars": max(80, min(600, int(raw_obs.get("excerpt_max_chars", base_obs["excerpt_max_chars"]) or 220))),
        "auto_link_agents": bool(raw_obs.get("auto_link_agents", base_obs["auto_link_agents"])),
        "schedule_interval_min": max(0, min(1440, int(raw_obs.get("schedule_interval_min", base_obs["schedule_interval_min"]) or 0))),
        "max_files_per_card": max(10, min(500, int(raw_obs.get("max_files_per_card", base_obs["max_files_per_card"]) or 80))),
    }

    raw_agents = raw.get("ai_agent_dirs", base.get("ai_agent_dirs", []))
    agents_out = []
    seen_agent_paths = set()
    if isinstance(raw_agents, list):
        for ent in raw_agents:
            if not isinstance(ent, dict):
                continue
            ap = str(ent.get("path", "")).strip()
            an = str(ent.get("name", "")).strip() or (Path(ap).name if ap else "")
            if ap and ap.lower() not in seen_agent_paths:
                seen_agent_paths.add(ap.lower())
                agents_out.append({"name": an or "AI助手", "path": ap})

    base_lx = docguard_extract.get_langextract_config(base)
    raw_lx = raw.get("langextract") if isinstance(raw.get("langextract"), dict) else {}
    lx_out = {
        "model_id": str(raw_lx.get("model_id", base_lx["model_id"])).strip() or "gemini-2.5-flash",
        "api_key": str(raw_lx.get("api_key", base_lx["api_key"])).strip(),
        "model_url": str(raw_lx.get("model_url", base_lx["model_url"])).strip(),
        "max_input_chars": max(2000, min(50000, int(raw_lx.get("max_input_chars", base_lx["max_input_chars"]) or 12000))),
    }

    base_ca = docguard_chat_archive.get_chat_archive_config(base)
    raw_ca = raw.get("chat_archive") if isinstance(raw.get("chat_archive"), dict) else {}
    ca_out = {
        "enabled": bool(raw_ca.get("enabled", base_ca["enabled"])),
        "archive_dir": str(raw_ca.get("archive_dir", base_ca["archive_dir"])).strip(),
        "schedule_interval_min": max(0, min(1440, int(raw_ca.get("schedule_interval_min", base_ca["schedule_interval_min"]) or 0))),
        "enable_antigravity": bool(raw_ca.get("enable_antigravity", base_ca["enable_antigravity"])),
        "enable_workbuddy": bool(raw_ca.get("enable_workbuddy", base_ca["enable_workbuddy"])),
        "enable_kimi": bool(raw_ca.get("enable_kimi", base_ca["enable_kimi"])),
        "enable_codex": bool(raw_ca.get("enable_codex", base_ca["enable_codex"])),
        "skip_background_automations": bool(raw_ca.get("skip_background_automations", base_ca["skip_background_automations"])),
        "max_chars_per_turn": max(2000, min(50000, int(raw_ca.get("max_chars_per_turn", base_ca["max_chars_per_turn"]) or 12000))),
        "auto_link_projects": bool(raw_ca.get("auto_link_projects", base_ca["auto_link_projects"])),
    }

    return {
        "enable_version_archive": bool(raw.get("enable_version_archive", True)),
        "enable_authority_dedup": bool(raw.get("enable_authority_dedup", True)),
        "keep_latest_docx_and_pdf_together": bool(raw.get("keep_latest_docx_and_pdf_together", True)),
        "tiers": tiers_out,
        "quarantine_root": quarantine_root,
        "archive_folder_name": archive_folder,
        "annotated_subfolder_name": annotated_sub,
        "obsidian": obs_out,
        "langextract": lx_out,
        "chat_archive": ca_out,
        "search_synonyms": clean_str_list(raw.get("search_synonyms", base.get("search_synonyms", []))),
        "reranker_model": str(raw.get("reranker_model", base.get("reranker_model", "BAAI/bge-reranker-v2-m3-int8"))).strip() or "BAAI/bge-reranker-v2-m3-int8",
        "ai_agent_dirs": agents_out,
        "allowed_extensions": exts,
        "excluded_paths": clean_str_list(raw.get("excluded_paths", base.get("excluded_paths", []))),
        "excluded_dir_names": clean_str_list(raw.get("excluded_dir_names", base.get("excluded_dir_names", []))),
        "final_keywords": clean_str_list(raw.get("final_keywords", base.get("final_keywords", []))),
        "annotated_keywords": clean_str_list(raw.get("annotated_keywords", base.get("annotated_keywords", []))),
        "draft_noise_tokens": clean_str_list(raw.get("draft_noise_tokens", base.get("draft_noise_tokens", []))),
    }


def load_latest_plan():
    if not docguard.PLAN_PATH.exists():
        return None
    try:
        with open(docguard.PLAN_PATH, "r", encoding="utf-8") as f:
            plan = json.load(f)
        for it in plan.get("items", []):
            if "ext" not in it:
                it["ext"] = docguard.normalize_ext(Path(it["source"]))
            if "filename" not in it:
                it["filename"] = Path(it["source"]).name
        warnings = plan.get("t1_internal_warnings", [])
        needs_enrich = "t1_folder_pairs" not in plan or (
            warnings and "files" not in warnings[0]
        )
        if needs_enrich:
            cfg = docguard.load_config()
            enriched_w, folder_pairs = docguard.enrich_t1_duplicates(warnings, cfg)
            plan["t1_internal_warnings"] = enriched_w
            plan["t1_folder_pairs"] = folder_pairs
        return plan
    except Exception:
        return None


def list_history_manifests() -> list:
    if not docguard.LOGS_DIR.exists():
        return []
    manifests = sorted(
        docguard.LOGS_DIR.glob("undo_manifest_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    result = []
    for mp in manifests:
        try:
            with open(mp, "r", encoding="utf-8") as f:
                data = json.load(f)
            records = data.get("records", [])
            restorable = sum(1 for r in records if Path(r["target"]).exists() and not Path(r["source"]).exists())
            total_size = sum(int(r.get("size", 0)) for r in records)
            raw_ts = data.get("created_at", "")
            display_time = raw_ts
            if len(raw_ts) == 15 and "_" in raw_ts:
                display_time = (
                    f"{raw_ts[0:4]}-{raw_ts[4:6]}-{raw_ts[6:8]} "
                    f"{raw_ts[9:11]}:{raw_ts[11:13]}:{raw_ts[13:15]}"
                )
            result.append(
                {
                    "manifest_name": mp.name,
                    "created_at": display_time,
                    "count": len(records),
                    "restorable_count": restorable,
                    "total_size": total_size,
                    "records": records,
                }
            )
        except Exception:
            continue
    return result


def pick_folder_dialog(initial_dir: str = "") -> str:
    """Open native Windows folder picker in a short-lived subprocess for thread safety."""
    code = (
        "import json, sys, tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "root.attributes('-topmost', True)\n"
        "init = json.loads(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] else None\n"
        "folder = filedialog.askdirectory(title='请选择文件夹', initialdir=init or None)\n"
        "root.destroy()\n"
        "print(json.dumps(folder or '', ensure_ascii=True))\n"
    )
    init_arg = initial_dir if (initial_dir and Path(initial_dir).exists()) else ""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-c", code, json.dumps(init_arg, ensure_ascii=True)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=180,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "无法打开系统文件夹选择窗口")
    raw_out = proc.stdout.strip()
    if not raw_out:
        return ""
    selected = json.loads(raw_out.splitlines()[-1])
    if selected:
        selected = str(Path(selected))
    return selected


def pick_file_dialog(initial_dir: str = "") -> str:
    """Open native Windows file picker for selecting executable/script to add to startup."""
    code = (
        "import json, sys, tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "root.attributes('-topmost', True)\n"
        "init = json.loads(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] else None\n"
        "fp = filedialog.askopenfilename(\n"
        "    title='选择要设为开机自启的程序或脚本',\n"
        "    initialdir=init or None,\n"
        "    filetypes=[('可执行程序与脚本', '*.exe;*.bat;*.cmd;*.pyw;*.lnk'), ('所有文件', '*.*')],\n"
        ")\n"
        "root.destroy()\n"
        "print(json.dumps(fp or '', ensure_ascii=True))\n"
    )
    init_arg = initial_dir if (initial_dir and Path(initial_dir).exists()) else ""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-c", code, json.dumps(init_arg, ensure_ascii=True)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=180,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "无法打开系统文件选择窗口")
    raw_out = proc.stdout.strip()
    if not raw_out:
        return ""
    selected = json.loads(raw_out.splitlines()[-1])
    if selected:
        selected = str(Path(selected))
    return selected


def reveal_in_explorer(raw_path: str) -> None:
    p = Path(raw_path)
    if not p.exists():
        if p.parent.exists():
            os.startfile(str(p.parent))
            return
        raise FileNotFoundError(f"路径不存在: {raw_path}")

    resolved = str(p.resolve())
    if p.is_dir():
        os.startfile(resolved)
        return

    # Use native Windows Shell API SHOpenFolderAndSelectItems so paths containing
    # spaces, commas, parentheses, or CJK characters open and select accurately.
    try:
        import ctypes
        from ctypes import wintypes

        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32

        ole32.CoInitialize(None)
        try:
            shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
            shell32.ILCreateFromPathW.restype = ctypes.c_void_p
            shell32.SHOpenFolderAndSelectItems.argtypes = [
                ctypes.c_void_p,
                wintypes.UINT,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
            shell32.ILFree.argtypes = [ctypes.c_void_p]
            shell32.ILFree.restype = None

            pidl = shell32.ILCreateFromPathW(resolved)
            if pidl:
                try:
                    hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                    if hr == 0:
                        return
                finally:
                    shell32.ILFree(pidl)
        finally:
            ole32.CoUninitialize()
    except Exception:
        pass

    # Fallback: keep quotes strictly around the path (not wrapping /select,)
    subprocess.Popen(f'explorer /select,"{resolved}"')


class DocGuardHandler(BaseHTTPRequestHandler):
    server_version = "DocGuardWeb/1.0"

    def log_message(self, format, *args):
        # Keep console output clean
        pass

    def _send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_static(self, req_path: str):
        rel = "index.html" if req_path in ("/", "") else req_path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            self.send_error(404, "Not Found")
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/config":
                cfg = docguard.load_config()
                self._send_json(
                    {
                        "ok": True,
                        "config": cfg,
                        "path_status": check_paths_status(cfg),
                        "config_path": str(docguard.DEFAULT_CONFIG_PATH),
                    }
                )
            elif path == "/api/plan":
                self._send_json({"ok": True, "plan": load_latest_plan()})
            elif path == "/api/history":
                self._send_json({"ok": True, "history": list_history_manifests()})
            elif path == "/api/search/status":
                mgr = docsearch_engine.get_search_manager()
                self._send_json({"ok": True, "status": mgr.get_status()})
            elif path == "/api/search/query":
                qs = parse_qs(parsed.query)
                q = qs.get("q", [""])[0]
                mode = qs.get("mode", ["hybrid"])[0]
                ext = qs.get("ext", [""])[0]
                src = qs.get("source", [""])[0]
                rerank = qs.get("rerank", ["0"])[0] in ("1", "true", "yes")
                try:
                    min_rr = float(qs.get("min_rerank", ["25"])[0])
                except ValueError:
                    min_rr = 25.0
                mgr = docsearch_engine.get_search_manager()
                data = mgr.search(
                    q, mode=mode, ext_filter=ext, source_filter=src, use_rerank=rerank, min_rerank=min_rr
                )
                self._send_json({"ok": True, **data})
            elif path == "/api/sys/overview":
                self._send_json({"ok": True, "overview": docguard_sysclean.get_system_overview()})
            elif path == "/api/sys/caches/scan":
                self._send_json({"ok": True, "caches": docguard_sysclean.scan_caches(), "overview": docguard_sysclean.get_system_overview()})
            elif path == "/api/sys/processes":
                self._send_json({"ok": True, **docguard_sysclean.list_processes()})
            elif path == "/api/sys/startup":
                self._send_json({"ok": True, **docguard_sysclean.list_startup_items()})
            elif path == "/api/sys/context-menu":
                self._send_json({"ok": True, **docguard_sysclean.list_context_menu_items()})
            elif path == "/api/sys/network/status":
                self._send_json({"ok": True, "network": docguard_sysclean.get_network_status()})
            elif path == "/api/sys/registry/scan":
                self._send_json({"ok": True, "registry": docguard_sysclean.scan_orphan_registry()})
            elif path == "/api/chat-archive/status":
                self._send_json({"ok": True, "status": docguard_chat_archive.get_chat_archive_status()})
            else:
                self._serve_static(path)
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()

            if path == "/api/config":
                cleaned = sanitize_config(body)
                docguard.save_config(cleaned)
                self._send_json(
                    {
                        "ok": True,
                        "config": cleaned,
                        "path_status": check_paths_status(cleaned),
                    }
                )

            elif path == "/api/pick-folder":
                initial = str(body.get("initial_dir", "")).strip()
                folder = pick_folder_dialog(initial)
                self._send_json({"ok": True, "path": folder})

            elif path == "/api/scan":
                if body.get("config"):
                    cleaned = sanitize_config(body["config"])
                    docguard.save_config(cleaned)
                plan = docguard.cmd_scan(
                    config_path=docguard.DEFAULT_CONFIG_PATH,
                    open_browser=False,
                    generate_html=True,
                )
                self._send_json({"ok": True, "plan": plan})

            elif path == "/api/apply":
                plan = load_latest_plan()
                if not plan:
                    self._send_json({"ok": False, "error": "尚未生成体检清单，请先执行只读体检。"}, status=400)
                    return
                selected_ids = set(body.get("item_ids", []))
                if not selected_ids:
                    self._send_json({"ok": False, "error": "未勾选任何待移动文件。"}, status=400)
                    return

                to_move = [it for it in plan.get("items", []) if it.get("id") in selected_ids]
                if not to_move:
                    self._send_json({"ok": False, "error": "勾选的条目在当前清单中未找到，请重新体检。"}, status=400)
                    return

                res = docguard.execute_move_items(to_move)
                moved_id_set = set(res.get("moved_ids", []))
                if moved_id_set:
                    plan["items"] = [it for it in plan.get("items", []) if it.get("id") not in moved_id_set]
                    with open(docguard.PLAN_PATH, "w", encoding="utf-8") as f:
                        json.dump(plan, f, ensure_ascii=False, indent=2)

                obs_sync = None
                try:
                    cfg_now = docguard.load_config()
                    if res.get("moved_count", 0) > 0 and docguard_obsidian.get_obsidian_config(cfg_now).get("auto_sync_after_apply"):
                        obs_sync = docguard_obsidian.sync_obsidian_assets(cfg_now)
                except Exception as obs_err:
                    print(f"[Obsidian 自动同步跳过] {obs_err}")

                self._send_json(
                    {
                        "ok": True,
                        "result": res,
                        "obsidian_sync": obs_sync,
                        "plan": plan,
                        "history": list_history_manifests(),
                    }
                )

            elif path == "/api/apply-t1":
                plan = load_latest_plan()
                if not plan:
                    self._send_json({"ok": False, "error": "尚未生成体检清单，请先执行只读体检。"}, status=400)
                    return

                raw_sources = body.get("sources", [])
                reason_map = body.get("reason_map", {}) or {}
                if not isinstance(raw_sources, list) or not raw_sources:
                    self._send_json({"ok": False, "error": "未选择任何待隔离的 T1 重复文件。"}, status=400)
                    return

                warnings = plan.get("t1_internal_warnings", [])
                # Safety lock: only allow paths present in current T1 duplicate groups,
                # and strictly guarantee every SHA-256 group keeps at least 1 copy untouched.
                requested_set = {str(s) for s in raw_sources if s}
                valid_sources = set()
                size_map = {}
                protected_skips = 0

                for w in warnings:
                    g_paths = w.get("paths", [])
                    if len(g_paths) < 2:
                        continue
                    g_selected = [p for p in g_paths if p in requested_set]
                    if not g_selected:
                        continue
                    g_remaining = [p for p in g_paths if p not in requested_set]
                    if not g_remaining:
                        # Protect the recommended keeper so at least 1 copy always stays in T1
                        keep_idx = int(w.get("recommended_keep_index", 0))
                        keep_idx = keep_idx if 0 <= keep_idx < len(g_paths) else 0
                        keep_p = g_paths[keep_idx]
                        g_selected = [p for p in g_selected if p != keep_p]
                        protected_skips += 1
                    for p in g_selected:
                        valid_sources.add(p)
                        size_map[p] = int(w.get("size", 0))

                if not valid_sources:
                    self._send_json(
                        {"ok": False, "error": "未匹配到可安全隔离的 T1 重复文件（已触发每组至少保留 1 份保护）。"},
                        status=400,
                    )
                    return

                cfg = docguard.load_config()
                quarantine_root = Path(cfg.get("quarantine_root", r"D:\_安全隔离待删区"))
                date_tag = plan.get("date_tag") or docguard.datetime.datetime.now().strftime("%Y%m%d")

                to_move = []
                for src_str in sorted(valid_sources):
                    src_p = Path(src_str)
                    to_move.append(
                        {
                            "engine": "t1_internal_dedup",
                            "source": src_str,
                            "target": str(docguard.make_quarantine_target(src_p, quarantine_root, date_tag)),
                            "size": size_map.get(src_str, 0),
                            "reason": str(reason_map.get(src_str, "T1 内部重复治理移入安全隔离区")),
                        }
                    )

                res = docguard.execute_move_items(to_move)
                res["protected_skips"] = protected_skips

                # Update plan_latest.json to remove moved paths from T1 warnings and recompute folder pairs
                moved_src_set = set()
                if res.get("manifest_name"):
                    mp = docguard.LOGS_DIR / res["manifest_name"]
                    if mp.exists():
                        with open(mp, "r", encoding="utf-8") as mf:
                            mdata = json.load(mf)
                        moved_src_set = {r["source"] for r in mdata.get("records", [])}

                if moved_src_set:
                    new_raw_warnings = []
                    for w in warnings:
                        rem_paths = [p for p in w.get("paths", []) if p not in moved_src_set]
                        if len(rem_paths) >= 2:
                            new_raw_warnings.append(
                                {
                                    "sha256": w.get("sha256", ""),
                                    "size": w.get("size", 0),
                                    "paths": rem_paths,
                                }
                            )
                    enriched_w, folder_pairs = docguard.enrich_t1_duplicates(new_raw_warnings, cfg)
                    plan["t1_internal_warnings"] = enriched_w
                    plan["t1_folder_pairs"] = folder_pairs
                    with open(docguard.PLAN_PATH, "w", encoding="utf-8") as pf:
                        json.dump(plan, pf, ensure_ascii=False, indent=2)

                self._send_json(
                    {
                        "ok": True,
                        "result": res,
                        "plan": plan,
                        "history": list_history_manifests(),
                    }
                )

            elif path == "/api/t3-recommend":
                plan = load_latest_plan()
                if not plan:
                    self._send_json({"ok": False, "error": "尚未生成体检清单，请先执行只读体检。"}, status=400)
                    return
                cfg = docguard.load_config()
                orphans = plan.get("t3_orphans", [])
                mgr = docsearch_engine.get_search_manager()
                idx_res = mgr.recommend_t3_directories(orphans, top_k=3)
                if idx_res["engine"] != "fallback_filename":
                    self._send_json(
                        {
                            "ok": True,
                            "engine": idx_res["engine"],
                            "recommendations": idx_res["recommendations"],
                        }
                    )
                else:
                    recs = docguard.recommend_t3_adoption(orphans, cfg, top_k=3)
                    self._send_json(
                        {
                            "ok": True,
                            "engine": "fallback_filename",
                            "recommendations": recs,
                        }
                    )

            elif path == "/api/adopt-t3":
                plan = load_latest_plan()
                if not plan:
                    self._send_json({"ok": False, "error": "尚未生成体检清单，请先执行只读体检。"}, status=400)
                    return
                req_items = body.get("items", [])
                if not isinstance(req_items, list) or not req_items:
                    self._send_json({"ok": False, "error": "未选择任何待收编的 T3 孤本文件。"}, status=400)
                    return

                orphan_map = {str(o.get("path", "")): o for o in plan.get("t3_orphans", [])}
                to_move = []
                for req in req_items:
                    src_str = str(req.get("source", "")).strip()
                    dst_dir = str(req.get("target_dir", "")).strip()
                    if not src_str or not dst_dir or src_str not in orphan_map:
                        continue
                    src_p = Path(src_str)
                    dst_p = Path(dst_dir) / src_p.name
                    to_move.append(
                        {
                            "engine": "t3_adopt",
                            "source": src_str,
                            "target": str(dst_p),
                            "size": int(orphan_map[src_str].get("size", 0)),
                            "reason": f"T3孤本智能收编至 T1 目录：{dst_dir}",
                        }
                    )

                if not to_move:
                    self._send_json({"ok": False, "error": "没有有效的收编条目（请确认已选择目标目录）。"}, status=400)
                    return

                res = docguard.execute_move_items(to_move)
                moved_src_set = set()
                if res.get("manifest_name"):
                    mp = docguard.LOGS_DIR / res["manifest_name"]
                    if mp.exists():
                        with open(mp, "r", encoding="utf-8") as mf:
                            mdata = json.load(mf)
                        moved_src_set = {r["source"] for r in mdata.get("records", [])}

                if moved_src_set:
                    plan["t3_orphans"] = [
                        o for o in plan.get("t3_orphans", []) if o.get("path") not in moved_src_set
                    ]
                    with open(docguard.PLAN_PATH, "w", encoding="utf-8") as pf:
                        json.dump(plan, pf, ensure_ascii=False, indent=2)

                self._send_json(
                    {
                        "ok": True,
                        "result": res,
                        "plan": plan,
                        "history": list_history_manifests(),
                    }
                )

            elif path == "/api/empty-dirs/scan":
                cfg = docguard.load_config()
                empty_dirs = docguard.scan_empty_dirs(cfg)
                self._send_json({"ok": True, "empty_dirs": empty_dirs})

            elif path == "/api/empty-dirs/clean":
                dirs = body.get("dirs", [])
                if not isinstance(dirs, list) or not dirs:
                    self._send_json({"ok": False, "error": "未勾选任何待清理的空文件夹。"}, status=400)
                    return
                cfg = docguard.load_config()
                # Safety guard: only allow deleting directories strictly inside configured tiers
                allowed_roots = []
                for k in ("T1_core", "T2_sync", "T3_cache"):
                    for r in cfg.get("tiers", {}).get(k, []):
                        if r and str(r).strip():
                            allowed_roots.append(docguard.normalize_dir_path(Path(r)))
                safe_dirs = []
                for d in dirs:
                    dn = docguard.normalize_dir_path(Path(str(d)))
                    if any(dn.startswith(root_n + os.sep) for root_n in allowed_roots):
                        safe_dirs.append(str(d))
                if not safe_dirs:
                    self._send_json({"ok": False, "error": "勾选的路径不在配置工作区内或为根目录，已拒绝操作。"}, status=400)
                    return
                res = docguard.clean_empty_dirs(safe_dirs)
                remaining = docguard.scan_empty_dirs(cfg)
                self._send_json({"ok": True, "result": res, "empty_dirs": remaining})

            elif path == "/api/extract":
                target = str(body.get("path", "")).strip()
                if not target:
                    self._send_json({"ok": False, "error": "文件路径为空"}, status=400)
                    return
                cfg = docguard.load_config()
                res = docguard_extract.extract_document_structured(target, cfg)
                self._send_json({"ok": True, "extract": res})

            elif path == "/api/extract/save-obsidian":
                extract_res = body.get("extract")
                if not isinstance(extract_res, dict) or not extract_res.get("path"):
                    self._send_json({"ok": False, "error": "无效的抽取结果"}, status=400)
                    return
                cfg = docguard.load_config()
                saved = docguard_extract.save_extraction_to_obsidian_note(extract_res, cfg)
                self._send_json({"ok": True, "saved": saved})

            elif path == "/api/obsidian/sync":
                if body.get("config"):
                    cleaned = sanitize_config(body["config"])
                    docguard.save_config(cleaned)
                force = bool(body.get("force", False))
                cfg = docguard.load_config()
                sync_res = docguard_obsidian.sync_obsidian_assets(cfg, force=force)
                self._send_json({"ok": True, "sync": sync_res})

            elif path == "/api/undo":
                name = str(body.get("manifest_name", "")).strip()
                if not name or "/" in name or "\\" in name or not name.startswith("undo_manifest_"):
                    self._send_json({"ok": False, "error": "无效的还原清单名称。"}, status=400)
                    return
                mp = docguard.LOGS_DIR / name
                res = docguard.execute_undo(mp)
                self._send_json(
                    {
                        "ok": True,
                        "result": res,
                        "history": list_history_manifests(),
                    }
                )

            elif path == "/api/search/index/start":
                bm25_only = bool(body.get("bm25_only", False))
                reextract_legacy = bool(body.get("reextract_legacy", False))
                mgr = docsearch_engine.get_search_manager()
                res = mgr.start_index(bm25_only=bm25_only, reextract_legacy=reextract_legacy)
                self._send_json({"ok": True, **res, "status": mgr.get_status()})

            elif path == "/api/search/index/stop":
                mgr = docsearch_engine.get_search_manager()
                res = mgr.stop_index()
                self._send_json({"ok": True, **res, "status": mgr.get_status()})

            elif path == "/api/open-file":
                target = str(body.get("path", "")).strip()
                if not target:
                    self._send_json({"ok": False, "error": "路径为空"}, status=400)
                    return
                lp = docguard.win_long_path(Path(target))
                if not os.path.exists(lp):
                    self._send_json({"ok": False, "error": f"文件不存在: {target}"}, status=404)
                    return
                os.startfile(lp)
                self._send_json({"ok": True})

            elif path == "/api/open-path":
                target = str(body.get("path", "")).strip()
                if not target:
                    self._send_json({"ok": False, "error": "路径为空"}, status=400)
                    return
                reveal_in_explorer(target)
                self._send_json({"ok": True})

            elif path == "/api/sys/caches/clean":
                ids = body.get("ids", [])
                res = docguard_sysclean.clean_caches(ids)
                self._send_json({"ok": True, **res})

            elif path == "/api/sys/processes/kill":
                app_name = str(body.get("name", "")).strip()
                res = docguard_sysclean.terminate_app_processes(app_name)
                self._send_json({"ok": True, **res})

            elif path == "/api/sys/memory/trim":
                res = docguard_sysclean.trim_working_sets()
                self._send_json({"ok": True, **res})

            elif path == "/api/pick-file":
                initial = str(body.get("initial_dir", "")).strip()
                picked = pick_file_dialog(initial)
                self._send_json({"ok": True, "path": picked})

            elif path == "/api/sys/startup/toggle":
                item = body.get("item")
                name = str(body.get("name", "")).strip()
                enabled = bool(body.get("enabled", True))
                res = docguard_sysclean.toggle_startup_item(item if isinstance(item, dict) else name, enabled)
                self._send_json(res)

            elif path == "/api/sys/startup/add":
                name = str(body.get("name", "")).strip()
                exe_path = str(body.get("path", "")).strip()
                args = str(body.get("args", "")).strip()
                res = docguard_sysclean.add_startup_item(name, exe_path, args)
                self._send_json(res)

            elif path == "/api/sys/startup/delete":
                name = str(body.get("name", "")).strip()
                res = docguard_sysclean.delete_startup_item(name)
                self._send_json(res)

            elif path == "/api/sys/context-menu/toggle":
                item = body.get("item")
                if not isinstance(item, dict):
                    self._send_json({"ok": False, "error": "无效的右键菜单项"}, status=400)
                    return
                enabled = bool(body.get("enabled", True))
                res = docguard_sysclean.toggle_context_menu_item(item, enabled)
                self._send_json(res)

            elif path == "/api/sys/network/speedtest":
                res = docguard_sysclean.run_network_speedtest()
                self._send_json({"ok": True, "result": res})

            elif path == "/api/sys/network/optimize":
                action = str(body.get("action", "")).strip()
                dns_preset = str(body.get("dns_preset", "mixed")).strip()
                res = docguard_sysclean.optimize_network(action, dns_preset=dns_preset)
                self._send_json(res)

            elif path == "/api/sys/registry/clean":
                items = body.get("items", [])
                res = docguard_sysclean.clean_orphan_registry(items)
                self._send_json(res)

            elif path == "/api/chat-archive/sync":
                if body.get("config"):
                    cleaned = sanitize_config(body["config"])
                    docguard.save_config(cleaned)
                force = bool(body.get("force", False))
                cfg = docguard.load_config()
                res = docguard_chat_archive.sync_chat_archives(cfg, force=force)
                self._send_json({"ok": True, "archive": res, "status": docguard_chat_archive.get_chat_archive_status(cfg)})

            else:
                self._send_json({"ok": False, "error": "接口不存在"}, status=404)
        except ValueError as e:
            self._send_json({"ok": False, "error": str(e)}, status=400)
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)


def _obsidian_schedule_loop(stop_event: threading.Event):
    """Lightweight daemon thread for periodic incremental Obsidian sync & AI chat archiving."""
    import time

    last_obs_ts = 0.0
    last_chat_ts = 0.0
    while not stop_event.wait(60.0):
        now = time.time()
        try:
            cfg = docguard.load_config()
            obs = docguard_obsidian.get_obsidian_config(cfg)
            interval_min = int(obs.get("schedule_interval_min", 0) or 0)
            if interval_min > 0 and obs.get("vault_path"):
                if last_obs_ts == 0.0:
                    last_obs_ts = now
                elif now - last_obs_ts >= interval_min * 60:
                    last_obs_ts = now
                    res = docguard_obsidian.sync_obsidian_assets(cfg, force=False)
                    print(
                        f"[Obsidian 定时同步] T1卡(新{res['created_cards']}/更{res['updated_cards']}/跳{res['skipped_cards']}) "
                        f"| AI卡(新{res['agent_created_cards']}/更{res['agent_updated_cards']}/跳{res['agent_skipped_cards']})"
                    )
        except Exception as e:
            print(f"[Obsidian 定时同步跳过] {e}")

        try:
            cfg = docguard.load_config()
            ca = docguard_chat_archive.get_chat_archive_config(cfg)
            ca_min = int(ca.get("schedule_interval_min", 0) or 0)
            if ca.get("enabled", True) and ca_min > 0:
                if last_chat_ts == 0.0:
                    last_chat_ts = now
                elif now - last_chat_ts >= ca_min * 60:
                    last_chat_ts = now
                    ares = docguard_chat_archive.sync_chat_archives(cfg, force=False)
                    if ares.get("written", 0) > 0 or ares.get("inbox_enriched", 0) > 0:
                        print(
                            f"[AI对话定时归档] 新增/更新 {ares['written']} 篇 | 收件箱补标 {ares['inbox_enriched']} 篇 | 目录: {ares['archive_root']}"
                        )
        except Exception as e:
            print(f"[AI对话定时归档跳过] {e}")


def main():
    port = DEFAULT_PORT
    no_browser = "--no-browser" in sys.argv
    for i, arg in enumerate(sys.argv):
        if arg == "--port" and i + 1 < len(sys.argv):
            port = int(sys.argv[i + 1])

    actual_port = find_available_port(port)
    if actual_port == 0:
        print("[错误] 无法找到可用本地端口。")
        sys.exit(1)

    url = f"http://127.0.0.1:{actual_port}"
    server = ThreadingHTTPServer(("127.0.0.1", actual_port), DocGuardHandler)
    sched_stop = threading.Event()
    threading.Thread(target=_obsidian_schedule_loop, args=(sched_stop,), daemon=True).start()
    threading.Timer(2.0, lambda: docsearch_engine.get_search_manager().warmup_background()).start()

    print("=" * 60)
    print(f"DocGuard v1.0 可视化控制台已启动: {url}")
    print("提示: 请保持此窗口运行，关闭窗口将停止本地控制台服务。")
    print("=" * 60)

    if not no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭 DocGuard 控制台...")
    finally:
        sched_stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
