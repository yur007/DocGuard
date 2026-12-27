# DocGuard

> **零物理删除 · 100% 本地离线 · Windows 办公文档安全治理、语义检索与 Obsidian 知识资产工作台**
>
> *Local-first Windows document deduplication, version cold-archiving, offline Chinese semantic search & reranking, and Obsidian asset sync — with a strict zero-deletion safety line.*

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D6)](#系统要求与平台说明)
[![Release](https://img.shields.io/github/v/release/yur007/DocGuard?label=Portable%20ZIP&color=0969da)](https://github.com/yur007/DocGuard/releases/latest)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB)](#快速开始)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)
[![Offline](https://img.shields.io/badge/Privacy-100%25%20Local%20Offline-2ea44f)](#核心安全红线)

---

## 为什么做 DocGuard？

日常办公电脑里，大多数人的文档痛点集中在四件事：

1. **版本爆炸**：同一个项目目录下堆满 `方案V1`、`方案-修改稿`、`方案(1)`、`方案_标注修改`、`方案_终稿`，永远不敢删旧版，找定稿全靠翻。
2. **跨区重复**：正式工作区、网盘同步区、微信接收与浏览器下载文件夹里存了大量一模一样的副本，既占空间又容易改错版本。
3. **正文难找**：只记得大概意思、忘了文件名，系统自带搜索慢，Everything 只能搜文件名，又绝不能把敏感办公文件上传到云端 AI。
4. **知识断层**：硬盘里的正式定稿、以及日常用各类 AI 助手产出的过程文档各自散落，很难在 Obsidian 里形成一张全局资产视图。

**DocGuard** 把这四个环节打通为一个轻量的本地桌面工具：**先安全归档与去重 → 再离线正文语义建库 → 最后一键同步到 Obsidian 数据资产看板**，全程不上传任何文件。

---

## 核心安全红线

- **零物理删除**：核心治理代码严格不含 `remove` / `unlink` / `rmtree`，所有旧版本归档与去重清理仅执行**安全移动**至 `_历史版本归档` 或你指定的隔离区。
- **强制两步走**：先执行只读体检与人工勾选预览，确认后再移动，绝不静默动文件。
- **操作台账与一键还原**：每次移动自动生成 CSV 操作台账与 Windows `.bat` 一键还原脚本，控制台内置还原入口（若原位置已有同名新文件则自动跳过保护）。
- **严格白名单与例外区**：只扫描勾选的办公文档扩展名（Word / PDF / PPT / Excel 等），支持「例外排除目录（不扫描区）」，绝不触碰代码仓库、数据库或系统文件。
- **纯空目录安全清理**：空文件夹清理严格调用系统级 `os.rmdir`，只清理真正不含任何隐藏/非文档文件的纯空子目录，绝不删除配置的根目录。

---

## 核心功能一览

| 模块 | 核心能力 |
| :--- | :--- |
| **分层目录治理（T1 / T2 / T3）** | `T1 核心工作区`（权重 100，仅做同目录旧版冷归档与内部重复治理）、`T2 云盘协作区`（权重 50，默认不自动勾选）、`T3 缓存下载区`（权重 10，重复副本优先隔离，孤本受保护）。 |
| **项目内版本冷归档** | 自动识别中文日期、版本号、`(1)` 副本、批注/修订词与定稿关键词，保留最新定稿在主目录（支持同版本 Word + PDF 联合保留），旧版移入 `_历史版本归档` / `批注记录`。 |
| **跨目录与 T1 内部去重** | 基于 SHA-256 指纹精准识别 100% 一致副本；针对 T1 内部重复提供「按文件夹聚合（目录对）」与「按文件组选主本（同目录异名/跨目录）」双视图治理。 |
| **T3 孤本语义智能收编** | 结合本地语义向量（kNN 投票）与路径关键词，为下载/微信缓存区里的孤本推荐最匹配的 T1 正式归档目录，确认后一键收编。 |
| **本地离线混合语义检索** | SQLite FTS5 全文倒排 + 本地 ONNX 中文向量模型 `BAAI/bge-small-zh-v1.5` 混合召回；支持纯 Python 抽取旧版 `.doc/.xls/.ppt` 正文、自动识别缺失字库乱码 PDF、同义词扩展、去重折叠副本与居中高亮片段。 |
| **按需 AI 深度精排（Rerank）** | 勾选「AI 深度精排」后使用本地交叉编码器 `BAAI/bge-reranker-v2-m3-int8` 对 Top-12 去重候选深度打分，支持 25% / 40% / 60% 三档严格度过滤低相关噪点。 |
| **Obsidian 知识资产联动** | 复用 `docsearch.db` 摘要与目录指纹增量刷新：自动生成 `03_Assets_Index` 项目主控卡、`04_AI_Agent_Memory` AI 助手过程卡（支持语义自动挂载 `[[双链]]`），并生成 3 份 Obsidian Bases (`.base`) 看板与 1 份 JSON Canvas (`.canvas`) 关联图谱。无损保留你在标记区外的手写笔记。 |
| **结构化要点抽取（可选）** | 集成 Google `langextract`（支持 Gemini API 或本地 Ollama，未配置时自动启用本地离线规则兜底），一键提取牵头人、截止日期、行动项与风险并生成 Obsidian 会议纪要卡。 |
| **桌面常驻系统托盘** | 纯 Python 标准库 + Win32 API 实现无黑框系统托盘启动器（`docguard_tray.pyw`），支持 Edge/Chrome 独立应用窗口、单实例防重、右键直达检索、重启后台与开机静默自启。 |

---

## 整体工作流

```text
  [ T1 核心工作区 / T2 云盘区 / T3 缓存区 / AI 助手工作区 ]
                          │
                          ▼
       ① 只读体检 → 版本冷归档 & 权重去重 & T3 语义收编
          (零物理删除 · 移入隔离区 · 自动生成还原台账)
                          │
                          ▼
       ② DocSearch 本地离线索引 (docsearch.db)
          SQLite FTS5 全文 + BGE-small-zh 向量 + BGE-Reranker 精排
                          │
                          ▼
       ③ 一键增量同步 Obsidian Vault
          03_Assets_Index / 04_AI_Agent_Memory / Bases 看板 / Canvas 图谱
```

---

## 快速开始

### 方式一：源码运行（推荐开发者 / 自定义调优）

1. **克隆仓库**
   ```bash
   git clone https://github.com/yur007/DocGuard.git
   cd DocGuard
   ```

2. **安装依赖**（双击 `安装依赖.bat`，或在终端执行）
   ```bash
   pip install -r requirements.txt
   ```
   > 如仅使用「文档体检、版本归档、去重与 SQLite 全文关键词检索」，甚至无需安装 `fastembed` 也可直接启动；安装 `fastembed` 后即可解锁 AI 中文语义检索与深度精排。

3. **启动控制台**
   - **桌面托盘独立窗口版（推荐日常使用）**：双击 `1_启动_桌面托盘版.bat`（或双击 `2_创建桌面快捷方式.bat` 在桌面生成图标）。
   - **浏览器调试版（带命令行日志窗口）**：双击 `0_启动可视化控制台.bat`，或运行：
     ```bash
     python docguard_web.py
     ```
   - 首次启动会自动根据 `docguard_config.example.json` 生成本地私有配置文件 `docguard_config.json`（已被 `.gitignore` 忽略，不会随代码提交）。

4. **三步完成首次配置**
   - 打开「**目录与规则配置**」页，点击「浏览文件夹」添加你的 T1 核心工作区、T2 云盘区、T3 下载/微信缓存区，以及需要跳过的「例外排除目录」。
   - 点击右上角「**保存并立即体检**」，即可查看归档与去重建议。
   - 切到「**语义检索**」页，点击「**增量更新索引**」即可为你的核心文档建立本地离线索引。

### 方式二：免安装绿色便携版（推荐普通用户直接下载）

- **直接下载开箱即用**：前往 [**GitHub Releases 最新版本页面**](https://github.com/yur007/DocGuard/releases/latest) 下载 `DocGuard_v1.0.0_Windows_Portable.zip`（已内置精简 Python 运行时与离线 `bge-small-zh-v1.5` 中文语义模型），解压到非 C 盘目录后双击 `1_启动_DocGuard桌面版.bat` 即可零配置离线运行。
- **自行重新打包分享给团队**：项目内置了打包脚本 [`build_portable_release.py`](build_portable_release.py)，开发者也可本地自打包：

```bash
python build_portable_release.py
```

脚本会自动组装精简便携 Python 运行时、核心依赖、解引用后的 `bge-small-zh-v1.5` 离线模型以及脱敏默认配置，输出至 `release/DocGuard_Team_Portable/` 与单文件压缩包。

---

## 系统要求与平台说明

- **操作系统**：**Windows 10 / Windows 11（64 位）**。
  > 说明：部分原生交互能力深度适配了 Windows 桌面体验（包括 `\\?\` 超长路径处理、Win32 `SHOpenFolderAndSelectItems` 精准文件定位、Win32 系统托盘图标与开机自启注册表、`.bat` 一键还原脚本），目前暂不支持 macOS / Linux。
- **Python 版本**：Python 3.10 及以上（已在 Python 3.14 完整验证）。
- **模型存储**：首次启用 AI 语义检索时会自动下载 `BAAI/bge-small-zh-v1.5`（约 91 MB）；首次勾选「AI 深度精排」时会自动下载 `BAAI/bge-reranker-v2-m3-int8`（约 570 MB），均缓存在本地 `DocSearch_v1.0/models/` 目录中（已加入 `.gitignore`）。

---

## 目录结构

```text
DocGuard/
├── docguard.py                 # 核心扫描、版本冷归档、SHA-256 去重、空目录清理与安全移动引擎
├── docguard_web.py             # 本地 HTTP API 服务与前端静态资源托管（默认端口 8765）
├── docsearch_engine.py         # 本地离线 SQLite FTS5 + BGE 语义向量 + Cross-Encoder 精排引擎
├── docguard_obsidian.py        # Obsidian 资产卡、AI 记忆双链、Bases (.base) 与 Canvas (.canvas) 同步
├── docguard_extract.py         # Google LangExtract / Ollama / 本地规则结构化要点抽取
├── compact_fts.py              # SQLite FTS5 索引瘦身压缩工具（detail=column + VACUUM）
├── docguard_tray.pyw           # 零第三方依赖 Windows 系统托盘启动器
├── build_portable_release.py   # 团队免安装绿色便携版一键打包脚本
├── docguard_config.example.json# 脱敏默认配置模板（首次运行自动复制为 docguard_config.json）
├── requirements.txt            # Python 依赖清单
├── web/                        # 前端控制台界面（原生 HTML / CSS / JS，无构建依赖）
│   ├── index.html
│   ├── style.css
│   ├── app.js
│   └── docguard.ico
├── 安装依赖.bat                 # 一键安装 Python 依赖（支持国内镜像）
├── 0_启动可视化控制台.bat        # 带命令行日志窗口启动
├── 1_启动_桌面托盘版.bat        # 无黑框系统托盘 + 独立窗口启动
└── 2_创建桌面快捷方式.bat        # 一键创建桌面快捷方式
```

---

## 常见问题（FAQ）

<details>
<summary><b>1. 索引文件 <code>docsearch.db</code> 变大后如何瘦身？</b></summary>

当索引数万份长文档后，可先暂停控制台，运行内置压缩脚本：
```bash
python compact_fts.py
```
它会将 FTS5 倒排索引重建为紧凑的 `detail=column` 格式并执行 `VACUUM`，在不影响向量与检索准确度的前提下释放磁盘空间。
</details>

<details>
<summary><b>2. 为什么个别文档移动时提示被占用？</b></summary>

如果目标文件正被 Word / WPS / PDF 阅读器打开，或正在被云盘客户端（如 WPS 云同步、OneDrive）锁定上传，Windows 会拒绝跨盘移动。关闭对应文档或暂时退出云盘同步后重试即可；DocGuard 绝不会强制破坏正在写入的文件。
</details>

<details>
<summary><b>3. 如何配合 Obsidian 查看 Bases 数据看板与 Canvas 关联图谱？</b></summary>

1. 在控制台「目录与规则配置」中填写你的 Obsidian Vault 根目录并保存；
2. 点击顶部「**同步 Obsidian**」按钮；
3. 在 Obsidian 中打开即可在 `03_Assets_Index/` 下看到各项目主控卡、`.base` 数据看板与 `.canvas` 关联图谱（建议使用 Obsidian 1.9+ 以原生支持 Bases 与白板核心插件）。
</details>

---

## 安全与免责声明

- 本工具坚持**零物理删除**原则，但任何批量文件整理操作仍建议先在少量测试目录体验，并做好重要数据的常规备份。
- 如对移动结果不满意，请直接使用控制台「**操作台账与还原**」页或 `logs/` 目录下的还原脚本一键恢复。

## License

本项目基于 [MIT License](LICENSE) 开源，欢迎提交 Issue、建议与 Pull Request。
