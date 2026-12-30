# 拾谱 · ScoreLoom（pdf2score）

本地 PDF 印刷钢琴谱 → **Audiveris** → MusicXML（`.mxl` / `.musicxml`）转换与质检工具，产物面向 **Cadence · 落韵 v1.2**。

> 当前版本：`0.1.0` ｜ 平台：Windows 10 / 11（64 位）

---

## 快速下载（Windows 64 位免装 Python 版）

- **Releases 页面**：https://github.com/Moumouzhao/pdf2score/releases/latest
- **直链下载**：[pdf2score-0.1.0-win64.zip](https://github.com/Moumouzhao/pdf2score/releases/download/v0.1.0/pdf2score-0.1.0-win64.zip)（约 16.96 MB）

1. 将下载的压缩包**完整解压**到任意目录（不要只在压缩包内双击运行）。
2. 双击 `pdf2score\pdf2score.exe` 启动桌面窗口（无黑框）。
3. 需自行独立安装 **Audiveris 5.11.0**（官方 Windows 包自带 JRE，本软件不随包分发 Audiveris）。

---

## 界面预览

### 浅色主界面
![拾谱 · ScoreLoom 浅色主界面](docs/screenshots/home-light.png)

### 深色主界面
![拾谱 · ScoreLoom 深色主界面](docs/screenshots/home-dark.png)

### 内置乐谱校对工作台
![内置乐谱校对工作台](docs/screenshots/proofread-workbench.png)

---

## 核心特性

- **三种使用入口**：无黑框 Windows 目录版桌面程序（`pdf2score.exe`）、本机 Web 界面（`127.0.0.1:8765`）与命令行 CLI。
- **预处理、自动修复与校对工作台**：
  - 转换前支持 `-sheets` 指定页码（如 `1-3, 5`）及 Audiveris Tesseract OCR 语言包体检；
  - 转换后支持一键自动修复（双 `<part>` 合并单 `<part>` 双谱表、清理未闭合 `<tie>`、归正 OCR 误识指法、注入默认速度/调号/拍号）；
  - 内置全屏「原谱 PDF vs 交互式 SVG 大谱表」校对工作台：支持 Web Audio 钢琴试听与倍速、点选音符改音高/移八度/切谱表/补指法 `1–5`/清连线/删噪点、小节级异常高亮、对比原版与一键还原。
- **可选多模态 AI 辅助（默认关闭）**：可在页脚配置 Gemini 或 OpenAI 兼容接口与 API Key，在校对工作台辅助提取元信息或诊断异常小节（API Key 脱敏存储返回）。
- **批量排队与实时进度**：支持多份 PDF 拖入串行排队，流式解析 Audiveris 日志展示实时识别阶段，支持随时取消排队/运行中任务（自动终止子进程树），并支持同名文件「覆盖」或「自动编号保留旧文件」。
- **中文与空格路径安全**：输入 PDF 一律先暂存到纯 ASCII 的 `work/<job_id>/input.pdf` 再交给 OMR 引擎；产物沿用原 PDF 自然名，`.mxl` 内部主 XML 固定为 ASCII 的 `score.musicxml`（UTF-8 无 BOM、`score-partwise`）。
- **精简 JSON 质检与曲名清单**：自动校验声部、谱表、小节、音符、速度、指法、音域与连线，仅输出 11 字段 JSON 摘要（不打印 XML 原文）；转换记录自动登记至 `output/index.json`，支持搜索、改显示名、下载、定位与两段删除。
- **纯本机离线与安全边界**：仅绑定回环地址并校验 `Host` / `Origin` / `Sec-Fetch-Site`，前端零外部 CDN 依赖；桌面版带单实例互斥保护、2 MB 日志轮转（`desktop.log.1`）与临时缓存清理；以独立进程调用外部安装的 `Audiveris.exe`，不随包打包 Audiveris / JRE（AGPL-3.0 边界）。

---

## 运行要求

- **操作系统**：Windows 10 / 11 64 位。
- **Audiveris（必需）**：自行安装自带 JRE 的 Windows 官方包（已实测 **Audiveris 5.11.0**，无需单独装 Java）。发布页：https://github.com/Audiveris/audiveris/releases
- **桌面版运行时**：Microsoft Edge WebView2 Runtime（Windows 11 自带；Windows 10 缺失时会弹窗引导）。
- **源码运行**：Python 3.11+。

---

## 快速上手

### 方式一：Windows 桌面分发版（免装 Python）

1. 前往 [GitHub Releases](https://github.com/Moumouzhao/pdf2score/releases/latest) 下载 `pdf2score-0.1.0-win64.zip`（或使用本地构建产物 `dist\pdf2score-0.1.0-win64.zip`），**完整解压**到任意目录（请勿只在压缩包内双击运行，也不要只复制单个 `.exe`）。
2. 双击 `pdf2score\pdf2score.exe` 启动桌面窗口（无黑框，支持浅色 / 深色主题切换）。首次运行如出现 SmartScreen 提示，点击「更多信息 → 仍要运行」。
3. 若顶栏未自动显示「Audiveris 已就绪」，在页面中点击「选择 Audiveris.exe…」，定位到 `C:\Program Files\Audiveris\Audiveris.exe` 并保存检测。
4. 拖入一个或多个印刷钢琴谱 `.pdf` 开始转换，完成后可下载 `.mxl`、打开输出目录或在清单中管理。

### 方式二：源码运行（CLI / Web / 桌面开发态）

安装依赖（使用项目虚拟环境 `.venv`）：

```powershell
pip install -e ".[desktop,dev]"
```

常用命令：

```powershell
# 转换 PDF（默认输出 .mxl 到 <data_dir>/output）
.venv\Scripts\python.exe -m pdf2score.cli convert samples\demo.pdf --engine audiveris --out output
# 指定页码、自动修复双谱表与指法、注入缺省速度并保留同名旧文件
.venv\Scripts\python.exe -m pdf2score.cli convert samples\demo.pdf --sheets "1-3" --auto-fix --default-tempo 96 --format both --conflict rename

# 仅输出 11 字段 JSON 质检摘要
.venv\Scripts\python.exe verify_musicxml.py output\demo.mxl --json

# 探测引擎状态
.venv\Scripts\python.exe -m pdf2score.cli engines

# 启动本机 Web 界面（或双击 start_ui.bat）
.venv\Scripts\python.exe -m pdf2score.cli ui --port 8765

# 开发态启动桌面窗口
.venv\Scripts\python.exe -m pdf2score.desktop

# 运行全部单元测试（75 项）
.venv\Scripts\python.exe -m unittest discover -s tests -t . -v

# 构建目录版 exe（或双击 build_exe.bat → dist\pdf2score\pdf2score.exe）
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean pdf2score.spec
```

---

## 数据目录与环境变量

| 运行模式 | 可写数据目录（`output/`、`work/`、`logs/`、`config/`） |
|---|---|
| 桌面打包版（冻结态） | `%LOCALAPPDATA%\pdf2score\` |
| 源码开发态 | 仓库根目录 |

可通过环境变量覆盖：

- `PDF2SCORE_DATA_DIR`：指定独立数据目录（最高优先级，常用于测试隔离）。
- `PDF2SCORE_AUDIVERIS`：直接指定 `Audiveris.exe` 路径（优先级次于 `settings.json`）。
- `PDF2SCORE_CONFIG`：覆盖 `config/engines.toml` 配置文件路径。

---

## 已知限制

- **仅支持清晰印刷谱**：`homr` 扫描/拍照谱引擎当前仅保留接口占位，未启用。
- **未安装 OCR 语言包时**：Audiveris 会跳过文字识别，音符 / 小节 / 谱表正常导出，但速度（`<sound tempo>`）、调号（`<key>`）、指法（`<fingering>`）可能缺失，需在 Cadence 或 MuseScore 中补全。
- **未做代码签名与自动更新**：首次运行可能触发 SmartScreen 提示；升级需重新解压新版本压缩包。

---

## 相关文档

- 详细架构、模块职责、API 契约与踩坑记录：[ARCHITECTURE.md](ARCHITECTURE.md)
- 第三方依赖与许可边界声明：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
