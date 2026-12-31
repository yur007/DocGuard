<p align="center">
  <img src="./docs/assets/zhidang-logo.svg" width="88" height="88" alt="智档 ZhiDang Logo" />
</p>

<h1 align="center">智档 ZhiDang</h1>

<p align="center">
  <strong>面向 Windows 办公人群的本地文档管家与无广告系统瘦身工具</strong><br />
  归档旧版本、清跨区重复、毫秒离线搜正文、自动同步 Obsidian 资产看板、顺手清缓存与右键菜单。<br />
  数据 100% 留在本地，办公文档零物理删除，常驻托盘仅占 ~75 MB 内存。
</p>

<p align="center">
  <a href="https://github.com/yur007/ZhiDang/releases/latest"><strong>下载便携版（免装 Python）</strong></a> ·
  <a href="#1-零物理删除文档治理版本冷归档与跨区去重">文档治理</a> ·
  <a href="#2-本地离线语义检索与-obsidian-知识资产同步">离线检索与 Obsidian</a> ·
  <a href="#3-无广告系统瘦身-7-合-1替代臃肿电脑管家">系统瘦身</a> ·
  <a href="#快速上手">快速上手</a> ·
  <a href="#常见问题">常见问题</a>
</p>

<p align="center">
  <a href="https://github.com/yur007/ZhiDang/releases/latest"><img alt="Release" src="https://img.shields.io/github/v/release/yur007/ZhiDang?label=Portable%20ZIP&color=2563EB" /></a>
  <a href="https://github.com/yur007/ZhiDang/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/yur007/ZhiDang?style=flat" /></a>
  <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-475569" />
  <img alt="Privacy" src="https://img.shields.io/badge/Privacy-100%25%20Local%20Offline-16A34A" />
  <a href="./LICENSE"><img alt="License" src="https://img.shields.io/badge/License-MIT-0EA5E9" /></a>
</p>

<p align="center">
  <a href="./docs/screenshots/01_scan_archive.png">
    <img src="./docs/screenshots/01_scan_archive.png" width="960" alt="智档 ZhiDang 主界面：文档只读体检、版本冷归档与跨目录权重去重" />
  </a><br />
  <sub><strong>主控制台</strong> · 先只读体检再勾选移动，同目录旧稿冷归档 + 跨目录 SHA-256 权重去重，每步可一键还原</sub>
</p>

---

## 核心功能

日常办公最耗心力的往往不是写文档，而是**找定稿、怕删错、正文搜不到、Obsidian 懒得手工抄路径、电脑越用越卡又不想装带广告的电脑管家**。**智档 ZhiDang** 把这些高频场景整合进一个纯本地桌面工作台：所有扫描、索引、AI 向量与清理全部在本机离线运行，绝不上传任何文件。

### 1. 零物理删除文档治理：版本冷归档与跨区去重

- **严守安全红线**：核心文档引擎严格不含 `remove` / `unlink` / `rmtree`，先只读体检再人工勾选执行**安全移动**；每次移动自动生成 CSV 台账与 `.bat` 一键还原脚本。
- **分层权重治理（T1 / T2 / T3）**：`T1 核心工作区`（权重 100，仅做同目录旧版冷归档与内部重复治理）、`T2 云盘同步区`（权重 50，默认不自动勾选防误移）、`T3 下载与微信缓存区`（权重 10，重复副本优先隔离，孤本受保护）。
- **智能版本识别**：自动识别日期、版本号、`(1)` 副本、批注词与定稿关键词，支持同版本 Word + PDF 联合保留，旧版归入 `_历史版本归档` / `批注记录`；支持**例外排除目录（不扫描区）**与超长路径（`\\?\`）处理。
- **T3 孤本语义智能收编**：基于本地向量 kNN 投票，为下载/微信文件夹里的未归档孤本推荐最匹配的 T1 正式目录，确认后一键收编。

### 2. 本地离线语义检索与 Obsidian 知识资产同步

- **SQLite FTS5 + BGE 混合召回**：内置本地 ONNX 中文向量模型 `BAAI/bge-small-zh-v1.5`（紧凑 `float16` 矩阵，26 万+文本块检索 `< 500 ms`），支持 `.docx`/`.doc`/`.pdf`/`.pptx`/`.ppt`/`.xlsx`/`.xls`/`.txt`/`.md`；自动识别缺失字库乱码 PDF、支持自定义简称同义词、相同副本折叠与命中片段居中高亮。
- **按需 AI 深度精排（Rerank）**：勾选「AI 深度精排」后按需加载本地交叉编码器 `BAAI/bge-reranker-v2-m3-int8`，支持 25% / 40% / 60% 三档严格度过滤低相关噪点；**空闲 10 分钟自动卸载模型释放 ~800 MB 内存**。
- **Obsidian 知识资产自动闭环**：直接复用本地索引摘要，增量同步生成 `03_Assets_Index` 项目主控卡、`04_AI_Agent_Memory` AI 助手过程卡（支持语义自动挂载 `[[双链]]`），自动输出 3 份 **Obsidian Bases (`.base`)** 数据看板与 1 份 **JSON Canvas (`.canvas`)** 关联图谱，无损保留你在标记区外的手写笔记。
- **多 AI 工具对话定时归档**：后台定时只读增量解析 **Antigravity / WorkBuddy / Kimi 桌面端 / Codex** 本地对话为标准 Obsidian Markdown（单会话一文件 + 按天分节 + 无损保留手写批注），自动生成 `_AI对话全景看板.base`、自动挂接 `03_Assets_Index` 项目 `[[双链]]` 并纳入离线语义检索；内置 **Gemini / IMA 收件箱**与导出提示词模板。
- **结构化要点抽取（可选）**：集成 Google `langextract`（支持 Gemini API / 本地 Ollama / 离线规则兜底），一键提取牵头人、截止日期、行动项与风险并写入 Obsidian 会议纪要。

<table>
  <tr>
    <td width="50%" align="center">
      <a href="./docs/screenshots/02_semantic_search.png"><img src="./docs/screenshots/02_semantic_search.png" alt="本地离线混合语义检索与 AI 深度精排" /></a><br />
      <sub><strong>离线语义检索</strong> · 记不清文件名也能用大白话搜正文，支持精排与重复副本折叠</sub>
    </td>
    <td width="50%" align="center">
      <a href="./docs/screenshots/06_obsidian_config.png"><img src="./docs/screenshots/06_obsidian_config.png" alt="Obsidian 数据资产联动与分层目录配置" /></a><br />
      <sub><strong>Obsidian 自动同步</strong> · 接入 AI 助手过程目录，定时静默刷新资产卡、Bases 看板与图谱</sub>
    </td>
  </tr>
</table>

### 3. 无广告系统瘦身 7 合 1（替代臃肿电脑管家）

- **安全白名单缓存清理**：只扫描写死的纯临时/渲染缓存目录（`%TEMP%`、Chrome/Edge 缓存、桌面/AI 客户端缓存、pip/npm 缓存、崩溃转储、回收站、按需 UAC 系统更新缓存），**绝不碰浏览器密码/Cookie、聊天记录与办公文档**。
- **应用级聚合进程与内存整理**：纯 Win32 毫秒级扫描，把同一软件的几十个子进程聚合成 1 行直观排行；系统核心进程与自身服务铁锁防误杀，支持一键安全退出高内存空闲软件与工作集内存整理。
- **4 源开机自启管理（防复活锁 + 手动添加）**：覆盖当前用户/全局注册表、启动文件夹与登录计划任务；禁用时自动写入 Windows 原生 `StartupApproved` 禁用锁防止重启复活，并支持手工添加自启程序。
- **鼠标右键菜单无损清理**：自动过滤隐藏 Windows 核心右键项，只展示第三方软件叠加的文件/文件夹/桌面右键菜单；采用微软官方 **`LegacyDisable`** 与 **`Shell Extensions\Blocked`** 无损隐藏屏蔽，**绝不暴力删除注册表**，随时一键恢复。
- **失效注册表安全清理（自动 `.reg` 备份）**：严格仅扫目标可执行文件已彻底不存在的 4 类确定性孤儿残留（失效自启与 `StartupApproved` 锁、失效卸载项、失效右键命令、MuiCache 缓存），绝不触碰核心 COM/驱动键；清理前自动导出 UTF-16LE `.reg` 还原备份至 `logs/`，双击即可原样恢复。
- **网络测速优化 + 纯空目录清理**：一键 5 秒无落地真实下载测速、多节点延迟体检、刷新 DNS、清理残留系统代理、切换高速 DNS（阿里/腾讯/DHCP）；纯空目录严格调用 `rmdir` 清理。

<table>
  <tr>
    <td width="50%" align="center">
      <a href="./docs/screenshots/03_system_slimming.png"><img src="./docs/screenshots/03_system_slimming.png" alt="白名单临时缓存与系统垃圾清理" /></a><br />
      <sub><strong>安全缓存清理</strong> · 实时监控内存与 C 盘余量，白名单扫描后勾选彻底释放空间</sub>
    </td>
    <td width="50%" align="center">
      <a href="./docs/screenshots/04_sys_procs.png"><img src="./docs/screenshots/04_sys_procs.png" alt="应用级聚合进程与一键内存瘦身" /></a><br />
      <sub><strong>进程与内存瘦身</strong> · 多进程按应用聚合一目了然，核心进程防误杀锁 + 一键释放内存</sub>
    </td>
  </tr>
</table>

<p align="center">
  <a href="./docs/screenshots/05_sys_ctx_menu.png">
    <img src="./docs/screenshots/05_sys_ctx_menu.png" width="760" alt="第三方鼠标右键菜单无损屏蔽与一键恢复" />
  </a><br />
  <sub><strong>右键菜单无损清理</strong> · 自动隐藏系统内置项，只管第三方叠加菜单，官方无损标志随时可恢复</sub>
</p>

---

## 快速上手

便携版开箱即用，**无需安装 Python 或配置环境**；所有文档、索引数据库与配置均保存在你的本机（仅支持 **Windows 10 / 11 64 位**）。

### 方式一：下载绿色免安装便携版（推荐普通办公用户）

1. **下载解压**：前往 [**GitHub Releases 最新版本**](https://github.com/yur007/ZhiDang/releases/latest) 下载便携 ZIP（已内置精简 Python 运行时与离线中文语义模型 `bge-small-zh-v1.5`），解压到非 C 盘固定目录（例如 `D:\ZhiDang\`）。
2. **启动常驻托盘**：双击 `1_启动_DocGuard桌面版.bat`（或双击 `2_创建桌面快捷方式.bat` 生成桌面图标），程序无黑框驻留右下角托盘并弹出独立桌面窗口。
3. **开始整理与检索**：在「目录与规则配置」页添加你的 T1 / T2 / T3 目录与 Obsidian 仓库路径 → 点击右上角「**立即只读体检**」或切到「**语义检索**」点击「**增量更新索引**」。

### 方式二：源码运行（推荐开发者 / 体验最新「系统瘦身 7 合 1 + 多 AI 对话归档」）

```bash
git clone https://github.com/yur007/ZhiDang.git
cd ZhiDang
pip install -r requirements.txt    # 或直接双击「安装依赖.bat」（内置清华镜像）
python docguard_web.py             # 或双击「1_启动_桌面托盘版.bat」无黑框启动
```

> - 首次启动会自动由 `docguard_config.example.json` 生成私有配置 `docguard_config.json`（已被 `.gitignore` 忽略）。
> - 如需重新组装免安装团队便携包，直接运行 `python build_portable_release.py` 即可。

---

## 目录结构

| 文件 / 目录 | 说明 |
| :--- | :--- |
| `docguard.py` | 核心文档只读体检、版本冷归档、SHA-256 去重、空目录清理与安全移动引擎 |
| `docsearch_engine.py` | SQLite FTS5 + BGE 紧凑 `float16` 语义向量 + 按需精排与空闲卸载引擎 |
| `docguard_obsidian.py` | Obsidian 资产卡、AI 记忆语义双链、Bases (`.base`) 与 Canvas (`.canvas`) 同步 |
| `docguard_chat_archive.py` | 多 AI 工具本地对话定时增量归档引擎（Antigravity / WorkBuddy / Kimi / Codex + Gemini/IMA 收件箱） |
| `docguard_sysclean.py` | 零依赖系统瘦身 7 合 1 引擎（白名单缓存 / 聚合进程 / 4 源自启 / 右键菜单 / 失效注册表 / 网络测速优化） |
| `docguard_extract.py` | Google LangExtract / Ollama / 本地离线规则结构化要点抽取 |
| `docguard_web.py` / `docguard_tray.pyw` | 本地 HTTP API 控制台与零依赖 Win32 系统托盘启动器 |
| `compact_fts.py` / `build_portable_release.py` | FTS5 索引瘦身压缩工具与团队免安装便携版一键打包脚本 |
| `web/` | 原生 HTML / CSS / JS 前端界面（无 Node 构建依赖） |

---

## 常见问题

<details>
<summary><b>1. 索引库 <code>docsearch.db</code> 变大后如何瘦身？</b></summary>

当索引数万份长文档后，可先暂停控制台，运行内置压缩脚本：
```bash
python compact_fts.py
```
它会将 FTS5 倒排索引重建为紧凑的 `detail=column` 格式并执行 `VACUUM`，在不影响向量与检索精度的前提下显著释放磁盘空间。
</details>

<details>
<summary><b>2. 如何配合 Obsidian 查看自动生成的 Bases 看板与 Canvas 关联图谱？</b></summary>

1. 在控制台「目录与规则配置」填写你的 Obsidian Vault 根目录并保存；
2. 点击顶部「**同步 Obsidian**」按钮；
3. 在 Obsidian（建议 1.9+ 版本）中打开，即可在 `03_Assets_Index/` 下看到各项目主控卡、3 份 `.base` 数据看板与 `.canvas` 关联图谱。
</details>

<details>
<summary><b>3. 右键菜单禁用后如果想恢复怎么办？</b></summary>

智档从不删除第三方软件的原始注册表项，仅写入微软官方支持的隐藏/屏蔽标志。随时回到「系统瘦身 → 右键菜单清理」点击对应项的「**一键恢复**」即可原样还原。
</details>

<details>
<summary><b>4. 为什么个别文档移动时提示被占用？</b></summary>

若目标文件正被 Word / WPS / PDF 阅读器打开，或正被云盘客户端锁定同步，Windows 会拒绝跨盘移动。关闭对应软件或暂停云盘同步后重试即可，智档绝不强制破坏正在写入的文件。
</details>

---

## 安全与免责声明

- 本工具坚持**办公文档零物理删除**原则，但任何批量文件整理或系统清理操作仍建议先在少量测试目录体验，并做好重要数据的常规备份。
- 如对文档移动不满意，请直接在控制台「操作台账与还原」页或 `logs/` 目录下的还原脚本一键恢复。

## License

本项目基于 [MIT License](LICENSE) 开源，欢迎提交 Issue、建议与 Pull Request。如果这个工具帮到了你，欢迎点一颗 **Star** 支持！
