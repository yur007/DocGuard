#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DocGuard 团队绿色免安装便携版一键打包脚本
生成目录: release/DocGuard_Team_Portable/
生成压缩包: release/DocGuard_团队绿色版_v1.0.zip

特点:
  1. 严格脱敏：绝不打包个人路径、私人配置、docsearch.db、plan_latest.json、logs/ 与 API Key。
  2. 自包含便携 Python 运行时：内置精简 Python 3.14 + 全部必需依赖（fastembed/onnxruntime/numpy/pypdf/tkinter），同事无需安装 Python 或联网装包。
  3. 内置本地中文语义模型：将 bge-small-zh-v1.5 的符号链接解引用为真实实体文件（~91MB），100% 离线直接可用。
  4. 零杀软误报：采用原生绿版结构，解压双击即用。
"""

import importlib.metadata as md
import json
import os
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
RELEASE_DIR = ROOT_DIR / "release"
OUT_DIR = RELEASE_DIR / "ZhiDang_v1.1.0_Portable"
ZIP_PATH = RELEASE_DIR / "ZhiDang_v1.1.0_Windows_Portable.zip"

CORE_FILES = [
    "docguard.py",
    "docguard_web.py",
    "docsearch_engine.py",
    "docguard_obsidian.py",
    "docguard_extract.py",
    "docguard_sysclean.py",
    "docguard_chat_archive.py",
    "compact_fts.py",
    "docguard_tray.pyw",
]

CLEAN_TEAM_CONFIG = {
    "enable_version_archive": True,
    "enable_authority_dedup": True,
    "keep_latest_docx_and_pdf_together": True,
    "tiers": {
        "T1_core": [],
        "T2_sync": [],
        "T3_cache": [],
    },
    "quarantine_root": r"D:\_DocGuard_安全隔离待删区",
    "archive_folder_name": "_历史版本归档",
    "annotated_subfolder_name": "批注记录",
    "obsidian": {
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
    },
    "langextract": {
        "model_id": "gemini-2.5-flash",
        "api_key": "",
        "model_url": "",
        "max_input_chars": 12000,
    },
    "chat_archive": {
        "enabled": True,
        "archive_dir": "",
        "schedule_interval_min": 60,
        "enable_antigravity": True,
        "enable_workbuddy": True,
        "enable_kimi": True,
        "enable_codex": True,
        "skip_background_automations": True,
        "max_chars_per_turn": 12000,
        "auto_link_projects": True,
    },
    "search_synonyms": [
        "年终, 年度总结, 年中总结",
        "纪要, 会议纪要, 决策纪要",
    ],
    "reranker_model": "BAAI/bge-reranker-v2-m3-int8",
    "ai_agent_dirs": [],
    "allowed_extensions": [
        ".docx",
        ".doc",
        ".pdf",
        ".pptx",
        ".ppt",
        ".xlsx",
        ".xls",
    ],
    "excluded_paths": [],
    "excluded_dir_names": [
        ".git",
        "node_modules",
        "venv",
        ".venv",
        "__pycache__",
        "backend",
        "frontend",
        "dist",
        "build",
        "_历史版本归档",
        "_安全隔离待删区",
        "_DocGuard_安全隔离待删区",
        "$RECYCLE.BIN",
        "System Volume Information",
    ],
    "final_keywords": [
        "定稿",
        "终稿",
        "正式",
        "报送",
        "印发",
        "审批稿",
        "发布版",
        "Final",
    ],
    "annotated_keywords": [
        "标注修改",
        "批注",
        "意见",
        "修订",
        "审阅",
        "红字",
    ],
    "draft_noise_tokens": [
        "草案",
        "草稿",
        "初稿",
        "讨论稿",
        "征求意见稿",
        "修改稿",
        "修改",
        "标注修改",
        "批注",
        "修订",
        "审阅",
        "备份",
        "副本",
        "copy",
        "PPT",
    ],
}

CLEAN_SEARCH_CONFIG = {
    "inherit_docguard_config": True,
    "index_roots": [],
    "allowed_extensions": [".docx", ".pdf", ".pptx", ".xlsx", ".txt", ".md", ".doc", ".xls", ".ppt"],
    "excluded_dir_names": [
        "_历史版本归档",
        "_安全隔离待删区",
        "_DocGuard_安全隔离待删区",
        ".git",
        "node_modules",
        "venv",
        ".venv",
        "__pycache__",
        "$RECYCLE.BIN",
        "System Volume Information",
    ],
    "embedding_model": "BAAI/bge-small-zh-v1.5",
    "max_file_size_mb": 50,
    "max_pdf_pages": 40,
    "chunk_size": 450,
    "chunk_overlap": 80,
    "max_chunks_per_doc": 18,
    "port": 8765,
}


def write_crlf(path: Path, text: str):
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    path.write_bytes(normalized.encode("utf-8"))


def resolve_dep_tree(roots: list) -> list:
    visited = set()
    queue = list(roots)
    while queue:
        pkg = queue.pop(0).lower().replace("_", "-")
        if pkg in visited:
            continue
        try:
            dist = md.distribution(pkg)
        except md.PackageNotFoundError:
            continue
        visited.add(pkg)
        for req in dist.requires or []:
            if "extra ==" in req:
                continue
            m = re.match(r"^([A-Za-z0-9._-]+)", req.strip())
            if m:
                queue.append(m.group(1))
    return sorted(visited)


def copy_portable_python(dst_runtime: Path):
    base_py = Path(sys.base_prefix)
    print(f"[1/5] 正在组装精简便携 Python 运行时（来源: {base_py}）...")
    dst_runtime.mkdir(parents=True, exist_ok=True)

    # Copy top-level executables & DLLs
    for item in base_py.iterdir():
        if item.is_file() and item.suffix.lower() in (".exe", ".dll", ".pyd", ".cat"):
            if item.name.lower() in ("python.exe", "pythonw.exe") or item.suffix.lower() in (".dll", ".cat"):
                shutil.copy2(item, dst_runtime / item.name)

    # Copy DLLs/
    src_dlls = base_py / "DLLs"
    if src_dlls.exists():
        shutil.copytree(
            src_dlls,
            dst_runtime / "DLLs",
            ignore=shutil.ignore_patterns("__pycache__", "*.pdb", "*.lib", "*.ico"),
            dirs_exist_ok=True,
        )

    # Copy tcl/ (for native Windows folder picker dialog)
    src_tcl = base_py / "tcl"
    if src_tcl.exists():
        shutil.copytree(
            src_tcl,
            dst_runtime / "tcl",
            ignore=shutil.ignore_patterns("demos", "tzdata", "msgs", "*.chm", "*.txt"),
            dirs_exist_ok=True,
        )

    # Copy stdlib Lib/ excluding bulky tests, idlelib, site-packages, __pycache__
    src_lib = base_py / "Lib"
    dst_lib = dst_runtime / "Lib"
    skip_lib_dirs = {
        "site-packages",
        "test",
        "tests",
        "idlelib",
        "turtledemo",
        "ensurepip",
        "venv",
        "pydoc_data",
        "__pycache__",
    }
    dst_lib.mkdir(parents=True, exist_ok=True)
    for item in src_lib.iterdir():
        if item.name in skip_lib_dirs:
            continue
        if item.is_dir():
            shutil.copytree(
                item,
                dst_lib / item.name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "test", "tests"),
                dirs_exist_ok=True,
            )
        elif item.is_file() and not item.name.endswith(".pyc"):
            shutil.copy2(item, dst_lib / item.name)

    # Copy exact required 3rd-party dependencies into runtime/Lib/site-packages
    dst_sp = dst_lib / "site-packages"
    dst_sp.mkdir(parents=True, exist_ok=True)
    deps = resolve_dep_tree(["fastembed", "pypdf", "numpy"])
    print(f"[2/5] 正在精确打包 {len(deps)} 个核心依赖包到便携运行时...")

    copied_files = 0
    for pkg_name in deps:
        dist = md.distribution(pkg_name)
        for rel_f in dist.files or []:
            rel_str = str(rel_f).replace("\\", "/")
            if rel_str.startswith("..") or "/__pycache__/" in rel_str or rel_str.endswith(".pyc"):
                continue
            if "/tests/" in rel_str or "/test/" in rel_str:
                continue
            src_file = Path(dist.locate_file(rel_f))
            if not src_file.is_file():
                continue
            target_file = dst_sp / Path(rel_str)
            target_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, target_file)
            copied_files += 1
    print(f"      已打包依赖文件 {copied_files} 个。")


def copy_dereferenced_model(dst_models_dir: Path):
    """Copy bge-small-zh-v1.5 with all HF symlinks dereferenced into real files."""
    src_model = ROOT_DIR / "DocSearch_v1.0" / "models" / "models--Qdrant--bge-small-zh-v1.5"
    if not src_model.exists():
        print("[警告] 未找到本地 bge-small-zh-v1.5 模型，团队版首次搜索时需联网下载。")
        return

    print("[3/5] 正在打包本地离线中文语义模型 (bge-small-zh-v1.5，自动解引用符号链接)...")
    dst_model = dst_models_dir / "models--Qdrant--bge-small-zh-v1.5"
    dst_model.mkdir(parents=True, exist_ok=True)

    # Copy refs/
    src_refs = src_model / "refs"
    if src_refs.exists():
        shutil.copytree(src_refs, dst_model / "refs", dirs_exist_ok=True)

    # Copy snapshots/ with symlinks=False (dereferences symlinks into real portable files!)
    src_snaps = src_model / "snapshots"
    if src_snaps.exists():
        for snap_dir in src_snaps.iterdir():
            if not snap_dir.is_dir():
                continue
            dst_snap = dst_model / "snapshots" / snap_dir.name
            dst_snap.mkdir(parents=True, exist_ok=True)
            for f in snap_dir.iterdir():
                real_src = f.resolve()
                if real_src.is_file():
                    shutil.copy2(real_src, dst_snap / f.name)


def copy_app_code_and_launchers(out_dir: Path):
    print("[4/5] 正在写入脱敏配置、核心程序与团队启动脚本...")
    for fn in CORE_FILES:
        src = ROOT_DIR / fn
        if src.exists():
            shutil.copy2(src, out_dir / fn)

    shutil.copytree(
        ROOT_DIR / "web",
        out_dir / "web",
        ignore=shutil.ignore_patterns("__pycache__"),
        dirs_exist_ok=True,
    )

    # Clean脱敏 config
    (out_dir / "docguard_config.json").write_text(
        json.dumps(CLEAN_TEAM_CONFIG, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    ds_dir = out_dir / "DocSearch_v1.0"
    ds_dir.mkdir(parents=True, exist_ok=True)
    (ds_dir / "docsearch_config.json").write_text(
        json.dumps(CLEAN_SEARCH_CONFIG, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Launchers (all CRLF, zero system Python dependency!)
    write_crlf(
        out_dir / "1_启动_智档桌面版.bat",
        """@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONHOME=%~dp0runtime"
set "PYTHONNOUSERSITE=1"
set "TCL_LIBRARY=%~dp0runtime\\tcl\\tcl8.6"
set "TK_LIBRARY=%~dp0runtime\\tcl\\tk8.6"
start "" "%~dp0runtime\\pythonw.exe" "%~dp0docguard_tray.pyw"
""",
    )

    write_crlf(
        out_dir / "2_创建桌面快捷方式.bat",
        """@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在为您在桌面创建「智档 ZhiDang」快捷方式...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $desktop = [Environment]::GetFolderPath('Desktop'); $lnk = $ws.CreateShortcut((Join-Path $desktop '智档 ZhiDang.lnk')); $lnk.TargetPath = (Join-Path '%~dp0' 'runtime\\pythonw.exe'); $lnk.Arguments = '\"' + (Join-Path '%~dp0' 'docguard_tray.pyw') + '\"'; $lnk.WorkingDirectory = '%~dp0'; $lnk.IconLocation = (Join-Path '%~dp0' 'web\\docguard.ico'); $lnk.Description = '智档 ZhiDang 本地文档管家、离线语义检索与系统瘦身（绿色免安装）'; $lnk.Save(); Write-Host '[完成] 已在桌面创建快捷方式: 智档 ZhiDang.lnk'"
echo.
echo 提示：你可以右键桌面快捷方式选择「固定到任务栏」，以后随时一键呼出！
pause
""",
    )

    write_crlf(
        out_dir / "3_调试启动（带黑框日志）.bat",
        """@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONHOME=%~dp0runtime"
set "PYTHONNOUSERSITE=1"
set "TCL_LIBRARY=%~dp0runtime\\tcl\\tcl8.6"
set "TK_LIBRARY=%~dp0runtime\\tcl\\tk8.6"
title 智档 ZhiDang 控制台（调试模式）
"%~dp0runtime\\python.exe" "%~dp0docguard_web.py"
pause
""",
    )

    write_crlf(
        out_dir / "README_智档快速上手指南.txt",
        """============================================================
智档 ZhiDang v1.1.0 · 本地文档管家、离线语义检索与系统瘦身
============================================================

特点：
  - 绿色免安装：内置精简 Python 运行时与本地中文 AI 语义模型（bge-small-zh-v1.5），无需装 Python、断网可用。
  - 100% 本地离线：所有文档分析、索引、语义检索与系统清理均在本机完成，绝不上传任何文件。
  - 办公文档零物理删除：旧版本归档与跨目录去重仅执行安全移动，自动生成操作台账并支持一键还原。
  - 无广告系统瘦身 6 合 1：内置白名单缓存清理、应用级聚合进程瘦身、开机自启管理、右键菜单无损屏蔽、网络测速与空目录清理。

一、三步快速上手
  第 1 步：将本压缩包解压到非 C 盘固定目录（例如 D:\\ZhiDang\\）。
  第 2 步：双击「2_创建桌面快捷方式.bat」生成桌面图标，或直接双击「1_启动_智档桌面版.bat」。
           程序将无黑框驻留右下角系统托盘，并弹出独立桌面窗口。
  第 3 步：进入「目录与规则配置」页：
           - 添加你自己的 T1 核心工作区、T2 云盘区、T3 下载/微信缓存区，以及例外排除目录；
           - 如使用 Obsidian，填入 Vault 路径即可一键同步资产卡、Bases 看板与 Canvas 关联图谱；
           - 点击右上角「保存并立即体检」，即可开始文档去重与归档！

二、开启本地离线正文与语义检索
  - 进入顶部「语义检索」页，点击「增量更新索引」即可为你的核心文档建库（支持随时暂停与断点续建）。
  - 如需更高精度，勾选「AI 深度精排」（首次勾选按需下载约 570MB 精排模型，空闲 10 分钟自动卸载释放内存）。

三、无广告系统瘦身 6 合 1
  - 进入顶部「系统瘦身」页，可安全清理纯临时/渲染缓存、聚合查看高内存软件并一键退出、无损管理开机自启与鼠标右键菜单、一键网络测速与刷新 DNS。
""",
    )


def create_zip_archive(src_dir: Path, zip_path: Path):
    print(f"[5/5] 正在压缩生成智档便携包: {zip_path.name} ...")
    if zip_path.exists():
        zip_path.unlink()
    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in src_dir.rglob("*"):
            if f.is_file():
                arcname = Path(src_dir.name) / f.relative_to(src_dir)
                zf.write(f, arcname)
                file_count += 1
    print(f"      压缩完成：共 {file_count} 个文件，ZIP 大小 {zip_path.stat().st_size / 1048576:.1f} MB")


def main():
    t0 = time.time()
    print("=" * 64)
    print("DocGuard 团队绿色免安装便携版 · 自动打包程序")
    print("=" * 64)

    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    copy_portable_python(OUT_DIR / "runtime")
    copy_dereferenced_model(OUT_DIR / "DocSearch_v1.0" / "models")
    copy_app_code_and_launchers(OUT_DIR)
    create_zip_archive(OUT_DIR, ZIP_PATH)

    dir_mb = sum(f.stat().st_size for f in OUT_DIR.rglob("*") if f.is_file()) / 1048576
    zip_mb = ZIP_PATH.stat().st_size / 1048576
    print("=" * 64)
    print(f"[打包成功] 耗时 {time.time() - t0:.1f}s")
    print(f"  绿色目录: {OUT_DIR} ({dir_mb:.1f} MB)")
    print(f"  分享压缩包: {ZIP_PATH} ({zip_mb:.1f} MB)")
    print("=" * 64)


if __name__ == "__main__":
    main()
