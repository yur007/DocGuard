#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DocGuard 系统瘦身引擎（零第三方依赖，纯 Python 标准库 + Win32 API）
提供：
  1. 实时系统状态总览（RAM / 磁盘余量）
  2. 严格白名单缓存与垃圾清理（绝不触碰办公文档、浏览器密码/Cookie 或聊天记录）
  3. 应用级聚合进程监控、系统核心进程防误杀保护与工作集内存整理
  4. 当前用户（HKCU）开机自启可视化开关与自动备份还原
  5. 鼠标右键菜单无损清理与一键恢复（LegacyDisable + Shell Extensions\\Blocked）
  6. 网络连接质量体检、真实下载测速与实用优化（刷新 DNS / 清理残留代理 / 切换高速 DNS / 重置 Winsock）
"""

import concurrent.futures
import ctypes
import datetime
import json
import os
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import defaultdict
from ctypes import wintypes
from pathlib import Path

try:
    import winreg
except ImportError:
    winreg = None

import docguard

LOGS_DIR = docguard.LOGS_DIR
STARTUP_BACKUP_PATH = LOGS_DIR / "startup_backup.json"
CTX_BACKUP_PATH = LOGS_DIR / "context_menu_backup.json"
NET_BACKUP_PATH = LOGS_DIR / "network_backup.json"

CREATE_NO_WINDOW = 0x08000000

# System-critical processes that MUST NEVER be terminated by user clicks
PROTECTED_PROCESSES = {
    "system",
    "system idle process",
    "idle",
    "registry",
    "memory compression",
    "smss",
    "csrss",
    "wininit",
    "services",
    "lsass",
    "lsaiso",
    "svchost",
    "fontdrvhost",
    "dwm",
    "winlogon",
    "explorer",
    "msmpeng",
    "mpdefendercoreservice",
    "nissrv",
    "securityhealthservice",
    "securityhealthsystray",
    "sgrmbroker",
    "searchhost",
    "searchindexer",
    "startmenuexperiencehost",
    "shellexperiencehost",
    "runtimebroker",
    "sihost",
    "ctfmon",
    "audiodg",
    "spoolsv",
    "conhost",
    "wudfhost",
    "taskhostw",
    "dllhost",
    "dasHost".lower(),
    "wmiprvse",
    "tiworker",
    "trustedinstaller",
    "lsass",
    "applicationframehost",
    "textinputhost",
    "widgets",
    "phoneexperiencehost",
    "python",
    "pythonw",
    "antigravity",
}

# Built-in Windows shell verbs / handlers hidden from third-party context menu cleaner
BUILTIN_SHELL_VERBS = {
    "open",
    "opennew",
    "opennewwindow",
    "opennewprocess",
    "edit",
    "print",
    "printto",
    "find",
    "explore",
    "properties",
    "runas",
    "runasuser",
    "pintohome",
    "pintostartscreen",
    "cmd",
    "powershell",
    "windowsterminal",
    "manage",
    "format",
    "eject",
    "mount",
    "burn",
    "play",
    "preview",
    "setdesktopwallpaper",
    "rotate90",
    "rotate270",
    "updateencryptionSettings".lower(),
    "includeinlibrary",
    "windows.modernshare",
    "windows.share",
    "windows.copyaspath",
    "windows.compress",
    "windows.extract",
    "modernproperties",
    "workfolders",
    "anycode",
    "git_gui",
}

BUILTIN_SHELLEX_NAMES = {
    "sharing",
    "workfolders",
    "offline files",
    "sendto",
    "open with",
    "open with encryptionmenu",
    "encryption",
    "copyaspathmenu",
    "new",
    "modernsharing",
    "epp",
    "pintoStartScreen".lower(),
    "pintohome",
    "briefcasemenu",
    "briefcase",
    "sync",
    "playto",
    "compatibility",
    "fileSyncEx".lower(),
    "onedrive",
    "windows.storage",
    "microsoft",
}

# Friendly labels for well-known apps in process list
APP_LABELS = {
    "kimi": "Kimi 桌面客户端",
    "doubao": "豆包 AI 客户端",
    "ima.copilot": "腾讯 ima.copilot",
    "workbuddy-app": "WorkBuddy 客户端",
    "gemini": "Gemini 桌面客户端",
    "chrome": "Google Chrome 浏览器",
    "msedge": "Microsoft Edge 浏览器",
    "msedgewebview2": "Edge WebView2 内核组件",
    "everything": "Everything 文件检索",
    "weixin": "微信 PC 版",
    "wechat": "微信 PC 版",
    "wechatappex": "微信内置小程序/浏览器",
    "qq": "QQ PC 版",
    "wps": "WPS Office",
    "winword": "Microsoft Word",
    "excel": "Microsoft Excel",
    "powerpnt": "Microsoft PowerPoint",
    "outlook": "Microsoft Outlook",
    "obsidian": "Obsidian 知识库",
    "logioptionsplus_agent": "罗技 Logi Options+ 驱动",
    "sogoucloud": "搜狗输入法云组件",
    "sgtool": "搜狗输入法工具箱",
    "code": "VS Code 编辑器",
    "node": "Node.js 后台进程",
    "python": "Python（含 DocGuard）",
    "pythonw": "Python 托盘（含 DocGuard）",
    "antigravity": "Antigravity 工作台",
}


def _load_json_safe(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json_safe(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# =====================================================================
# 1. SYSTEM HARDWARE OVERVIEW (RAM + DISKS)
# =====================================================================
class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def get_system_overview() -> dict:
    mem = _MEMORYSTATUSEX()
    mem.dwLength = ctypes.sizeof(mem)
    total_bytes = avail_bytes = used_bytes = 0
    mem_pct = 0.0
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
            total_bytes = int(mem.ullTotalPhys)
            avail_bytes = int(mem.ullAvailPhys)
            used_bytes = max(0, total_bytes - avail_bytes)
            mem_pct = round((used_bytes / total_bytes * 100.0) if total_bytes else 0.0, 1)
        except Exception:
            pass

    disks = []
    if os.name == "nt":
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
        for i in range(26):
            if not (bitmask & (1 << i)):
                continue
            letter = f"{chr(65 + i)}:"
            root = letter + "\\"
            if get_drive_type(root) != 3:  # DRIVE_FIXED only
                continue
            try:
                du = shutil.disk_usage(root)
                free_pct = round((du.free / du.total * 100.0) if du.total else 0.0, 1)
                disks.append(
                    {
                        "drive": letter,
                        "total_gb": round(du.total / (1024 ** 3), 1),
                        "free_gb": round(du.free / (1024 ** 3), 1),
                        "used_gb": round(du.used / (1024 ** 3), 1),
                        "free_pct": free_pct,
                        "low_space": free_pct < 15.0 or (du.free < 20 * 1024 ** 3),
                    }
                )
            except OSError:
                continue

    c_disk = next((d for d in disks if d["drive"].upper() == "C:"), disks[0] if disks else None)
    return {
        "ram": {
            "total_gb": round(total_bytes / (1024 ** 3), 1),
            "used_gb": round(used_bytes / (1024 ** 3), 1),
            "free_gb": round(avail_bytes / (1024 ** 3), 1),
            "used_pct": mem_pct,
            "total_mb": round(total_bytes / (1024 ** 2), 1),
            "used_mb": round(used_bytes / (1024 ** 2), 1),
            "free_mb": round(avail_bytes / (1024 ** 2), 1),
        },
        "c_drive": c_disk,
        "disks": disks,
        "cpu_threads": os.cpu_count() or 1,
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# =====================================================================
# 2. STRICT ALLOWLIST CACHE & JUNK CLEANER (DIRECT DELETE)
# =====================================================================
class _SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("i64Size", ctypes.c_int64),
        ("i64NumItems", ctypes.c_int64),
    ]


def _query_recycle_bin() -> tuple:
    if os.name != "nt":
        return 0, 0
    try:
        info = _SHQUERYRBINFO()
        info.cbSize = ctypes.sizeof(info)
        res = ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
        if res == 0:
            return max(0, int(info.i64Size)), max(0, int(info.i64NumItems))
    except Exception:
        pass
    return 0, 0


def _empty_recycle_bin() -> tuple:
    """Empty Windows Recycle Bin silently without confirmation dialog."""
    before_bytes, before_count = _query_recycle_bin()
    if os.name != "nt" or before_count == 0:
        return 0, 0, 0
    # SHERB_NOCONFIRMATION (0x1) | SHERB_NOPROGRESSUI (0x2) | SHERB_NOSOUND (0x4)
    try:
        ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x00000007)
    except Exception:
        pass
    after_bytes, after_count = _query_recycle_bin()
    freed = max(0, before_bytes - after_bytes)
    deleted = max(0, before_count - after_count)
    return freed, deleted, after_count


def _build_cache_categories() -> list:
    local_app = Path(os.environ.get("LOCALAPPDATA", "")) if os.environ.get("LOCALAPPDATA") else None
    roaming_app = Path(os.environ.get("APPDATA", "")) if os.environ.get("APPDATA") else None
    temp_dir = Path(tempfile.gettempdir())
    win_dir = Path(os.environ.get("SystemRoot", r"C:\Windows"))

    browser_paths = []
    if local_app:
        for base in (
            local_app / "Google" / "Chrome" / "User Data",
            local_app / "Microsoft" / "Edge" / "User Data",
        ):
            if base.exists():
                for prof in base.iterdir():
                    if not prof.is_dir():
                        continue
                    if prof.name == "Default" or prof.name.startswith("Profile "):
                        for sub in ("Cache\\Cache_Data", "Code Cache", "GPUCache", "Service Worker\\CacheStorage"):
                            p = prof / sub
                            if p.exists():
                                browser_paths.append(p)
                for shared_sub in ("GrShaderCache", "GraphiteDawnCache", "ShaderCache"):
                    p = base / shared_sub
                    if p.exists():
                        browser_paths.append(p)

    electron_cache_paths = []
    candidate_roots = []
    if roaming_app:
        for name in ("Kimi", "Doubao", "ima.copilot", "WorkBuddy", "obsidian", "Code", "Cursor", "Antigravity", "Kingsoft"):
            candidate_roots.append(roaming_app / name)
    if local_app:
        for name in ("Kimi", "Doubao", "ima.copilot", "WorkBuddy", "Gemini", "LogiOptionsPlus", "SogouExplorer", "Programs"):
            candidate_roots.append(local_app / name)
    for root in candidate_roots:
        if not root.exists():
            continue
        for sub in ("Cache", "Cache\\Cache_Data", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache", "CachedData", "logs"):
            p = root / sub
            if p.exists() and p.is_dir():
                electron_cache_paths.append(p)

    dev_paths = []
    if local_app:
        for p in (
            local_app / "pip" / "cache",
            local_app / "npm-cache",
            local_app / "uv" / "cache",
            local_app / "Yarn" / "Cache",
            local_app / "pnpm-store",
        ):
            if p.exists():
                dev_paths.append(p)

    crash_paths = []
    if local_app:
        for p in (
            local_app / "CrashDumps",
            local_app / "Microsoft" / "Windows" / "WER" / "ReportArchive",
            local_app / "Microsoft" / "Windows" / "WER" / "ReportQueue",
            local_app / "D3DSCache",
            local_app / "NVIDIA" / "DXCache",
            local_app / "Intel" / "ShaderCache",
        ):
            if p.exists():
                crash_paths.append(p)

    return [
        {
            "id": "user_temp",
            "name": "用户临时文件 (%TEMP%)",
            "desc": "软件安装残留、解压临时目录与系统运行时临时文件（正在被占用的文件会自动跳过）",
            "paths": [temp_dir] if temp_dir.exists() else [],
            "default_checked": True,
            "requires_admin": False,
            "special": None,
        },
        {
            "id": "browser_cache",
            "name": "Chrome / Edge 网页与脚本缓存",
            "desc": "仅清理图片/网页/JS/GPU 缓存，绝不触碰 Cookie、账号登录态、密码与书签",
            "paths": browser_paths,
            "default_checked": True,
            "requires_admin": False,
            "special": None,
        },
        {
            "id": "ai_app_cache",
            "name": "桌面应用与 AI 客户端缓存",
            "desc": "清理 Kimi / 豆包 / ima / Obsidian / VS Code 等软件的渲染与日志缓存，不动配置与笔记",
            "paths": electron_cache_paths,
            "default_checked": True,
            "requires_admin": False,
            "special": None,
        },
        {
            "id": "dev_cache",
            "name": "Python / Node 开发包下载缓存",
            "desc": "清理 pip / npm / uv 等安装包本地历史缓存，不影响已安装的运行环境",
            "paths": dev_paths,
            "default_checked": True,
            "requires_admin": False,
            "special": None,
        },
        {
            "id": "crash_logs",
            "name": "系统错误报告与显卡着色器缓存",
            "desc": "清理 Windows WER 崩溃日志、CrashDumps 与显卡临时着色器缓存",
            "paths": crash_paths,
            "default_checked": True,
            "requires_admin": False,
            "special": None,
        },
        {
            "id": "recycle_bin",
            "name": "Windows 系统回收站",
            "desc": "彻底清空已放入回收站的废弃文件（请确认回收站内无误删文件后再勾选）",
            "paths": [],
            "default_checked": False,
            "requires_admin": False,
            "special": "recycle_bin",
        },
        {
            "id": "sys_windows_cache",
            "name": "系统级临时目录与更新下载缓存（需管理员）",
            "desc": "清理 C:\\Windows\\Temp 与 Windows Update 已安装残留包，点击清理时将弹出 UAC 确认",
            "paths": [p for p in (win_dir / "Temp", win_dir / "SoftwareDistribution" / "Download") if p.exists()],
            "default_checked": False,
            "requires_admin": True,
            "special": "admin_system_cache",
        },
    ]


def _scan_dir_size_fast(root: Path, max_files: int = 80000) -> tuple:
    total_bytes = 0
    file_count = 0
    stack = [str(root)]
    while stack and file_count < max_files:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                            file_count += 1
                            if file_count >= max_files:
                                break
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, file_count


def scan_caches() -> dict:
    cats = _build_cache_categories()
    results = []
    total_cleanable = 0
    total_files = 0

    for c in cats:
        size_b = 0
        f_cnt = 0
        path_strs = []
        if c["special"] == "recycle_bin":
            size_b, f_cnt = _query_recycle_bin()
            path_strs = ["系统回收站"]
        else:
            seen = set()
            for p in c["paths"]:
                sp = str(p)
                if sp.lower() in seen:
                    continue
                seen.add(sp.lower())
                path_strs.append(sp)
                sb, fc = _scan_dir_size_fast(p)
                size_b += sb
                f_cnt += fc

        if not c["requires_admin"]:
            total_cleanable += size_b
            total_files += f_cnt

        results.append(
            {
                "id": c["id"],
                "name": c["name"],
                "desc": c["desc"],
                "size_bytes": size_b,
                "size_human": docguard.format_size(size_b),
                "file_count": f_cnt,
                "paths_count": len(path_strs),
                "sample_paths": path_strs[:4],
                "default_checked": c["default_checked"] and size_b > 0,
                "requires_admin": c["requires_admin"],
            }
        )

    return {
        "categories": results,
        "total_bytes": total_cleanable,
        "total_human": docguard.format_size(total_cleanable),
        "total_files": total_files,
        "scanned_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _safe_delete_dir_contents(root: Path) -> tuple:
    """Directly delete files/subdirs inside a strictly allowlisted cache directory, skipping locked items."""
    freed = 0
    deleted = 0
    skipped = 0
    # Safety guard: refuse drive roots or top-level user/Windows folders
    try:
        resolved = root.resolve()
    except OSError:
        resolved = root
    if len(resolved.parts) < 3:
        return 0, 0, 1

    for dirpath, dirnames, filenames in os.walk(str(resolved), topdown=False):
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                sz = os.lstat(fp).st_size
                try:
                    os.chmod(fp, stat.S_IWRITE)
                except OSError:
                    pass
                os.unlink(fp)
                freed += sz
                deleted += 1
            except OSError:
                skipped += 1
        for dn in dirnames:
            dp = os.path.join(dirpath, dn)
            try:
                os.rmdir(dp)
            except OSError:
                pass
    return freed, deleted, skipped


def _run_elevated_powershell(ps_script: str) -> tuple:
    """Write a temporary UTF-8 BOM .ps1 script and run it elevated via UAC, returning (ok, message)."""
    tmp_dir = Path(tempfile.gettempdir()) / "docguard_uac"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    ps_file = tmp_dir / f"task_{ts}.ps1"
    log_file = tmp_dir / f"task_{ts}.log"

    wrapped = (
        "$ErrorActionPreference = 'Continue'\n"
        f"Start-Transcript -Path '{log_file}' -Force | Out-Null\n"
        + ps_script
        + "\nStop-Transcript | Out-Null\n"
    )
    ps_file.write_bytes(b"\xef\xbb\xbf" + wrapped.encode("utf-8"))

    launcher = (
        f"$p = Start-Process -FilePath 'powershell.exe' "
        f"-ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File','{ps_file}' "
        f"-Verb RunAs -PassThru -Wait; exit $p.ExitCode"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", launcher],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=120,
        )
        out = ""
        if log_file.exists():
            out = log_file.read_text(encoding="utf-8", errors="ignore")
        try:
            ps_file.unlink()
            log_file.unlink()
        except OSError:
            pass
        if res.returncode != 0:
            return False, (res.stderr or out or "UAC 提权被取消或执行失败").strip()
        return True, out.strip()
    except Exception as e:
        return False, str(e)


def clean_caches(category_ids: list) -> dict:
    wanted = set(category_ids or [])
    if not wanted:
        raise ValueError("请至少勾选一项要清理的缓存分类。")

    cats = {c["id"]: c for c in _build_cache_categories()}
    total_freed = 0
    total_deleted = 0
    total_skipped = 0
    details = []

    for cid in category_ids:
        c = cats.get(cid)
        if not c:
            continue
        if c["special"] == "recycle_bin":
            freed, deleted, skipped = _empty_recycle_bin()
            total_freed += freed
            total_deleted += deleted
            total_skipped += skipped
            details.append({"id": cid, "name": c["name"], "freed_human": docguard.format_size(freed), "deleted": deleted, "skipped": skipped})
        elif c["special"] == "admin_system_cache":
            before_b = sum(_scan_dir_size_fast(p)[0] for p in c["paths"])
            ps = (
                "Stop-Service -Name wuauserv -Force -ErrorAction SilentlyContinue\n"
                "Get-ChildItem 'C:\\Windows\\Temp' -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue\n"
                "Get-ChildItem 'C:\\Windows\\SoftwareDistribution\\Download' -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue\n"
                "Start-Service -Name wuauserv -ErrorAction SilentlyContinue\n"
            )
            ok, msg = _run_elevated_powershell(ps)
            after_b = sum(_scan_dir_size_fast(p)[0] for p in c["paths"])
            freed = max(0, before_b - after_b) if ok else 0
            total_freed += freed
            details.append(
                {
                    "id": cid,
                    "name": c["name"],
                    "freed_human": docguard.format_size(freed),
                    "deleted": 0,
                    "skipped": 0 if ok else 1,
                    "note": "管理员清理完成" if ok else f"未完成：{msg[:120]}",
                }
            )
        else:
            cat_freed = 0
            cat_del = 0
            cat_skip = 0
            for p in c["paths"]:
                if p.exists():
                    f, d, s = _safe_delete_dir_contents(p)
                    cat_freed += f
                    cat_del += d
                    cat_skip += s
            total_freed += cat_freed
            total_deleted += cat_del
            total_skipped += cat_skip
            details.append(
                {
                    "id": cid,
                    "name": c["name"],
                    "freed_human": docguard.format_size(cat_freed),
                    "deleted": cat_del,
                    "skipped": cat_skip,
                }
            )

    return {
        "freed_bytes": total_freed,
        "freed_human": docguard.format_size(total_freed),
        "deleted_files": total_deleted,
        "skipped_locked": total_skipped,
        "details": details,
        "overview": get_system_overview(),
    }


# =====================================================================
# 3. PROCESS AGGREGATOR & MEMORY TRIMMER (PURE WIN32 CTYPES)
# =====================================================================
class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def _iter_win32_processes():
    """Fast (~15ms) pure Win32 enumeration of all processes with RAM & CPU times."""
    if os.name != "nt":
        return []
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi

    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    k32.GetProcessTimes.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or not snap:
        return []

    rows = []
    pe = _PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(pe)
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            pid = int(pe.th32ProcessID)
            exe = pe.szExeFile
            name = os.path.splitext(exe)[0]
            ram_bytes = 0
            cpu_sec = 0.0
            if pid > 4:
                h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if h:
                    try:
                        pmc = _PROCESS_MEMORY_COUNTERS()
                        pmc.cb = ctypes.sizeof(pmc)
                        if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                            ram_bytes = int(pmc.WorkingSetSize)
                        c_ft, e_ft, k_ft, u_ft = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
                        if k32.GetProcessTimes(h, ctypes.byref(c_ft), ctypes.byref(e_ft), ctypes.byref(k_ft), ctypes.byref(u_ft)):
                            kt = (k_ft.dwHighDateTime << 32) | k_ft.dwLowDateTime
                            ut = (u_ft.dwHighDateTime << 32) | u_ft.dwLowDateTime
                            cpu_sec = (kt + ut) / 1e7
                    finally:
                        k32.CloseHandle(h)
            rows.append({"pid": pid, "exe": exe, "name": name, "ram_bytes": ram_bytes, "cpu_sec": cpu_sec})
            ok = k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        k32.CloseHandle(snap)
    return rows


def list_processes(limit: int = 40) -> dict:
    raw = _iter_win32_processes()
    my_pid = os.getpid()
    grouped = defaultdict(lambda: {"name": "", "exe": "", "pids": [], "ram_bytes": 0, "cpu_sec": 0.0, "has_self": False})

    for p in raw:
        key = p["name"].lower()
        if not key or key in ("idle", "system idle process"):
            continue
        g = grouped[key]
        if not g["name"]:
            g["name"] = p["name"]
            g["exe"] = p["exe"]
        g["pids"].append(p["pid"])
        g["ram_bytes"] += p["ram_bytes"]
        g["cpu_sec"] += p["cpu_sec"]
        if p["pid"] == my_pid:
            g["has_self"] = True

    items = []
    for key, g in grouped.items():
        if g["ram_bytes"] < 2 * 1024 * 1024 and len(g["pids"]) < 2:
            continue
        protected = (key in PROTECTED_PROCESSES) or g["has_self"]
        ram_mb = round(g["ram_bytes"] / (1024 * 1024), 1)
        items.append(
            {
                "key": key,
                "name": g["name"],
                "exe": g["exe"],
                "label": APP_LABELS.get(key, ""),
                "count": len(g["pids"]),
                "ram_mb": ram_mb,
                "ram_human": docguard.format_size(g["ram_bytes"]),
                "cpu_sec": round(g["cpu_sec"], 1),
                "protected": protected,
                "is_high_ram": ram_mb >= 500.0,
            }
        )

    items.sort(key=lambda x: x["ram_mb"], reverse=True)
    return {
        "overview": get_system_overview(),
        "total_process_count": len(raw),
        "apps": items[:limit],
    }


def terminate_app_processes(process_name: str) -> dict:
    key = (process_name or "").strip().lower()
    if key.endswith(".exe"):
        key = key[:-4]
    if not key:
        raise ValueError("未指定要结束的程序名称。")
    if key in PROTECTED_PROCESSES:
        raise ValueError(f"安全拦截：「{process_name}」属于受保护的系统关键进程或自身服务，禁止结束。")

    my_pid = os.getpid()
    raw = _iter_win32_processes()
    target_pids = [p["pid"] for p in raw if p["name"].lower() == key and p["pid"] != my_pid]
    if not target_pids:
        return {"killed": 0, "failed": 0, "message": f"未找到正在运行的 {process_name} 进程。", "overview": get_system_overview()}

    k32 = ctypes.windll.kernel32
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    PROCESS_TERMINATE = 0x0001

    killed = 0
    failed = 0
    for pid in target_pids:
        h = k32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not h:
            failed += 1
            continue
        try:
            if k32.TerminateProcess(h, 0):
                killed += 1
            else:
                failed += 1
        finally:
            k32.CloseHandle(h)

    time.sleep(0.35)
    return {
        "killed": killed,
        "failed": failed,
        "message": f"已安全退出 {process_name}（结束 {killed} 个进程" + (f"，{failed} 个需管理员权限跳过）" if failed else "）"),
        "overview": get_system_overview(),
    }


def trim_working_sets() -> dict:
    """Safely trim idle working-set pages across all accessible user processes."""
    before = get_system_overview()["ram"]
    if os.name != "nt":
        return {"trimmed_count": 0, "freed_mb": 0.0, "overview": get_system_overview()}

    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
    psapi.EmptyWorkingSet.restype = wintypes.BOOL

    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_SET_QUOTA = 0x0100

    trimmed = 0
    for p in _iter_win32_processes():
        pid = p["pid"]
        if pid <= 4:
            continue
        h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA, False, pid)
        if not h:
            continue
        try:
            if psapi.EmptyWorkingSet(h):
                trimmed += 1
        finally:
            k32.CloseHandle(h)

    time.sleep(0.4)
    after_ov = get_system_overview()
    freed_mb = round(max(0.0, before["used_mb"] - after_ov["ram"]["used_mb"]), 1)
    return {
        "trimmed_count": trimmed,
        "before_used_mb": before["used_mb"],
        "after_used_mb": after_ov["ram"]["used_mb"],
        "freed_mb": freed_mb,
        "overview": after_ov,
    }


# =====================================================================
# 4. STARTUP ITEMS MANAGER (4 SOURCES + StartupApproved ANTI-RESURRECTION + ADD/REMOVE)
# =====================================================================
HKCU_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
HKLM_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
HKLM_RUN32_SUBKEY = r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run"
STARTUP_APPROVED_RUN = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
STARTUP_APPROVED_RUN32 = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run32"
STARTUP_APPROVED_FOLDER = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"


def _windows_filetime_now() -> int:
    # 100-nanosecond intervals since 1601-01-01 UTC
    return int((time.time() + 11644473600) * 10_000_000)


def _make_approved_bytes(enabled: bool) -> bytes:
    if enabled:
        return b"\x02\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    return b"\x03\x00\x00\x00" + struct.pack("<Q", _windows_filetime_now())


def _read_approved_map(hive, subkey: str) -> dict:
    """Return {name_lower: is_enabled_bool} from Explorer\\StartupApproved\\*."""
    out = {}
    if winreg is None:
        return out
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as k:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, idx)
                    idx += 1
                    if isinstance(val, (bytes, bytearray)) and len(val) >= 1:
                        # Even first byte (0x02, 0x06, 0x00) = Enabled; odd (0x03, 0x01, 0x07) = Disabled
                        out[name.lower()] = (val[0] % 2) == 0
                except OSError:
                    break
    except OSError:
        pass
    return out


def _set_hkcu_approved(subkey: str, name: str, enabled: bool) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_BINARY, _make_approved_bytes(enabled))


def _list_logon_scheduled_tasks() -> list:
    """Enumerate non-Microsoft logon/boot scheduled tasks (both Ready and Disabled)."""
    ps = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "$tasks = Get-ScheduledTask | Where-Object { "
        "  $_.TaskPath -notlike '\\Microsoft\\*' -and "
        "  ($_.Triggers | Where-Object { $_.CimClass.CimClassName -match 'Logon|Boot' }) "
        "}; "
        "$out = @(); "
        "foreach ($t in $tasks) { "
        "  $exec = ($t.Actions | ForEach-Object { ($_.Execute + ' ' + $_.Arguments).Trim() }) -join '; '; "
        "  if (-not $exec -or $exec -match '^by user disabled$') { continue }; "
        "  $out += [PSCustomObject]@{ "
        "    name = [string]$t.TaskName; "
        "    task_path = [string]$t.TaskPath; "
        "    state = [string]$t.State; "
        "    command = [string]$exec "
        "  } "
        "}; "
        "$out | ConvertTo-Json -Compress"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
        )
        raw = (r.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed = [parsed]
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def list_startup_items() -> dict:
    items = []
    seen_hkcu = set()
    backup = _load_json_safe(STARTUP_BACKUP_PATH, {})
    if not isinstance(backup, dict):
        backup = {}
    custom_added = set(backup.get("_custom_added", [])) if isinstance(backup.get("_custom_added"), list) else set()

    if winreg is not None:
        hkcu_approved = _read_approved_map(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_RUN)
        folder_approved = _read_approved_map(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_FOLDER)
        hklm_approved = _read_approved_map(winreg.HKEY_LOCAL_MACHINE, STARTUP_APPROVED_RUN)
        hklm32_approved = _read_approved_map(winreg.HKEY_LOCAL_MACHINE, STARTUP_APPROVED_RUN32)

        # 1. HKCU\...\Run (merged with official StartupApproved\Run state)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, HKCU_RUN_SUBKEY, 0, winreg.KEY_READ) as key:
                idx = 0
                while True:
                    try:
                        name, val, _ = winreg.EnumValue(key, idx)
                        idx += 1
                        seen_hkcu.add(name.lower())
                        is_enabled = hkcu_approved.get(name.lower(), True)
                        items.append(
                            {
                                "id": f"hkcu_run|{name}",
                                "kind": "hkcu_run",
                                "name": name,
                                "command": str(val),
                                "task_path": "",
                                "scope": "user",
                                "scope_label": "当前用户 · 注册表",
                                "enabled": is_enabled,
                                "can_toggle": True,
                                "can_delete": name in custom_added,
                                "needs_admin": False,
                                "is_self": name == "DocGuardDesktopTray",
                                "is_custom": name in custom_added,
                            }
                        )
                    except OSError:
                        break
        except OSError:
            pass

        # Legacy backup entries previously deleted from HKCU\Run (keep 1-click restorable)
        for name, info in backup.items():
            if name.startswith("_") or name.lower() in seen_hkcu:
                continue
            cmd = info.get("command", "") if isinstance(info, dict) else str(info)
            items.append(
                {
                    "id": f"hkcu_run|{name}",
                    "kind": "hkcu_run",
                    "name": name,
                    "command": cmd,
                    "task_path": "",
                    "scope": "user",
                    "scope_label": "当前用户 · 注册表（已备份）",
                    "enabled": False,
                    "can_toggle": True,
                    "can_delete": True,
                    "needs_admin": False,
                    "is_self": name == "DocGuardDesktopTray",
                    "is_custom": name in custom_added,
                }
            )

        # 2. Startup Folder (%APPDATA%\...\Startup)
        startup_dir = Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup"
        if startup_dir.exists():
            for f in sorted(startup_dir.iterdir()):
                if not f.is_file() or f.name.lower() == "desktop.ini":
                    continue
                is_enabled = folder_approved.get(f.name.lower(), True)
                items.append(
                    {
                        "id": f"startup_folder|{f.name}",
                        "kind": "startup_folder",
                        "name": f.stem,
                        "file_name": f.name,
                        "command": str(f),
                        "task_path": "",
                        "scope": "folder",
                        "scope_label": "启动文件夹",
                        "enabled": is_enabled,
                        "can_toggle": True,
                        "can_delete": False,
                        "needs_admin": False,
                        "is_self": False,
                        "is_custom": False,
                    }
                )

        # 3. Non-Microsoft Logon/Boot Scheduled Tasks
        for t in _list_logon_scheduled_tasks():
            tname = str(t.get("name", "")).strip()
            tpath = str(t.get("task_path", "\\")).strip() or "\\"
            state = str(t.get("state", "")).strip()
            cmd = str(t.get("command", "")).strip()
            if not tname:
                continue
            is_enabled = state.lower() != "disabled"
            items.append(
                {
                    "id": f"scheduled_task|{tpath}{tname}",
                    "kind": "scheduled_task",
                    "name": tname,
                    "command": cmd,
                    "task_path": tpath,
                    "scope": "task",
                    "scope_label": "计划任务 · 登录自启",
                    "enabled": is_enabled,
                    "can_toggle": True,
                    "can_delete": False,
                    "needs_admin": False,
                    "is_self": False,
                    "is_custom": False,
                }
            )

        # 4. HKLM\...\Run (64-bit & 32-bit, UAC-assisted toggle via StartupApproved)
        for kind, subkey, app_map, label in (
            ("hklm_run", HKLM_RUN_SUBKEY, hklm_approved, "系统全局 · 注册表"),
            ("hklm_run32", HKLM_RUN32_SUBKEY, hklm32_approved, "系统全局(32位)"),
        ):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey, 0, winreg.KEY_READ) as key:
                    idx = 0
                    while True:
                        try:
                            name, val, _ = winreg.EnumValue(key, idx)
                            idx += 1
                            is_enabled = app_map.get(name.lower(), True)
                            items.append(
                                {
                                    "id": f"{kind}|{name}",
                                    "kind": kind,
                                    "name": name,
                                    "command": str(val),
                                    "task_path": "",
                                    "scope": "system",
                                    "scope_label": label,
                                    "enabled": is_enabled,
                                    "can_toggle": True,
                                    "can_delete": False,
                                    "needs_admin": True,
                                    "is_self": False,
                                    "is_custom": False,
                                }
                            )
                        except OSError:
                            break
            except OSError:
                pass

    order = {"user": 0, "folder": 1, "task": 2, "system": 3}
    items.sort(key=lambda x: (order.get(x["scope"], 9), 0 if x["enabled"] else 1, x["name"].lower()))
    return {"items": items}


def toggle_startup_item(item_or_name, enabled: bool) -> dict:
    if winreg is None:
        raise RuntimeError("当前平台不支持 Windows 注册表操作。")

    if isinstance(item_or_name, dict):
        kind = str(item_or_name.get("kind", "hkcu_run")).strip()
        name = str(item_or_name.get("name", "")).strip()
        file_name = str(item_or_name.get("file_name", "")).strip()
        task_path = str(item_or_name.get("task_path", "\\")).strip() or "\\"
    else:
        kind = "hkcu_run"
        name = str(item_or_name or "").strip()
        file_name = ""
        task_path = "\\"

    if not name:
        raise ValueError("开机启动项名称不能为空。")

    backup = _load_json_safe(STARTUP_BACKUP_PATH, {})
    if not isinstance(backup, dict):
        backup = {}

    if kind == "hkcu_run":
        if not enabled:
            # Official Task Manager anti-resurrection lock: write 03 to StartupApproved\Run
            # Keep the value in HKCU\Run (or if missing, still write lock) so even if app re-writes Run, Windows blocks it!
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, HKCU_RUN_SUBKEY, 0, winreg.KEY_READ) as key:
                    val, _ = winreg.QueryValueEx(key, name)
                    backup[name] = {
                        "command": str(val),
                        "disabled_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    _save_json_safe(STARTUP_BACKUP_PATH, backup)
            except OSError:
                pass
            _set_hkcu_approved(STARTUP_APPROVED_RUN, name, False)
            return {
                "ok": True,
                "message": f"已为「{name}」写入系统级禁用锁（StartupApproved），软件重写注册表也无法自启复活。",
                **list_startup_items(),
            }
        else:
            # Ensure Run value exists (restore from legacy backup if previously deleted)
            has_run = False
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, HKCU_RUN_SUBKEY, 0, winreg.KEY_READ) as key:
                    winreg.QueryValueEx(key, name)
                    has_run = True
            except OSError:
                pass
            if not has_run:
                info = backup.get(name)
                if not info:
                    raise ValueError(f"未找到「{name}」的还原备份。")
                cmd = info.get("command", "") if isinstance(info, dict) else str(info)
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, HKCU_RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.SetValueEx(key, name, 0, winreg.REG_SZ, cmd)
            _set_hkcu_approved(STARTUP_APPROVED_RUN, name, True)
            backup.pop(name, None)
            _save_json_safe(STARTUP_BACKUP_PATH, backup)
            return {"ok": True, "message": f"已恢复开机自启「{name}」", **list_startup_items()}

    if kind == "startup_folder":
        target_fn = file_name or name
        _set_hkcu_approved(STARTUP_APPROVED_FOLDER, target_fn, enabled)
        msg = f"已恢复启动文件夹项「{name}」" if enabled else f"已禁用启动文件夹项「{name}」（不删除原快捷方式，随时可恢复）"
        return {"ok": True, "message": msg, **list_startup_items()}

    if kind == "scheduled_task":
        safe_name = name.replace("'", "''")
        safe_path = task_path.replace("'", "''")
        cmdlet = "Enable-ScheduledTask" if enabled else "Disable-ScheduledTask"
        ps = f"{cmdlet} -TaskName '{safe_name}' -TaskPath '{safe_path}' -ErrorAction Stop | Out-Null"
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=CREATE_NO_WINDOW,
            timeout=15,
        )
        if r.returncode != 0:
            # Automatically elevate via UAC for admin-owned tasks (e.g. Clash Verge)
            ok, err = _run_elevated_powershell(ps)
            if not ok:
                raise RuntimeError(f"修改计划任务「{name}」需要管理员确认：{err}")
        msg = f"已启用登录计划任务「{name}」" if enabled else f"已禁用登录计划任务「{name}」（下次开机不再自动拉起）"
        return {"ok": True, "message": msg, **list_startup_items()}

    if kind in ("hklm_run", "hklm_run32"):
        sub = STARTUP_APPROVED_RUN if kind == "hklm_run" else STARTUP_APPROVED_RUN32
        hex_str = _make_approved_bytes(enabled).hex()
        safe_reg = f"HKLM\\{sub}".replace("'", "''")
        safe_name = name.replace("'", "''")
        ps = f"reg.exe add '{safe_reg}' /v '{safe_name}' /t REG_BINARY /d {hex_str} /f"
        ok, err = _run_elevated_powershell(ps)
        if not ok:
            raise RuntimeError(f"修改系统全局自启项需要管理员确认：{err}")
        msg = f"已恢复系统全局自启「{name}」" if enabled else f"已禁用系统全局自启「{name}」（StartupApproved 禁用锁）"
        return {"ok": True, "message": msg, **list_startup_items()}

    raise ValueError(f"不支持的开机自启来源类型：{kind}")


def add_startup_item(name: str, exe_path: str, args: str = "") -> dict:
    """Manually add a user-selected program (.exe/.bat/.cmd/.pyw/.lnk) to HKCU startup."""
    if winreg is None:
        raise RuntimeError("当前平台不支持 Windows 注册表操作。")
    raw_path = (exe_path or "").strip().strip('"')
    if not raw_path:
        raise ValueError("请选择要设为开机自启的程序路径。")
    p = Path(raw_path)
    if not p.exists() or not p.is_file():
        raise ValueError(f"文件不存在：{raw_path}")

    clean_name = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip()) or p.stem
    extra_args = (args or "").strip()

    ext = p.suffix.lower()
    if ext == ".pyw":
        py_exe = Path(sys.executable)
        pyw = py_exe.with_name("pythonw.exe")
        runner = str(pyw if pyw.exists() else py_exe)
        cmd = f'"{runner}" "{p.resolve()}"'
    elif ext == ".py":
        cmd = f'"{sys.executable}" "{p.resolve()}"'
    else:
        cmd = f'"{p.resolve()}"'
    if extra_args:
        cmd = f"{cmd} {extra_args}"

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, HKCU_RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, clean_name, 0, winreg.REG_SZ, cmd)
    _set_hkcu_approved(STARTUP_APPROVED_RUN, clean_name, True)

    backup = _load_json_safe(STARTUP_BACKUP_PATH, {})
    if not isinstance(backup, dict):
        backup = {}
    custom = backup.get("_custom_added", [])
    if not isinstance(custom, list):
        custom = []
    if clean_name not in custom:
        custom.append(clean_name)
    backup["_custom_added"] = custom
    backup.pop(clean_name, None)
    _save_json_safe(STARTUP_BACKUP_PATH, backup)

    return {
        "ok": True,
        "message": f"已添加开机自启程序「{clean_name}」，下次开机将自动启动。",
        **list_startup_items(),
    }


def delete_startup_item(name: str) -> dict:
    """Remove a manually added or backed-up HKCU startup item cleanly."""
    if winreg is None:
        raise RuntimeError("当前平台不支持 Windows 注册表操作。")
    name = (name or "").strip()
    if not name or name == "DocGuardDesktopTray":
        raise ValueError("不支持移除该受保护自启项。")

    for sub in (HKCU_RUN_SUBKEY, STARTUP_APPROVED_RUN):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, name)
        except OSError:
            pass

    backup = _load_json_safe(STARTUP_BACKUP_PATH, {})
    if isinstance(backup, dict):
        backup.pop(name, None)
        if isinstance(backup.get("_custom_added"), list):
            backup["_custom_added"] = [x for x in backup["_custom_added"] if x != name]
        _save_json_safe(STARTUP_BACKUP_PATH, backup)

    return {"ok": True, "message": f"已彻底移除开机自启项「{name}」", **list_startup_items()}


# =====================================================================
# 5. CONTEXT MENU CLEANER (100% REVERSIBLE: LegacyDisable + Blocked CLSID)
# =====================================================================
CTX_SHELL_TARGETS = [
    ("文件右键", r"Software\Classes\*\shell"),
    ("文件夹右键", r"Software\Classes\Directory\shell"),
    ("桌面/空白处右键", r"Software\Classes\Directory\Background\shell"),
    ("所有对象右键", r"Software\Classes\AllFilesystemObjects\shell"),
]

CTX_SHELLEX_TARGETS = [
    ("文件右键扩展", r"Software\Classes\*\shellex\ContextMenuHandlers"),
    ("文件夹右键扩展", r"Software\Classes\Directory\shellex\ContextMenuHandlers"),
    ("桌面/空白处扩展", r"Software\Classes\Directory\Background\shellex\ContextMenuHandlers"),
    ("所有对象扩展", r"Software\Classes\AllFilesystemObjects\shellex\ContextMenuHandlers"),
]

SHELLEX_BLOCKED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Shell Extensions\Blocked"


def _read_reg_str(key, value_name: str = "") -> str:
    try:
        val, _ = winreg.QueryValueEx(key, value_name)
        return str(val).strip()
    except OSError:
        return ""


def _resolve_clsid_info(clsid: str) -> tuple:
    """Resolve friendly name & DLL path for a COM CLSID (read-only)."""
    if not clsid or not clsid.startswith("{"):
        return "", ""
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for prefix in (r"Software\Classes\CLSID", r"Software\Classes\WOW6432Node\CLSID"):
            try:
                with winreg.OpenKey(hive, f"{prefix}\\{clsid}", 0, winreg.KEY_READ) as ck:
                    desc = _read_reg_str(ck, "")
                    dll = ""
                    try:
                        with winreg.OpenKey(ck, "InprocServer32", 0, winreg.KEY_READ) as ik:
                            dll = _read_reg_str(ik, "")
                    except OSError:
                        pass
                    if desc or dll:
                        return desc, dll
            except OSError:
                continue
    return "", ""


def _is_microsoft_system_binary(path_str: str) -> bool:
    low = (path_str or "").lower()
    if not low:
        return False
    return (
        "\\windows\\system32\\" in low
        or "\\windows\\syswow64\\" in low
        or "%systemroot%\\system32\\" in low
        or "%systemroot%\\syswow64\\" in low
        or "\\windows\\explorer.exe" in low
        or "shell32.dll" in low
        or "twext.dll" in low
        or "windows.storage.dll" in low
        or "workfolderscontrol.dll" in low
    )


def _get_blocked_clsids() -> set:
    blocked = set()
    if winreg is None:
        return blocked
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SHELLEX_BLOCKED_KEY, 0, winreg.KEY_READ) as k:
            idx = 0
            while True:
                try:
                    name, _, _ = winreg.EnumValue(k, idx)
                    idx += 1
                    blocked.add(name.strip().upper())
                except OSError:
                    break
    except OSError:
        pass
    return blocked


def list_context_menu_items() -> dict:
    if winreg is None:
        return {"items": []}

    items = []
    blocked_clsids = _get_blocked_clsids()
    seen_ids = set()

    # 1. Scan shell\* command entries (HKCU & HKLM)
    for hive_name, hive in (("HKCU", winreg.HKEY_CURRENT_USER), ("HKLM", winreg.HKEY_LOCAL_MACHINE)):
        for loc_label, subkey in CTX_SHELL_TARGETS:
            try:
                with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as parent:
                    idx = 0
                    while True:
                        try:
                            verb = winreg.EnumKey(parent, idx)
                            idx += 1
                        except OSError:
                            break
                        if verb.lower() in BUILTIN_SHELL_VERBS:
                            continue
                        full_sub = f"{subkey}\\{verb}"
                        try:
                            with winreg.OpenKey(hive, full_sub, 0, winreg.KEY_READ) as vk:
                                label = _read_reg_str(vk, "MUIVerb") or _read_reg_str(vk, "") or verb
                                # Skip raw @dll,-id Windows internal verbs without third-party command
                                icon = _read_reg_str(vk, "Icon")
                                cmd = ""
                                try:
                                    with winreg.OpenKey(vk, "command", 0, winreg.KEY_READ) as ck:
                                        cmd = _read_reg_str(ck, "")
                                except OSError:
                                    pass
                                if _is_microsoft_system_binary(cmd) and not icon:
                                    continue
                                if label.startswith("@") and (
                                    "shell32.dll" in label.lower()
                                    or "windows." in label.lower()
                                    or "system32\\" in label.lower()
                                    or "syswow64\\" in label.lower()
                                ):
                                    continue
                                has_legacy_disable = False
                                try:
                                    winreg.QueryValueEx(vk, "LegacyDisable")
                                    has_legacy_disable = True
                                except OSError:
                                    pass
                        except OSError:
                            continue

                        item_id = f"shell|{hive_name}|{full_sub}"
                        if item_id in seen_ids:
                            continue
                        seen_ids.add(item_id)
                        items.append(
                            {
                                "id": item_id,
                                "kind": "shell",
                                "hive": hive_name,
                                "reg_path": full_sub,
                                "clsid": "",
                                "location": loc_label,
                                "name": label.replace("&", ""),
                                "key_name": verb,
                                "detail": cmd or icon or full_sub,
                                "enabled": not has_legacy_disable,
                                "needs_admin": hive_name == "HKLM",
                            }
                        )
            except OSError:
                continue

    # 2. Scan shellex\ContextMenuHandlers COM extensions (HKCU & HKLM)
    # Note: Windows Shell Extensions\Blocked in HKCU can block BOTH HKCU and HKLM COM handlers with zero admin prompt!
    seen_clsid_loc = set()
    for hive_name, hive in (("HKCU", winreg.HKEY_CURRENT_USER), ("HKLM", winreg.HKEY_LOCAL_MACHINE)):
        for loc_label, subkey in CTX_SHELLEX_TARGETS:
            try:
                with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as parent:
                    idx = 0
                    while True:
                        try:
                            hname = winreg.EnumKey(parent, idx)
                            idx += 1
                        except OSError:
                            break
                        if hname.lower() in BUILTIN_SHELLEX_NAMES:
                            continue
                        full_sub = f"{subkey}\\{hname}"
                        try:
                            with winreg.OpenKey(hive, full_sub, 0, winreg.KEY_READ) as hk:
                                clsid = _read_reg_str(hk, "")
                        except OSError:
                            continue
                        if not clsid and hname.startswith("{") and hname.endswith("}"):
                            clsid = hname
                        if not clsid.startswith("{"):
                            continue

                        desc, dll = _resolve_clsid_info(clsid)
                        if _is_microsoft_system_binary(dll):
                            continue
                        dedup_key = (clsid.upper(), loc_label)
                        if dedup_key in seen_clsid_loc:
                            continue
                        seen_clsid_loc.add(dedup_key)

                        display = hname if not hname.startswith("{") else (desc or clsid)
                        if desc and desc.lower() != display.lower() and not hname.startswith("{"):
                            display = f"{display} ({desc})"

                        item_id = f"shellex|{clsid.upper()}"
                        items.append(
                            {
                                "id": item_id,
                                "kind": "shellex",
                                "hive": hive_name,
                                "reg_path": full_sub,
                                "clsid": clsid.upper(),
                                "location": loc_label,
                                "name": display,
                                "key_name": hname,
                                "detail": dll or clsid,
                                "enabled": clsid.upper() not in blocked_clsids,
                                "needs_admin": False,  # HKCU Shell Extensions\Blocked works without UAC!
                            }
                        )
            except OSError:
                continue

    items.sort(key=lambda x: (0 if not x["enabled"] else 1, x["location"], x["name"].lower()))
    return {"items": items}


def toggle_context_menu_item(item: dict, enabled: bool) -> dict:
    if winreg is None:
        raise RuntimeError("当前平台不支持 Windows 注册表操作。")
    kind = item.get("kind")
    backup = _load_json_safe(CTX_BACKUP_PATH, [])
    if not isinstance(backup, list):
        backup = []

    if kind == "shellex":
        clsid = str(item.get("clsid", "")).strip().upper()
        if not re.match(r"^\{[0-9A-F-]{36}\}$", clsid):
            raise ValueError("无效的 COM 扩展标识（CLSID）。")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SHELLEX_BLOCKED_KEY) as bk:
            if not enabled:
                winreg.SetValueEx(bk, clsid, 0, winreg.REG_SZ, f"Disabled by DocGuard ({item.get('name', '')})")
            else:
                try:
                    winreg.DeleteValue(bk, clsid)
                except FileNotFoundError:
                    pass
        backup.append(
            {
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "action": "enable" if enabled else "disable",
                "kind": "shellex",
                "name": item.get("name", ""),
                "clsid": clsid,
            }
        )
        _save_json_safe(CTX_BACKUP_PATH, backup[-200:])
        msg = (
            f"已无损屏蔽右键扩展「{item.get('name')}」（立即生效或重启资源管理器后生效，随时可恢复）"
            if not enabled
            else f"已恢复右键扩展「{item.get('name')}」"
        )
        return {"ok": True, "message": msg, **list_context_menu_items()}

    elif kind == "shell":
        hive_name = str(item.get("hive", "HKCU")).upper()
        reg_path = str(item.get("reg_path", "")).strip()
        if not reg_path.lower().startswith(r"software\classes\\"):
            raise ValueError("安全拦截：仅允许操作 Software\\Classes 下的右键菜单键。")

        if hive_name == "HKCU":
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_SET_VALUE) as k:
                if not enabled:
                    winreg.SetValueEx(k, "LegacyDisable", 0, winreg.REG_SZ, "")
                else:
                    try:
                        winreg.DeleteValue(k, "LegacyDisable")
                    except FileNotFoundError:
                        pass
        else:
            # HKLM shell entry requires UAC elevation (non-destructive LegacyDisable only!)
            full_reg = f"HKLM\\{reg_path}"
            safe_reg = full_reg.replace("'", "''")
            if not enabled:
                ps = f"reg.exe add '{safe_reg}' /v LegacyDisable /t REG_SZ /d '' /f"
            else:
                ps = f"reg.exe delete '{safe_reg}' /v LegacyDisable /f"
            ok, err = _run_elevated_powershell(ps)
            if not ok:
                raise RuntimeError(f"系统全局右键项修改需要管理员确认：{err}")

        backup.append(
            {
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "action": "enable" if enabled else "disable",
                "kind": "shell",
                "hive": hive_name,
                "reg_path": reg_path,
                "name": item.get("name", ""),
            }
        )
        _save_json_safe(CTX_BACKUP_PATH, backup[-200:])
        msg = (
            f"已无损隐藏右键菜单「{item.get('name')}」（使用官方 LegacyDisable 标志，随时可一键恢复）"
            if not enabled
            else f"已恢复右键菜单「{item.get('name')}」"
        )
        return {"ok": True, "message": msg, **list_context_menu_items()}

    raise ValueError("未知的右键菜单类型。")


# =====================================================================
# 6. NETWORK DIAGNOSTICS, REAL SPEEDTEST & OPTIMIZER
# =====================================================================
INET_SETTINGS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def _get_proxy_status() -> dict:
    res = {"enabled": False, "server": "", "auto_config_url": ""}
    if winreg is None:
        return res
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET_SETTINGS_KEY, 0, winreg.KEY_READ) as k:
            try:
                en, _ = winreg.QueryValueEx(k, "ProxyEnable")
                res["enabled"] = bool(int(en))
            except OSError:
                pass
            res["server"] = _read_reg_str(k, "ProxyServer")
            res["auto_config_url"] = _read_reg_str(k, "AutoConfigURL")
    except OSError:
        pass
    return res


def get_network_status() -> dict:
    proxy = _get_proxy_status()
    adapters = []
    gateway = ""

    ps_cmd = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "$cfgs = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null }; "
        "$out = @(); "
        "foreach ($c in $cfgs) { "
        "  $na = Get-NetAdapter -InterfaceIndex $c.InterfaceIndex; "
        "  $out += [PSCustomObject]@{ "
        "    alias = $c.InterfaceAlias; "
        "    desc = $c.InterfaceDescription; "
        "    status = [string]$na.Status; "
        "    link_speed = [string]$na.LinkSpeed; "
        "    ipv4 = ($c.IPv4Address | Select-Object -ExpandProperty IPAddress) -join ', '; "
        "    gateway = ($c.IPv4DefaultGateway | Select-Object -ExpandProperty NextHop) -join ', '; "
        "    dns = ($c.DNSServer | Where-Object { $_.AddressFamily -eq 2 } | Select-Object -ExpandProperty ServerAddresses) -join ', ' "
        "  } "
        "}; "
        "$out | ConvertTo-Json -Compress"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
        )
        raw = (r.stdout or "").strip()
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                parsed = [parsed]
            if isinstance(parsed, list):
                adapters = parsed
                for a in adapters:
                    gw = str(a.get("gateway", "")).split(",")[0].strip()
                    if gw:
                        gateway = gw
                        break
    except Exception:
        pass

    return {
        "proxy": proxy,
        "adapters": adapters,
        "default_gateway": gateway,
        "checked_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _ping_host(host: str, count: int = 3) -> dict:
    if not host:
        return {"ok": False, "avg_ms": None, "loss_pct": 100}
    try:
        r = subprocess.run(
            ["ping", "-n", str(count), "-w", "1200", host],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=8,
        )
        # Decode cleanly across zh-CN GBK and UTF-8
        out = r.stdout.decode("gbk", errors="ignore")
        times = [int(m) for m in re.findall(r"(?:时间|time)[=<]\s*(\d+)\s*ms", out, re.IGNORECASE)]
        # Also treat <1ms as 1ms
        lt1 = len(re.findall(r"(?:时间|time)<\s*1\s*ms", out, re.IGNORECASE))
        if not times and lt1:
            times = [1] * lt1
        if times:
            avg_ms = round(sum(times) / len(times), 1)
            loss_pct = round(max(0, (count - len(times)) / count * 100.0))
            return {"ok": True, "avg_ms": avg_ms, "loss_pct": loss_pct}
        return {"ok": False, "avg_ms": None, "loss_pct": 100}
    except Exception:
        return {"ok": False, "avg_ms": None, "loss_pct": 100}


def _tcp_probe(host: str, port: int = 443, timeout: float = 3.0) -> dict:
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {"ok": True, "avg_ms": ms, "loss_pct": 0}
    except Exception:
        return {"ok": False, "avg_ms": None, "loss_pct": 100}


def _measure_download_speed(duration_sec: float = 5.5) -> dict:
    """Stream-download from fast public CDN endpoints into RAM and discard (zero disk writes)."""
    endpoints = [
        ("清华开源镜像 (国内高速)", "https://mirrors.tuna.tsinghua.edu.cn/ubuntu-releases/24.04.2/ubuntu-24.04.2-live-server-amd64.iso"),
        ("阿里云镜像 (国内高速)", "https://mirrors.aliyun.com/ubuntu-releases/24.04.2/ubuntu-24.04.2-live-server-amd64.iso"),
        ("Cloudflare 测速节点", "https://speed.cloudflare.com/__down?bytes=50000000"),
    ]
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DocGuardSpeedTest/1.0"}

    for label, url in endpoints:
        try:
            req = urllib.request.Request(url, headers=headers)
            t_start = None
            total_bytes = 0
            with urllib.request.urlopen(req, timeout=6) as resp:
                t_start = time.perf_counter()
                while True:
                    chunk = resp.read(131072)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    elapsed = time.perf_counter() - t_start
                    if elapsed >= duration_sec or total_bytes >= 80 * 1024 * 1024:
                        break
            elapsed = max(0.1, time.perf_counter() - (t_start or time.perf_counter()))
            if total_bytes > 100_000:
                mbs = round(total_bytes / elapsed / (1024 * 1024), 2)
                mbps = round(total_bytes * 8.0 / elapsed / 1_000_000.0, 1)
                return {
                    "ok": True,
                    "source": label,
                    "download_mbps": mbps,
                    "download_mbs": mbs,
                    "transferred_mb": round(total_bytes / (1024 * 1024), 1),
                    "elapsed_sec": round(elapsed, 1),
                }
        except Exception:
            continue

    return {
        "ok": False,
        "source": "所有测速节点暂不可达",
        "download_mbps": 0.0,
        "download_mbs": 0.0,
        "transferred_mb": 0.0,
        "elapsed_sec": 0.0,
    }


def run_network_speedtest() -> dict:
    status = get_network_status()
    gw = status.get("default_gateway", "")

    targets = []
    if gw:
        targets.append(("本地路由器网关", gw, "ping"))
    targets.extend(
        [
            ("阿里公共 DNS", "223.5.5.5", "ping"),
            ("腾讯公共 DNS", "119.29.29.29", "ping"),
            ("百度国内连通性", "www.baidu.com", "tcp"),
            ("GitHub 国际节点", "github.com", "tcp"),
        ]
    )

    probes = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        fut_map = {}
        for name, host, method in targets:
            fn = _ping_host if method == "ping" else _tcp_probe
            fut_map[ex.submit(fn, host)] = (name, host, method)
        speed_fut = ex.submit(_measure_download_speed, 5.0)

        for fut, (name, host, method) in fut_map.items():
            res = fut.result()
            probes.append({"name": name, "host": host, "method": method, **res})
        speed = speed_fut.result()

    # Keep consistent order
    order_map = {t[0]: idx for idx, t in enumerate(targets)}
    probes.sort(key=lambda x: order_map.get(x["name"], 99))

    # Build plain-Chinese actionable diagnosis
    tips = []
    if status["proxy"]["enabled"]:
        tips.append(f"检测到系统代理已开启（{status['proxy']['server'] or 'PAC 自动脚本'}）：若网页打不开或测速异常，可尝试点击「关闭异常系统代理」。")
    gw_p = next((p for p in probes if p["name"] == "本地路由器网关"), None)
    if gw_p and gw_p["ok"] and gw_p["avg_ms"] and gw_p["avg_ms"] > 20:
        tips.append(f"到路由器网关延迟偏高（{gw_p['avg_ms']} ms），建议检查 Wi-Fi 信号干扰或靠近路由器 / 改用 5GHz 频段。")
    ali_p = next((p for p in probes if p["host"] == "223.5.5.5"), None)
    if ali_p and ali_p["ok"] and ali_p["avg_ms"] and ali_p["avg_ms"] < 40 and speed["ok"]:
        tips.append(f"国内网络链路健康（阿里 DNS {ali_p['avg_ms']} ms，实测下载约 {speed['download_mbps']} Mbps / {speed['download_mbs']} MB/s）。")
    elif not speed["ok"]:
        tips.append("下载测速节点暂时不可达，建议先点击「刷新 DNS 缓存」或检查当前代理/防火墙设置。")

    return {
        "status": status,
        "probes": probes,
        "speed": speed,
        "tips": tips,
        "tested_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def optimize_network(action: str, dns_preset: str = "mixed") -> dict:
    action = (action or "").strip().lower()

    if action == "flush_dns":
        r = subprocess.run(
            ["ipconfig", "/flushdns"],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
        )
        out = r.stdout.decode("gbk", errors="ignore").strip()
        if r.returncode != 0:
            raise RuntimeError(f"刷新 DNS 失败：{out}")
        return {"ok": True, "message": "已成功刷新本地 Windows DNS 解析缓存。", "status": get_network_status()}

    if action == "clear_proxy":
        if winreg is None:
            raise RuntimeError("当前平台不支持注册表操作。")
        prev = _get_proxy_status()
        _save_json_safe(
            NET_BACKUP_PATH,
            {"saved_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "proxy": prev},
        )
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET_SETTINGS_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 0)
            try:
                winreg.DeleteValue(k, "AutoConfigURL")
            except FileNotFoundError:
                pass
        # Notify WinINet of proxy change
        try:
            wininet = ctypes.windll.wininet
            wininet.InternetSetOptionW(0, 39, 0, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
            wininet.InternetSetOptionW(0, 37, 0, 0)  # INTERNET_OPTION_REFRESH
        except Exception:
            pass
        return {"ok": True, "message": "已关闭系统代理并刷新网络设置（原代理地址已自动备份）。", "status": get_network_status()}

    if action == "set_dns":
        presets = {
            "mixed": ("阿里 + 腾讯双高速 DNS (223.5.5.5 / 119.29.29.29)", ["223.5.5.5", "119.29.29.29"]),
            "alidns": ("阿里公共 DNS (223.5.5.5 / 223.6.6.6)", ["223.5.5.5", "223.6.6.6"]),
            "dnspod": ("腾讯 DNSPod (119.29.29.29 / 119.28.28.28)", ["119.29.29.29", "119.28.28.28"]),
            "dhcp": ("恢复自动获取 DNS (DHCP)", []),
        }
        if dns_preset not in presets:
            raise ValueError("不支持的 DNS 预设。")
        label, servers = presets[dns_preset]
        if servers:
            srv_list = ",".join(f"'{s}'" for s in servers)
            ps = (
                "$cfgs = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null }\n"
                "foreach ($c in $cfgs) {\n"
                f"  Set-DnsClientServerAddress -InterfaceIndex $c.InterfaceIndex -ServerAddresses @({srv_list})\n"
                "}\n"
                "ipconfig /flushdns | Out-Null\n"
            )
        else:
            ps = (
                "$cfgs = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null }\n"
                "foreach ($c in $cfgs) {\n"
                "  Set-DnsClientServerAddress -InterfaceIndex $c.InterfaceIndex -ResetServerAddresses\n"
                "}\n"
                "ipconfig /flushdns | Out-Null\n"
            )
        ok, err = _run_elevated_powershell(ps)
        if not ok:
            raise RuntimeError(f"修改 DNS 需要管理员权限：{err}")
        return {"ok": True, "message": f"已为活跃网卡切换为：{label}，并刷新 DNS 缓存。", "status": get_network_status()}

    if action == "reset_winsock":
        ps = "netsh winsock reset\nipconfig /flushdns\n"
        ok, err = _run_elevated_powershell(ps)
        if not ok:
            raise RuntimeError(f"重置 Winsock 需要管理员权限：{err}")
        return {"ok": True, "message": "已重置 Windows Winsock 网络协议栈并刷新 DNS（建议重启电脑使底层协议完全生效）。", "status": get_network_status()}

    raise ValueError(f"不支持的网络优化操作：{action}")


# =====================================================================
# 7. SAFE ORPHAN REGISTRY CLEANER (4 STRICT DETERMINISTIC CATEGORIES + .REG BACKUP)
# =====================================================================
MUICACHE_SUBKEY = r"Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache"
SYSTEM_SKIP_EXES = {
    "msiexec.exe",
    "rundll32.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "conhost.exe",
    "regsvr32.exe",
    "explorer.exe",
    "wscript.exe",
    "cscript.exe",
    "svchost.exe",
    "taskhostw.exe",
    "schtasks.exe",
}


def _extract_target_exe(raw_cmd: str) -> str:
    """Extract an absolute Windows executable/script path from a command line or icon string."""
    s = os.path.expandvars((raw_cmd or "").strip())
    if not s:
        return ""
    if s.startswith("@"):
        return ""
    # Quoted path first
    m = re.match(r'^"([A-Za-z]:\\[^"]+)"', s)
    if m:
        cand = m.group(1).strip()
    else:
        # Unquoted path up to known executable extension
        m2 = re.match(r'^([A-Za-z]:\\[^\r\n"]+?\.(:?exe|bat|cmd|pyw|vbs|msi|dll|lnk|com))(?:\s|,|$)', s, re.IGNORECASE)
        if not m2:
            m2 = re.match(r'^([A-Za-z]:\\[^\r\n"]+?\.(?:exe|bat|cmd|pyw|vbs|msi|dll|lnk|com))(?:\s|,|$)', s, re.IGNORECASE)
        cand = m2.group(1).strip() if m2 else ""
    if not cand:
        return ""
    # Strip trailing icon index like ,0
    cand = re.sub(r",-?\d+$", "", cand).strip()
    low = cand.lower()
    base = os.path.basename(low)
    if base in SYSTEM_SKIP_EXES:
        return ""
    if "\\windows\\system32\\" in low or "\\windows\\syswow64\\" in low or "\\windows\\winsxs\\" in low:
        return ""
    return cand


def _reg_escape_str(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace('"', '\\"')


def scan_orphan_registry() -> dict:
    """Strictly read-only scan of 4 safe orphan registry categories whose target files no longer exist."""
    if winreg is None:
        return {"items": [], "counts": {}}

    items = []
    seen = set()

    # Category 1A: Orphaned HKCU\Run entries (target file missing)
    active_hkcu_run = set()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, HKCU_RUN_SUBKEY, 0, winreg.KEY_READ) as k:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, idx)
                    idx += 1
                    active_hkcu_run.add(name.lower())
                    exe = _extract_target_exe(str(val))
                    if exe and not os.path.exists(exe):
                        iid = f"reg_val|HKCU|{HKCU_RUN_SUBKEY}|{name}"
                        if iid not in seen:
                            seen.add(iid)
                            items.append(
                                {
                                    "id": iid,
                                    "category": "orphan_startup",
                                    "category_label": "失效开机自启",
                                    "op_type": "delete_value",
                                    "hive": "HKCU",
                                    "reg_path": HKCU_RUN_SUBKEY,
                                    "value_name": name,
                                    "raw_value": str(val),
                                    "name": name,
                                    "missing_target": exe,
                                    "reason": "启动程序文件已不存在（卸载残留）",
                                    "needs_admin": False,
                                }
                            )
                except OSError:
                    break
    except OSError:
        pass

    # Category 1B: Orphaned StartupApproved\Run entries (not in HKCU\Run AND not in our backup)
    backup = _load_json_safe(STARTUP_BACKUP_PATH, {})
    backup_keys = {k.lower() for k in backup.keys() if not k.startswith("_")} if isinstance(backup, dict) else set()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_RUN, 0, winreg.KEY_READ) as k:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, idx)
                    idx += 1
                    low = name.lower()
                    if low not in active_hkcu_run and low not in backup_keys:
                        iid = f"reg_val|HKCU|{STARTUP_APPROVED_RUN}|{name}"
                        if iid not in seen:
                            seen.add(iid)
                            items.append(
                                {
                                    "id": iid,
                                    "category": "orphan_startup",
                                    "category_label": "失效自启残留锁",
                                    "op_type": "delete_value",
                                    "hive": "HKCU",
                                    "reg_path": STARTUP_APPROVED_RUN,
                                    "value_name": name,
                                    "raw_value": val.hex() if isinstance(val, (bytes, bytearray)) else str(val),
                                    "name": name,
                                    "missing_target": f"HKCU\\...\\StartupApproved\\Run\\{name}",
                                    "reason": "原软件已卸载，StartupApproved 仍留有孤儿记录",
                                    "needs_admin": False,
                                }
                            )
                except OSError:
                    break
    except OSError:
        pass

    # Category 1C: Orphaned non-Microsoft logon scheduled tasks whose target exe no longer exists
    for t in _list_logon_scheduled_tasks():
        tname = str(t.get("name", "")).strip()
        tpath = str(t.get("task_path", "\\")).strip() or "\\"
        cmd = str(t.get("command", "")).strip()
        if not tname:
            continue
        exe = _extract_target_exe(cmd)
        if exe and not os.path.exists(exe):
            iid = f"sched_task|{tpath}{tname}"
            if iid not in seen:
                seen.add(iid)
                items.append(
                    {
                        "id": iid,
                        "category": "orphan_startup",
                        "category_label": "失效登录计划任务",
                        "op_type": "delete_task",
                        "hive": "TASK",
                        "reg_path": tpath,
                        "value_name": tname,
                        "raw_value": cmd,
                        "name": tname,
                        "missing_target": exe,
                        "reason": "计划任务指向的可执行文件已不存在",
                        "needs_admin": True,
                    }
                )

    # Category 2: Orphaned Uninstall entries (HKCU & HKLM 64/32)
    uninstall_roots = [
        ("HKCU", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall", False),
        ("HKLM", winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall", True),
        ("HKLM", winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", True),
    ]
    for hive_name, hive, sub_root, needs_adm in uninstall_roots:
        try:
            with winreg.OpenKey(hive, sub_root, 0, winreg.KEY_READ) as parent:
                idx = 0
                while True:
                    try:
                        sk = winreg.EnumKey(parent, idx)
                        idx += 1
                    except OSError:
                        break
                    full_sub = f"{sub_root}\\{sk}"
                    try:
                        with winreg.OpenKey(hive, full_sub, 0, winreg.KEY_READ) as vk:
                            disp = _read_reg_str(vk, "DisplayName")
                            if not disp:
                                continue
                            # Skip Windows / Microsoft system packages
                            pub = _read_reg_str(vk, "Publisher").lower()
                            if "microsoft" in pub or _read_reg_str(vk, "SystemComponent") == "1":
                                continue
                            uninst = _read_reg_str(vk, "UninstallString")
                            inst_loc = _read_reg_str(vk, "InstallLocation")
                            exe = _extract_target_exe(uninst)
                            if not exe or os.path.exists(exe):
                                continue
                            if inst_loc and os.path.exists(os.path.expandvars(inst_loc)):
                                continue
                            iid = f"reg_key|{hive_name}|{full_sub}"
                            if iid not in seen:
                                seen.add(iid)
                                items.append(
                                    {
                                        "id": iid,
                                        "category": "orphan_uninstall",
                                        "category_label": "失效卸载残留项",
                                        "op_type": "delete_key",
                                        "hive": hive_name,
                                        "reg_path": full_sub,
                                        "value_name": "",
                                        "raw_value": uninst,
                                        "name": disp,
                                        "missing_target": exe,
                                        "reason": "卸载程序与安装目录均已不存在（幽灵软件条目）",
                                        "needs_admin": needs_adm,
                                    }
                                )
                    except OSError:
                        continue
        except OSError:
            continue

    # Category 3: Orphaned 3rd-party context menu shell keys whose command exe no longer exists
    for hive_name, hive, needs_adm in (("HKCU", winreg.HKEY_CURRENT_USER, False), ("HKLM", winreg.HKEY_LOCAL_MACHINE, True)):
        for loc_label, subkey in CTX_SHELL_TARGETS:
            try:
                with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as parent:
                    idx = 0
                    while True:
                        try:
                            verb = winreg.EnumKey(parent, idx)
                            idx += 1
                        except OSError:
                            break
                        if verb.lower() in BUILTIN_SHELL_VERBS:
                            continue
                        full_sub = f"{subkey}\\{verb}"
                        try:
                            with winreg.OpenKey(hive, full_sub, 0, winreg.KEY_READ) as vk:
                                label = _read_reg_str(vk, "MUIVerb") or _read_reg_str(vk, "") or verb
                                cmd = ""
                                try:
                                    with winreg.OpenKey(vk, "command", 0, winreg.KEY_READ) as ck:
                                        cmd = _read_reg_str(ck, "")
                                except OSError:
                                    continue
                                exe = _extract_target_exe(cmd)
                                if exe and not os.path.exists(exe):
                                    iid = f"reg_key|{hive_name}|{full_sub}"
                                    if iid not in seen:
                                        seen.add(iid)
                                        items.append(
                                            {
                                                "id": iid,
                                                "category": "orphan_context_menu",
                                                "category_label": "失效右键菜单残留",
                                                "op_type": "delete_key",
                                                "hive": hive_name,
                                                "reg_path": full_sub,
                                                "value_name": "",
                                                "raw_value": cmd,
                                                "name": f"{label.replace('&', '')} ({loc_label})",
                                                "missing_target": exe,
                                                "reason": "右键菜单指向的软件已卸载删除",
                                                "needs_admin": needs_adm,
                                            }
                                        )
                        except OSError:
                            continue
            except OSError:
                continue

    # Category 4: Orphaned MuiCache entries in HKCU (100% safe, zero UAC)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MUICACHE_SUBKEY, 0, winreg.KEY_READ) as k:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, idx)
                    idx += 1
                    # MuiCache names look like "C:\path\to\app.exe.FriendlyAppName" or ".ApplicationCompany"
                    m = re.match(r'^([A-Za-z]:\\.+?\.(?:exe|dll|cpl|msc))\.(?:FriendlyAppName|ApplicationCompany)$', name, re.IGNORECASE)
                    if not m:
                        continue
                    exe = m.group(1)
                    low = exe.lower()
                    if "\\windows\\" in low:
                        continue
                    if not os.path.exists(exe):
                        iid = f"reg_val|HKCU|{MUICACHE_SUBKEY}|{name}"
                        if iid not in seen:
                            seen.add(iid)
                            items.append(
                                {
                                    "id": iid,
                                    "category": "orphan_muicache",
                                    "category_label": "失效应用名称缓存",
                                    "op_type": "delete_value",
                                    "hive": "HKCU",
                                    "reg_path": MUICACHE_SUBKEY,
                                    "value_name": name,
                                    "raw_value": str(val),
                                    "name": str(val) or os.path.basename(exe),
                                    "missing_target": exe,
                                    "reason": "历史运行过的程序文件已不存在（MuiCache 冗余缓存）",
                                    "needs_admin": False,
                                }
                            )
                except OSError:
                    break
    except OSError:
        pass

    counts = defaultdict(int)
    for it in items:
        counts[it["category"]] += 1

    cat_order = {"orphan_startup": 0, "orphan_uninstall": 1, "orphan_context_menu": 2, "orphan_muicache": 3}
    items.sort(key=lambda x: (cat_order.get(x["category"], 9), 0 if not x["needs_admin"] else 1, x["name"].lower()))
    return {
        "items": items,
        "counts": dict(counts),
        "total": len(items),
        "scanned_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def clean_orphan_registry(items: list) -> dict:
    """Safely clean selected orphan registry entries after writing a full .reg restore backup."""
    if winreg is None:
        raise RuntimeError("当前平台不支持 Windows 注册表操作。")
    if not items:
        raise ValueError("请先勾选要清理的冗余注册表项。")

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_reg_path = LOGS_DIR / f"reg_backup_{ts}.reg"
    backup_json_path = LOGS_DIR / f"reg_backup_{ts}.json"

    # Build a clean .reg restore backup for registry values + JSON audit trail for everything
    reg_lines = ["Windows Registry Editor Version 5.00", f"; ZhiDang Safe Registry Backup ({ts})", ""]
    grouped_vals = defaultdict(list)
    for it in items:
        if it.get("op_type") == "delete_value":
            hive_full = "HKEY_CURRENT_USER" if it.get("hive") == "HKCU" else "HKEY_LOCAL_MACHINE"
            grouped_vals[f"{hive_full}\\{it.get('reg_path', '')}"].append(
                (it.get("value_name", ""), it.get("raw_value", ""), it.get("reg_path", "") == STARTUP_APPROVED_RUN)
            )
    for full_k, vals in grouped_vals.items():
        reg_lines.append(f"[{full_k}]")
        for vn, rv, is_bin in vals:
            if is_bin and re.fullmatch(r"[0-9a-fA-F]+", str(rv)) and len(str(rv)) % 2 == 0:
                hex_pairs = ",".join(str(rv)[i : i + 2].lower() for i in range(0, len(str(rv)), 2))
                reg_lines.append(f'"{_reg_escape_str(vn)}"=hex:{hex_pairs}')
            else:
                reg_lines.append(f'"{_reg_escape_str(vn)}"="{_reg_escape_str(rv)}"')
        reg_lines.append("")

    # UTF-16LE with BOM is the standard Windows .reg encoding for CJK paths
    backup_reg_path.write_bytes("\r\n".join(reg_lines).encode("utf-16"))
    _save_json_safe(backup_json_path, {"created_at": ts, "items": items})

    cleaned = 0
    failed = 0
    admin_ps_lines = []

    for it in items:
        op = it.get("op_type")
        hive_name = str(it.get("hive", "HKCU")).upper()
        reg_path = str(it.get("reg_path", "")).strip()
        val_name = str(it.get("value_name", ""))

        # Strict allowlist path safety check (note: raw strings use single backslash, never trailing \\)
        allowed_prefixes = (
            r"software\microsoft\windows\currentversion\run",
            r"software\microsoft\windows\currentversion\explorer\startupapproved",
            r"software\microsoft\windows\currentversion\uninstall",
            r"software\wow6432node\microsoft\windows\currentversion\uninstall",
            r"software\classes",
        )
        if op in ("delete_value", "delete_key"):
            low_rp = reg_path.lower()
            if not any(low_rp == p or low_rp.startswith(p + "\\") for p in allowed_prefixes):
                failed += 1
                continue

        if op == "delete_value" and hive_name == "HKCU":
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_SET_VALUE) as k:
                    winreg.DeleteValue(k, val_name)
                cleaned += 1
            except OSError:
                failed += 1
        elif op == "delete_value" and hive_name == "HKLM":
            safe_reg = f"HKLM\\{reg_path}".replace("'", "''")
            safe_val = val_name.replace("'", "''")
            admin_ps_lines.append(f"reg.exe delete '{safe_reg}' /v '{safe_val}' /f")
        elif op == "delete_key" and hive_name == "HKCU":
            safe_reg = f"HKCU\\{reg_path}".replace("'", "''")
            r = subprocess.run(
                ["reg.exe", "delete", safe_reg, "/f"],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW,
                timeout=10,
            )
            if r.returncode == 0:
                cleaned += 1
            else:
                failed += 1
        elif op == "delete_key" and hive_name == "HKLM":
            safe_reg = f"HKLM\\{reg_path}".replace("'", "''")
            admin_ps_lines.append(f"reg.exe delete '{safe_reg}' /f")
        elif op == "delete_task":
            sn = val_name.replace("'", "''")
            sp = reg_path.replace("'", "''")
            admin_ps_lines.append(f"Unregister-ScheduledTask -TaskName '{sn}' -TaskPath '{sp}' -Confirm:$false -ErrorAction SilentlyContinue")
        else:
            failed += 1

    admin_note = ""
    if admin_ps_lines:
        ok, err = _run_elevated_powershell("\n".join(admin_ps_lines))
        if ok:
            cleaned += len(admin_ps_lines)
        else:
            failed += len(admin_ps_lines)
            admin_note = f"（{len(admin_ps_lines)} 项系统级条目需管理员确认未完成：{err[:80]}）"

    fresh = scan_orphan_registry()
    fail_note = f"（另有 {failed} 项因权限或已被移除未清理）" if (failed > 0 and not admin_note) else ""
    return {
        "ok": True,
        "cleaned": cleaned,
        "failed": failed,
        "backup_file": str(backup_reg_path),
        "message": f"已安全清理 {cleaned} 条冗余注册表/计划任务残留{admin_note}{fail_note}，还原备份已保存至 {backup_reg_path.name}。",
        "registry": fresh,
    }
