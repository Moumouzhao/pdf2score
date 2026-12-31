# 拾谱 · ScoreLoom（pdf2score）功能与架构说明

> PDF 钢琴谱 → OMR → MusicXML（`.mxl` / `.musicxml`）本地自动化工具，产物面向 **Cadence · 落韵 v1.2**。
> 版本：0.1.0 ｜ 平台：Windows 10/11 64 位 ｜ 运行方式：CLI、本机 Web 界面、无黑框桌面版（`pdf2score.exe`）
> 界面展示品牌名为 **拾谱 · ScoreLoom**；底层 Python 包名、CLI 命令、可执行文件与数据目录仍保留 `pdf2score` 以保持兼容。
> 本文档为人类可读的功能与架构总览；给 AI/协作者的精简硬约束见 `AGENTS.md`。

---

## 1. 项目定位与原则

| 维度 | 说明 |
|---|---|
| 做什么 | 把清晰的印刷钢琴谱 PDF 转换成可导入 Cadence 的 `.mxl`，并输出 JSON 质检摘要 |
| 不做什么 | 不做 MIDI 导出、不内置 OMR 算法、不打包 Audiveris/homr 及其模型、不联网下载曲谱 |
| OMR 引擎 | 默认外部 **Audiveris 5.11.0**（印刷 PDF）；可选外部 **homr 1.0.0**（扫描/拍照 PDF 与 PNG/JPG/JPEG，独立 `.venv-homr` 或 `uv tool install "homr[cpu]"`）；均以子进程调用（AGPL-3.0 边界） |
| 数据边界 | 全程本机回环（`127.0.0.1`），无云端、无遥测；前端零外部 CDN 资源，可离线使用 |
| 质量红线 | 禁止向终端/界面打印 MusicXML 原文；只输出精简 JSON 摘要与日志末尾 ≤40 行 |

当前阶段为 **路线 A（印刷谱优先）**，并已完成从 CLI 到本地 Web UI、再到单目录版 `.exe` 的交付闭环。

---

## 2. 功能清单

### 2.1 核心转换
- 输入：单个 `.pdf`（校验扩展名、实际存在、`%PDF-` 文件头；Web 端限制 50 MB）。
- 输出：`.mxl`（默认）、裸 `.musicxml`、或两者同时（`--format both`）。
- 输出文件名沿用原 PDF 名（保留中文、空格、括号，仅替换 Windows 非法字符）；`.mxl` 内部固定为 ASCII 的 `score.musicxml`。
- 每次转换自动跑质检，返回 11 字段 JSON 摘要。
- 转换成功后自动登记到 `output/index.json`（原曲名 ↔ 产物映射）；登记失败不影响转换结果。

### 2.2 质检（`verify_musicxml.py`）
- 输入 `.mxl` / `.musicxml` / `.xml`，只输出 JSON：

```json
{
  "format": "score-partwise",
  "partCount": 2,
  "staffCount": 2,
  "measureCount": 31,
  "noteCount": 332,
  "hasTempo": false,
  "validFingerings": 0,
  "invalidFingerings": 0,
  "outOfRangeNotes": 0,
  "unmatchedTies": 0,
  "warnings": ["missing <key>", "missing <sound tempo>"]
}
```

- 判定规则见 §6.2。

### 2.3 曲名对照清单（`output/index.json`）
- 记录原 PDF 名、可编辑显示名、引擎/版本、耗时、大小、质检摘要、警告。
- 自动扫描 `output/` 中未登记的既有 `.mxl`，展示为「历史产物」，不移动、不破坏旧文件。
- 支持改显示名、下载、资源管理器定位、删除记录（可选同时删文件，二次确认）。
- 删除记录但不删文件时写入 `ignored`，避免历史扫描又把它冒出来。

### 2.4 三种使用入口
| 入口 | 说明 |
|---|---|
| CLI | `pdf2score.cli`：`convert / verify / engines / ui` 四个子命令，结果 JSON 输出到 stdout |
| 本机 Web 界面 | FastAPI + 单页原生 HTML/CSS/JS，默认 `127.0.0.1:8765`，自动开浏览器 |
| 桌面版 | `dist/pdf2score/pdf2score.exe`：内嵌 uvicorn + pywebview(WebView2) 无黑框窗口，免装 Python |

### 2.5 界面能力（白色系画廊风，对齐 Cadence）
- 顶栏：`拾谱 · ScoreLoom` 标题、浅色 / 深色主题切换按钮、Audiveris / homr 引擎状态徽标。
- 拖拽转换卡：拖入或点击选 PDF、引擎选择、主操作按钮、实时计时与阶段、后台任务轮询。
- 最近结果卡：`partCount / staffCount / measureCount / noteCount / validFingerings` 指标、柔和琥珀警告条、下载 `.mxl`、打开输出目录、折叠的日志末尾 40 行。
- 清单卡：搜索过滤、点击改名、下载 / 定位 / 两段删除。
- 引擎设置：未检测到 Audiveris 时给出安装引导与路径输入；桌面态可弹原生文件选择框；页脚显示数据目录并可打开。
- 设计令牌：背景 `#FAFAFA`、卡片 `#FFFFFF` + `1px #E4E4E7`、文字 `#18181B` / `#71717A`、强调 `#D97706`（悬停 `#B45309`、浅底 `#FEF3C7`）、辅助 `#64748B`、错误 `#B91C1C` / `#FEF2F2`；数字与路径用等宽字体。

---

## 3. 总体架构

```mermaid
flowchart TB
    subgraph Entry["入口层"]
        CLI["cli.py<br/>convert / verify / engines / ui"]
        WEB["web.py<br/>FastAPI + 串行任务队列"]
        DESKTOP["desktop.py<br/>uvicorn(空闲端口) + pywebview"]
        VPY["verify_musicxml.py<br/>薄入口"]
        UI["static/index.html<br/>原生 HTML+CSS+JS"]
    end

    subgraph Core["编排与质检"]
        PIPE["pipeline.py<br/>暂存→引擎→打包→校验→复制→登记"]
        VERIFY["verify.py<br/>JSON 摘要校验"]
        MXLP["mxl.py<br/>规范化 + .mxl 打包/解包"]
        CAT["catalog.py<br/>output/index.json 清单"]
    end

    subgraph Engines["OMR 适配层"]
        BASE["engines/base.py<br/>OmrEngine 协议 + EngineError"]
        AUD["engines/audiveris.py"]
        HOMR["engines/homr.py<br/>仅接口占位"]
    end

    subgraph Support["支撑层"]
        PATHS["paths.py<br/>目录解析/暂存/原子写/日志尾部"]
        CFG["config.py<br/>engines.toml + settings.json + Audiveris 探测"]
        MODELS["models.py<br/>EngineStatus/Options/Result/ConversionResult"]
    end

    subgraph External["外部与本机资源"]
        AUDEXE["Audiveris.exe 5.11.0<br/>外部独立安装"]
        DATA["数据目录 output/ work/ logs/ config/"]
        RES["只读资源 static/index.html<br/>config/engines.toml"]
    end

    UI --> WEB
    DESKTOP --> WEB
    DESKTOP --> UI
    CLI --> PIPE
    WEB --> PIPE
    VPY --> VERIFY
    PIPE --> AUD
    PIPE --> HOMR
    PIPE --> MXLP
    PIPE --> VERIFY
    PIPE --> CAT
    AUD --> BASE
    HOMR --> BASE
    CLI --> CFG
    WEB --> CFG
    PIPE --> PATHS
    PIPE --> DATA
    CAT --> DATA
    AUD --> AUDEXE
    WEB --> RES
    DESKTOP --> RES
```

**分层职责一句话：**
- **入口层**只做参数解析、HTTP/窗口生命周期、状态展示；不直接调用 OMR 引擎、不解析 XML。
- **编排层** `pipeline.convert_pdf` 是唯一转换主干，CLI 与 Web 共用。
- **适配层**把外部命令行工具包装成统一 `probe()` / `convert()`。
- **支撑层**负责路径、配置、原子写、数据模型。

---

## 4. 转换流水线（`pipeline.convert_pdf`）

```
PDF ──► 暂存 work/<job_id>/input.pdf（ASCII 路径）
     ──► Engine.convert()：调用外部 Audiveris
            输出 work/<job_id>/audiveris_out/**（.omr + .mxl/.musicxml + 引擎日志）
     ──► 读取引擎导出的 MusicXML（优先 *.mxl，其次 *.musicxml）
     ──► normalize_musicxml_bytes：去 BOM、声明改为 UTF-8、校验 score-partwise
     ──► pack_mxl：写 META-INF/container.xml(/) + score.musicxml → work/<job_id>/final/score.mxl
     ──► copy_to_target：临时文件 + os.replace 原子复制到 output/<原PDF名>.mxl
     ──► verify_file：生成 11 字段 JSON 摘要
     ──► catalog.register_conversion：写入 output/index.json
     ──► 写 logs/last_run.log（作业头 + 引擎日志 + pipeline 尾注）
```

关键点：
- **中文/空格路径安全**：输入一律先复制到纯 ASCII 的 `work/<job_id>/input.pdf` 再交给引擎；最终产物由 Python 复制回用户路径。中间全程 `pathlib.Path`。
- **子进程规范**：全部 `subprocess.run([...], shell=False, encoding="utf-8", errors="replace", timeout=...)`。
- **日志约定**：`logs/last_run.log` 为单文件覆盖写（原子替换），包含作业头、引擎原始输出、`status=OK/ERROR`、输出路径、`verify=<JSON>`；终端与界面只读末尾 40 行。
- **显式文件输出**：`--out` 传目录时沿用原 PDF 名；传 `.mxl/.musicxml` 显式文件路径时以该文件名输出。
- **不清残留**：`work/<job_id>/` 保留供排障（在 `.gitignore` 内，不入库）。

---

## 5. 双引擎适配层

### 5.1 统一接口（`engines/base.py`）

```python
class OmrEngine(ABC):
    name: str
    def probe(self) -> EngineStatus        # 是否安装/可用/版本/路径
    def convert(self, pdf: Path, job_dir: Path, options: EngineOptions) -> EngineResult
```

`EngineError(code, message, log_path=..., details=...)` 携带稳定错误码，供 CLI / Web 结构化展示。

### 5.2 Audiveris 适配器（已实测）

- 版本：`Audiveris.exe -version` → `Audiveris 5.11.0`（内置 Java 25 运行时，无需单独装 Java）。
- 实际调用参数（`config/engines.toml` 权威，**不加 `-force`**）：

```
Audiveris.exe -batch -export -output <work/<job_id>/audiveris_out> -transcribe <work/<job_id>/input.pdf>
```

- **重要坑**：Audiveris 5.11.0 对全新 book 使用 `-force` 会在 `SheetStub.reachStep` 抛 `NullPointerException` 并返回码 1。每个任务都使用全新 `work/<job_id>`，故移除 `-force`。
- 输出定位：在 `audiveris_out/` 下 `rglob("*.mxl") + rglob("*.musicxml")`，优先 `.mxl`、其次按修改时间倒序，兼容子目录。
- 探测：`probe()` 执行 `-version`，从输出解析 `Version:` 与 `Java VM:`；失败时在 `details` 附带 `returncode` 与 300 字符尾部（用于排障）。

| 错误码 | 触发条件 |
|---|---|
| `ENGINE_NOT_INSTALLED` | 找不到 `Audiveris.exe` |
| `INPUT_NOT_FOUND` | 暂存 PDF 不存在 |
| `ENGINE_TIMEOUT` | 超过 `timeout_seconds`（默认 600s） |
| `ENGINE_LAUNCH_FAILED` | 启动进程 OSError |
| `ENGINE_FAILED` | 进程返回码非 0 |
| `ENGINE_NO_OUTPUT` | 返回 0 但无 `.mxl/.musicxml` |

### 5.3 homr 外部适配器（已实测 1.0.0）

- 适用场景：扫描/拍照 PDF 及 `.png / .jpg / .jpeg` 图片乐谱。
- 解析顺序（`config.resolve_homr_executable`）：`settings.json` 的 `homr_path` → `PDF2SCORE_HOMR` → `engines.toml` → `PATH` → 标准目录（开发态 `.venv-homr\Scripts\homr.exe`、`~/.local/bin/homr.exe`、`%LOCALAPPDATA%\Programs\homr\homr.exe`、`%LOCALAPPDATA%\uv\tools\homr\Scripts\homr.exe`）。
- 实测命令：`homr.exe <work_dir/homr_out/input.<ext>>`（`cwd=homr_out`，`PYTHONUTF8=1`），输出 `homr_out/input.musicxml` 后接入同一套规范化 / 自动修复 / `.mxl` 打包 / 质检 / 校对流水线。
- 严格隔离：禁止装入主 `.venv` 或打包进 `dist/pdf2score/`；首次运行按上游机制自动下载 ONNX 权重。

### 5.4 引擎可执行文件解析（`config.resolve_audiveris_executable`）

优先级（返回 `(path, source)`，都缺失返回 `(None, "missing")` 不抛异常）：

1. 用户设置：`<data_dir>/config/settings.json` 的 `audiveris_path` → `source=settings`
2. 环境变量 `PDF2SCORE_AUDIVERIS`（开发/测试覆盖）→ `source=env`
3. `config/engines.toml` 的 `[engines.audiveris].executable` → `source=config`
4. `PATH` 中的 `Audiveris.exe` / `Audiveris` → `source=PATH`
5. 标准目录：`C:\Program Files\Audiveris\Audiveris.exe`、`C:\Program Files (x86)\Audiveris\Audiveris.exe`、`%LOCALAPPDATA%\Programs\Audiveris\Audiveris.exe` → `source=standard`

---

## 6. 数据格式契约

### 6.1 MusicXML 与 `.mxl`
- 主 XML：UTF-8 **无 BOM**，XML 声明统一为 `encoding="UTF-8"`，根元素必须是 `<score-partwise>`（否则抛 `MxlError`）。
- `.mxl` 为 ZIP 包，固定成员：
  - `META-INF/container.xml`（`full-path="score.musicxml"`，**只用正斜杠**）；
  - `score.musicxml`（主 XML 文件名满足 `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(musicxml|xml)$`，拒绝绝对路径、`..`、盘符）。
- 读取 `.mxl` 时按 `container.xml` 定位 rootfile，兼容反斜杠归一化。
- 打包使用临时文件 + `os.replace` 原子落盘。
- **注意**：原 PDF 的中文名只体现在最外层产物文件名（如 `output\大鱼海棠（新手入门版）含指法.mxl`），`.mxl` 内部结构始终为 ASCII。

### 6.2 质检规则（`verify.verify_file`）
| 字段 | 规则 |
|---|---|
| `format` | 根元素本地名，应为 `score-partwise`，否则告警 |
| `partCount` / `measureCount` | `<part>` 数量；`measureCount` 取各 part 小节数的最大值 |
| `staffCount` | 各 part 中 `<staves>` 声明值与 `<note><staff>` 实际用值的最大者之和 |
| `noteCount` | 含 `<pitch>` 的 `<note>` 数（休止符不计） |
| `hasTempo` | 存在 `<sound tempo="...">` 且数值 > 0 |
| `validFingerings` / `invalidFingerings` | `<fingering>` 文本严格为 `1`–`5` 的唯一字符计有效；其余（如 `l`、`1-2`、`0`、`6`）计无效 |
| `outOfRangeNotes` | 按 MIDI 计算（`(octave+1)*12 + 半音 + alter`）超出钢琴音域 `21–108`（A0–C8）的音符数 |
| `unmatchedTies` | 按 `(part, staff, voice, step, alter, octave)` 分组配对 `<tie type="start/stop">`：多余的 `stop` 与未闭合的 `start` 均计入；非 start/stop 类型告警 |

告警项包括：根元素非 `score-partwise`、无 part、缺 `<divisions>`、布局不符合「1 part × 2 staves」或「2 parts × 2 staves」、缺 `<key>` / `<time>` / `<sound tempo>`、多个 part 小节数不一致、音高不完整、无效指法、超音域、未配对连线、不支持的 tie 类型。

### 6.3 `output/index.json`

```json
{
  "version": 1,
  "entries": [
    {
      "outputFile": "大鱼海棠（新手入门版）含指法.mxl",
      "originalName": "大鱼海棠（新手入门版）含指法.pdf",
      "displayTitle": "大鱼海棠（新手入门版）含指法",
      "engine": "audiveris",
      "engineVersion": "5.11.0",
      "createdAt": "2026-12-17T15:47:00+08:00",
      "elapsedSec": 21.66,
      "sizeBytes": 5183,
      "summary": { "...": "verify 11 字段摘要" },
      "warnings": ["missing <key>", "missing <sound tempo>"],
      "historical": false,
      "external": false
    }
  ],
  "ignored": []
}
```

- `outputFile` 是相对 `output/` 的正斜杠路径（可含子目录，最多 4 层）。
- 历史产物（磁盘存在但不在 `index.json`）运行时动态合成：`originalName=""`、`displayTitle` 取文件名 stem、`historical=true`，不写盘。
- 对外 API 返回的条目额外带 `exists` 与 `downloadUrl`。
- 写入方式：`json.dumps(ensure_ascii=False, indent=2)` → 临时文件 `.tmp-<hex>` → `os.replace`，UTF-8 无 BOM。
- `ignored` 记录「只删记录不删文件」的相对路径，避免历史扫描复活。

---

## 7. 运行期目录与路径解析（`paths.py`）

| 概念 | 开发态（CLI / unittest / `start_ui.bat`） | 冻结态（`.exe`） |
|---|---|---|
| 只读资源 `resource_dir()` | 仓库根 | `sys._MEIPASS`（即 `dist/pdf2score/_internal/`） |
| `static_dir()` | `src/pdf2score/static/` | `<resource>/pdf2score/static/` |
| `default_config_path()` | `<repo>/config/engines.toml` | `<resource>/config/engines.toml` |
| 可写数据 `data_dir()` | 仓库根 | `%LOCALAPPDATA%\pdf2score\` |

`data_dir()` 三级优先级：**`PDF2SCORE_DATA_DIR` 环境变量** > 冻结态 `%LOCALAPPDATA%\pdf2score`（兜底 `~/AppData/Local/pdf2score`） > 仓库根。

数据目录内固定子目录：`output/`（产物 + `index.json`）、`work/`（`<job_id>/` 与 `web_uploads/`）、`logs/`（`last_run.log`、`desktop.log`）、`config/`（`settings.json`）；启动时自动创建。

其他工具函数：
- `new_job_id()`：`YYYYMMDDTHHMMSSZ-<8位hex>`（UTC）。
- `natural_stem()`：保留中文与空格，替换 `<>:"/\|?*` 与控制字符，处理 `CON/PRN/AUX/NUL/COM1-9/LPT1-9` 保留名、最长 100 字符；为空回退 `safe_ascii_stem()`（中文名取 `score-<sha1前8位>`）。
- `stage_input_pdf()` / `copy_to_target()` / `write_text_atomic()`：校验 + 原子写。

**从旧开发环境迁移到桌面版**：把旧 `output/` 下 `.mxl` 直接复制到 `%LOCALAPPDATA%\pdf2score\output\`，刷新页面即作为历史产物出现；旧 `output/` 原文件不受影响。

---

## 8. Web 后端与 API（`web.py`）

### 8.1 运行模型
- FastAPI 应用；`create_app(root=None, convert_fn=None)` 可注入临时目录与 mock 转换函数（测试用）。
- `JobManager`：**单后台工作线程 + 队列（maxsize=16）**串行执行转换，防止并发打满内存或互相覆盖 `logs/last_run.log`；队列满返回 `429 QUEUE_FULL`。
- 任务状态机：`queued → running → succeeded / failed`，内存字典保存（重启即清空；历史结果仍可从 `index.json` 读取）。
- 转换唯一路径：`pipeline.convert_pdf(...)`，Web 层不直接 `subprocess` 调 OMR。
- 启动绑定：CLI / `web.py` 只允许回环地址（`127.0.0.1` / `localhost` / `::1`），拒绝 `0.0.0.0`；端口被占用给出改用 `--port` 的提示并退出码 1。

### 8.2 上传校验（`POST /api/convert`）
1. `engine` 必须为 `audiveris` 或 `homr`，否则 `400 UNKNOWN_ENGINE`。
2. 文件名取路径 basename，必须以 `.pdf` 结尾，否则 `400 INVALID_PDF`。
3. 文件流式写入 `work/web_uploads/<token>/<清理后文件名>`，累计超过 **50 MB** 则 `413 FILE_TOO_LARGE` 并清理临时文件。
4. 读前 5 字节必须为 `%PDF-`，否则 `400 INVALID_PDF` 并清理。
5. 提交队列，返回 `{jobId, status}`；前端轮询 `GET /api/jobs/{job_id}`。
   - 轮询返回：`status / stage / elapsedSec / engine / engineVersion / originalName / summary / warnings / outputs[] / outputFile / error{code,message} / logTail[≤40] / logTailLimit`。

### 8.3 接口一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 返回 `static/index.html`（静态资源挂于 `/static/app.css` 与 `/static/app.js`） |
| GET | `/api/health` | 零开销存活检查 `{"ok": true}` |
| GET | `/api/engines` | `{defaultEngine, engines:[{name, installed, available, version, executable, message, details, resolvedPath, source}]}` |
| GET | `/api/settings` | `{dataDir, outputDir, settingsFile, desktop, audiverisPath, audiverisSource, audiverisSaved}` |
| POST | `/api/settings/audiveris` | Body `{path}`；校验为存在且后缀 `.exe` 的普通文件，写入 `settings.json` 并立即强制重新探测，返回 `{ok, audiverisAvailable, settings, engines}`；非法 `400 INVALID_AUDIVERIS_PATH` |
| POST | `/api/settings/reveal-data` | Windows 资源管理器打开数据目录 |
| POST | `/api/convert` | `multipart/form-data`：`file` + `engine` + `conflict`；返回 `{jobId, status}` |
| GET | `/api/jobs` | `{jobs, activeCount, queuedCount, total}` |
| GET | `/api/jobs/{job_id}` | 任务快照；不存在 `404 JOB_NOT_FOUND` |
| POST | `/api/jobs/{job_id}/cancel` | 取消排队或运行中任务 |
| POST | `/api/maintenance/cleanup-work` | 清理非活跃临时目录 |
| GET | `/api/history` | `{entries, outputDir, count}`；每项带 `downloadUrl` |
| GET | `/api/artifacts/download?file=` | 下载 `.mxl/.musicxml`（`application/octet-stream`，`filename` 保留原产物名） |
| POST | `/api/history/rename` | Body `{outputFile, displayTitle}`；空/超 160 字符拒绝 |
| POST | `/api/history/delete` | Body `{outputFile, deleteFile=false}`；`deleteFile=false` 仅删记录并写入 `ignored`，`true` 同时删文件 |
| POST | `/api/history/reveal` | Body `{outputFile?}`；有文件则 `explorer /select,<path>`，否则打开输出目录 |

### 8.4 路径与安全校验
- `catalog.normalize_rel_path()`：拒绝空串、绝对路径、含 `:`、`\x00` 的反斜杠归一化路径、`..`/`.`、超过 4 层、非 `.mxl/.musicxml` 后缀。
- `catalog.resolve_artifact()`：`(output_dir / rel).resolve()` 必须仍位于 `output_dir` 内且为文件。
- 下载、改名、删除、定位、任务输出相对路径全部走这两个函数；错误映射：`CatalogError → 400 BAD_PATH`，`FileNotFoundError → 404 NOT_FOUND`。
- 调用资源管理器：`subprocess.run(["explorer.exe", f"/select,{target}"], shell=False, ...)`（列表传参，不做字符串拼接）。

### 8.5 错误码速查
`UNKNOWN_ENGINE` `INVALID_PDF` `FILE_TOO_LARGE` `QUEUE_FULL` `JOB_NOT_FOUND` `NOT_FOUND` `BAD_PATH` `INVALID_AUDIVERIS_PATH` `UNSUPPORTED_OS` `REVEAL_FAILED`，以及引擎侧的 `ENGINE_*` 系列。

---

## 9. 桌面入口（`desktop.py` / `pywebview` + `PyInstaller`）

### 9.1 启动时序
1. `multiprocessing.freeze_support()`；调用 `paths.ensure_data_dirs()` 创建 `output/work/logs/config`。
2. `_setup_log_streams()`：冻结态或无控制台时，把 `sys.stdout/sys.stderr` 重定向到 `logs/desktop.log`（实现 `write/flush/isatty/fileno` 的 `_LogFileStream`，`isatty()` 返回 `False`）。
3. `find_free_port("127.0.0.1")` 绑定端口 0 取空闲端口，避免写死 8765 冲突。
4. 后台守护线程运行 `uvicorn.Server(Config(app, host="127.0.0.1", port=port, log_config=None, access_log=False, log_level="critical"))` —— **`log_config=None` 是 `--noconsole` 构建不闪退的关键**（默认日志格式化会调用 `isatty()`）。
5. 轮询 `http://127.0.0.1:<port>/api/engines` 最长 25 秒等待就绪。
6. 检查 Edge WebView2 Runtime（目录 + 注册表 `EdgeUpdate\Clients\{F3017226-...}` 的 `pv`）；缺失时用 `MessageBoxW` 中文提示并退出。
7. 开启 `webview.settings["ALLOW_DOWNLOADS"] = True`（pywebview 6.2.1 默认 `False`，不开启页面下载按钮会静默失效）与 `OPEN_EXTERNAL_LINKS_IN_BROWSER = True`。
8. 创建窗口：标题 `pdf2score`、`1060×760`、最小 `780×560`、背景 `#FAFAFA`、`js_api=DesktopApi()`、`text_select=True`；`webview.start(gui="edgechromium")`。
9. 监听 `window.events.closed`：置 `server.should_exit = True` 并 `join` 线程（≤5s），进程随窗口干净退出，无端口/进程残留。

### 9.2 细节与踩坑记录
- **`DesktopApi._window` 必须私有下划线命名**：pywebview 会递归内省 `js_api` 的公开属性，公开窗口引用会跨线程遍历整个 WebView2 COM 树并刷出大量错误日志。`choose_audiveris()` 通过 `window.create_file_dialog(FileDialog.OPEN, ...)` 返回所选 `Audiveris.exe` 路径。
- 启动任何阶段异常：`MessageBoxW` 弹简短中文错误 + 指向 `desktop.log`，不会静默消失。
- 冻结入口薄壳 `run_desktop.py` 仅调用 `pdf2score.desktop.main()`。

---

## 10. 打包与分发

### 10.1 PyInstaller 配置（`pdf2score.spec`）
- 模式：**onedir**（`exclude_binaries=True` + `COLLECT`），`console=False`，`name="pdf2score"`，入口 `run_desktop.py`。
- 数据文件：`src/pdf2score/static/index.html` → `pdf2score/static/`；`config/engines.toml` → `config/`（与 `paths.resource_dir()` 对齐）。
- 隐式导入按实际安装版本核对后列入：`webview.platforms.winforms`、`webview.platforms.edgechromium`、`uvicorn.logging` / `uvicorn.loops.auto` / `uvicorn.protocols.http.auto` / `uvicorn.protocols.http.h11_impl` / `uvicorn.protocols.websockets.auto` / `uvicorn.lifespan.on` / `uvicorn.lifespan.off`，以及 `fastapi`、`starlette`、`multipart`、`python_multipart`、`fitz`/`pymupdf`、`clr_loader`、`pythonnet`、`anyio`、`h11`、`pydantic`、`pydantic_core` 等。
- **不打包** `Audiveris.exe` / JRE / `samples/` / `output/` / `.venv/`。

### 10.2 构建与产物
```powershell
# 等价于双击 build_exe.bat（纯 ASCII，先 cd /d "%~dp0"）
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean pdf2score.spec
```

| 项 | 值 |
|---|---|
| 产物目录 | `dist\pdf2score\`（`pdf2score.exe` + `_internal\`；已移除未使用的 `pymupdf`，约 36.7 MB） |
| 分发压缩包 | `dist\pdf2score-0.1.0-win64.zip`（如需分发请基于最新 `dist\pdf2score\` 重新压缩） |
| 内嵌资源检查 | `_internal\pdf2score\static\index.html` / `app.css` / `app.js`、`_internal\config\engines.toml` 均在包内 |

### 10.3 分发给他人
- **必须发整个文件夹或 zip**，只发 `pdf2score.exe` 无法运行。
- 接收方要求：Windows 10/11 64 位；WebView2 Runtime（Win11 自带，Win10 缺失会弹窗引导）；**自行安装 Audiveris**（`Audiveris-5.11.0.msi` 等自带 JRE 的官方 Windows 包；程序内可手动指定路径）。
- 未做代码签名：首次运行可能出现 SmartScreen「Windows 已保护你的电脑」，需点「更多信息 → 仍要运行」。
- 数据与卸载：程序不写注册表；用户数据在 `%LOCALAPPDATA%\pdf2score\`；删除程序文件夹即卸载，用户数据需手动清理。
- 合规状态：已补充 `THIRD_PARTY_NOTICES.md`（Audiveris 为 AGPL-3.0，以独立进程调用、不随包分发；未使用的 PyMuPDF 已移除）；项目自身 `LICENSE` 如需对外开源可按需补充。

---

## 11. 配置说明

`config/engines.toml`（只读资源，随包携带）：

```toml
[general]
default_engine = "audiveris"
timeout_seconds = 600
log_tail_lines = 40

[engines.audiveris]
executable = "C:\\Program Files\\Audiveris\\Audiveris.exe"
args = ["-batch", "-export", "-output", "{output_dir}", "-transcribe", "{input_pdf}"]

[engines.homr]
enabled = false
```

占位符 `{output_dir}`、`{input_pdf}` 由适配器替换；`log_tail_lines` 上限被代码钳制为 40。

用户设置 `<data_dir>/config/settings.json`（UTF-8 无 BOM 原子写，可叠加字段）：

```json
{"audiveris_path": "D:\\Tools\\Audiveris\\Audiveris.exe"}
```

环境变量：
- `PDF2SCORE_DATA_DIR`：隔离数据目录（测试/多实例）。
- `PDF2SCORE_AUDIVERIS`：开发态直接指定 Audiveris 路径（位于 settings 之后、toml 之前）。
- `PDF2SCORE_CONFIG`：覆盖 `engines.toml` 路径（加载配置时）。

---

## 12. 工程约束与安全设计

| 主题 | 措施 |
|---|---|
| 路径安全 | 全部 `pathlib`；API 层防 `..`、绝对路径、盘符、非法后缀；`output/` 外的产物登记标 `external` 仅存文件名 |
| 子进程安全 | 一律列表传参、`shell=False`、显式 `encoding="utf-8", errors="replace"`、超时控制 |
| 并发与稳定性 | 单工作线程串行队列；`last_run.log` 原子覆盖；catalog 失败不影响转换；队列满快速失败 |
| 日志体积 | 终端/界面只显示末尾 40 行；校验器不打印 XML；构建与测试日志截断查看 |
| 网络隔离 | 只监听回环；不提供非回环绑定；无外部 CDN、无自动更新、不联网安装软件 |
| 数据完整性 | `.mxl`、MusicXML、`index.json`、`settings.json`、日志、复制产物均为临时文件 + `os.replace` 原子写 |
| 不破坏旧数据 | 历史产物只读扫描；改显示名仅写 `index.json`；默认删除不动文件 |
| 双项目隔离 | 严禁读取或修改 `E:\ChatGPT_workspace\钢琴app开发` |

---

## 13. 模块索引

| 文件 | 职责 | 关键点 |
|---|---|---|
| `src/pdf2score/cli.py` | CLI：`convert`（退出码 0/3/1）、`verify`、`engines`、`ui` | stdout 输出 JSON，日志尾部走 stderr |
| `src/pdf2score/pipeline.py` | 唯一转换主干 | `convert_pdf(pdf, engine=..., output=..., output_format=..., root=..., timeout_seconds=...)` |
| `src/pdf2score/engines/registry.py` | 统一引擎注册表 | `ENGINE_NAMES`、`build_engine()`、`probe_all_engines()`，CLI 与 Web 共用 |
| `src/pdf2score/engines/base.py` | `OmrEngine` ABC + `EngineError` | `to_dict()` 结构化错误 |
| `src/pdf2score/engines/audiveris.py` | Audiveris 适配器 | 探测缓存、流式 `Popen` 进度解析与取消、无黑框标志、错误分类 |
| `src/pdf2score/engines/homr.py` | 外部 homr 适配器 | 探测缓存、metadata 版本读取、PDF/PNG/JPG 隔离运行、流式进度与取消 |
| `src/pdf2score/mxl.py` | MusicXML 规范化与 `.mxl` 打包/解包 | `normalize_musicxml`、`pack_mxl`、解压上限校验、`write_musicxml`、`repack_to_mxl` |
| `src/pdf2score/verify.py` | 质检核心 | 11 字段摘要；`verify_element()`、`verify_xml_bytes()`、`verify_file()`、`main()` |
| `verify_musicxml.py` | 根目录薄入口 | 等价于 `python -m pdf2score.verify` |
| `src/pdf2score/catalog.py` | 清单 | 线程锁保护；`list_entries`、`register_conversion`、`update_display_title`、`delete_entry`、`resolve_artifact` |
| `src/pdf2score/web.py` | FastAPI 应用 + `JobManager` | 本机 Host/Origin 安全中间件、队列取消/列表、上传自动清理、`create_app()`、`run_ui()` |
| `src/pdf2score/desktop.py` | 无控制台桌面入口 | uvicorn + pywebview + 单实例互斥锁 + 日志 2 MB 轮转 + 退出清理子进程树 |
| `src/pdf2score/preprocess.py` | 预处理与 OCR 体检 | `-sheets` 页码解析、纯标准库 PDF 体检、Audiveris `tessdata` 语言包检测 |
| `src/pdf2score/postprocess.py` | 智能后处理与自动修复 | 双 `<part>` 合并双谱表、清孤立连线、指法 OCR 归正、超音域处理、元信息注入 |
| `src/pdf2score/score_editor.py` | 结构化编辑与对比 | 小节级诊断、原地编辑/自动备份/还原、`compare_scores()` 差异比对 |
| `src/pdf2score/ai_assist.py` | 可选 VLM 辅助 | 默认关闭，支持 Gemini / OpenAI 兼容元信息提取与异常小节诊断（密钥脱敏） |
| `src/pdf2score/static/` | 零构建链前端 | `index.html` + `app.css` + `app.js` + `editor.css` + `editor.js`（含 SVG 校对工作台与试听） |
| `THIRD_PARTY_NOTICES.md` | 第三方许可声明 | 外部 Audiveris 边界与运行期依赖清单 |
| `src/pdf2score/paths.py` | 目录解析/暂存/原子写/日志尾部 | 开发态、冻结态、环境变量三模式 |
| `src/pdf2score/config.py` | 配置与探测 | `load_config`、`load_settings`、`save_settings`、`resolve_audiveris_executable` |
| `src/pdf2score/models.py` | 数据类 | `EngineStatus`、`EngineOptions`、`EngineResult`、`ConversionResult` |
| `run_desktop.py` | 冻结入口薄壳 | 调用 `desktop.main()` |
| `pdf2score.spec` / `build_exe.bat` | 打包配置与脚本 | onedir，无黑框 |
| `start_ui.bat` | 开发态一键启动 UI | 纯 ASCII |

---

## 14. 测试与验收

**测试统计：42 项全部通过**（`.venv\Scripts\python.exe -m unittest discover -s tests -t .`）

| 测试文件 | 数量 | 覆盖内容 |
|---|---|---|
| `tests/test_verify.py` | 8 | 正常双谱表摘要、缺 tempo、非法指法、超音域、孤立 tie、`verify_musicxml.py` 输出不含 XML |
| `tests/test_mxl.py` | 5 | 去 BOM、`container.xml` 斜杠、ASCII rootfile、拒绝非 `score-partwise` 与非法 rootfile |
| `tests/test_pipeline.py` | 4 | 暂存/中文空格路径/`natural_stem`、mock 引擎端到端转换与登记 |
| `tests/test_catalog.py` | 7 | 原子读写、中文空格原名、历史 `score-86475122.mxl` 兼容、改名、删除与 `ignored`、路径穿越拦截 |
| `tests/test_web.py` | 6 | 非 PDF/假 PDF/未知引擎、任务轮询、下载中文名、改名、两段删除、路径穿越、homr 结构化失败 |
| `tests/test_paths.py` | 12 | 三种路径模式、Audiveris 探测优先级、settings API 拒绝/持久化 |

**Fixture（手写微型 MusicXML，无版权内容）**：`good_piano`、`missing_tempo`、`bad_fingering`、`out_of_range`、`unmatched_tie`、`good_piano.mxl`。

**真实样张实测基线**（`samples\大鱼海棠（新手入门版）含指法.pdf`，2 页）：
- 主流程 23.6s（引擎 21.7s），中文+空格路径回归 24.7s；两次摘要一致。
- 摘要：`2 parts / 2 staves / 31 measures / 332 notes`，`warnings: ["missing <key>", "missing <sound tempo>"]`。
- 桌面版端到端：exe 内探测 `Audiveris 5.11.0`、中文 PDF 转出、`taskkill` 后 1 秒内优雅退出。

---

## 15. 已知限制与后续路线

1. **未安装 Tesseract 语言包**：Audiveris 跳过 `TEXTS` 步骤，音符/小节/谱表/`.mxl` 导出不受影响；但速度 `<sound tempo>`、调号 `<key>`、指法 `<fingering>` 可能缺失（实测原始导出即无这些元素）。需要时补装 `eng.traineddata`，或由 Cadence/MuseScore 人工补全。
2. **无代码签名、无自动更新**：首次运行有 SmartScreen 提示；升级需重新分发 zip。
3. **Web 界面无鉴权**：仅监听回环，设计为本机单用户使用；不要把端口反向代理到公网。
4. **任务状态仅存内存**：关闭重开后任务列表清空，但产物与 `index.json` 保留。
5. **同名覆盖**：同一 PDF 名再次转换会覆盖 `output\` 下同名 `.mxl` 并更新清单记录；需要保留多版本时先在文件名上区分或改显示名。
6. **`homr` 未启用**：无 GPU（AMD，无 CUDA），后续如要支持扫描谱，需单独建 `.venv-homr` 安装 `homr[cpu]` 并实现适配器（`probe/convert` 接口已预留）。
7. **未做 MuseScore 校对与 MIDI 导出**：按需后续接入，作为人工校对/可选导出环节。
8. **法务文件待补**：`LICENSE` 与 `THIRD_PARTY_NOTICES.md` 尚未创建，对外分发前补齐。

---

## 16. 命令速查

```powershell
# 转换（默认走 Audiveris，输出到 <data_dir>/output）
.venv\Scripts\python.exe -m pdf2score.cli convert samples\demo.pdf --engine audiveris --out output
# 同时导出 .musicxml
.venv\Scripts\python.exe -m pdf2score.cli convert samples\demo.pdf --format both

# 校验（只输出 JSON 摘要）
.venv\Scripts\python.exe verify_musicxml.py output\demo.mxl --json

# 引擎状态
.venv\Scripts\python.exe -m pdf2score.cli engines

# 开发态 Web 界面（127.0.0.1:8765）
.venv\Scripts\python.exe -m pdf2score.cli ui --port 8765
.venv\Scripts\python.exe -m pdf2score.web --port 8765 --no-browser
start_ui.bat

# 开发态桌面入口
.venv\Scripts\python.exe -m pdf2score.desktop

# 构建目录版 exe
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean pdf2score.spec
# 或双击 build_exe.bat → dist\pdf2score\pdf2score.exe

# 运行全部单元测试
.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

**退出码**：`convert` 成功 0、引擎错误 3、其它错误 1；`verify` 成功 0、解析失败 1；`ui` 端口占用 1、非回环 host 2。
