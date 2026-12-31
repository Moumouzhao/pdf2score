# pdf2score

PDF / 图片乐谱 → Audiveris / homr → MusicXML（`.mxl` / `.musicxml`）转换与校对工具，目标导入 **Cadence · 落韵 v1.2**。
当前阶段：Step 5 双外部 OMR 引擎（默认 `Audiveris` 印刷 PDF + 可选外部 `homr` 扫描/拍照 PDF 与 PNG/JPG/JPEG），保留无黑框 Windows 目录版桌面程序（`pywebview` + `PyInstaller onedir`）、CLI、`start_ui.bat` 与全部单元测试。不安装 `oemer` / MuseScore，不做 MIDI 导出。桌面版不打包 Audiveris/JRE 与 homr/ONNX/模型，仅以子进程调用外部独立安装的可执行文件。

## 硬性约束

- **绝对禁止访问或改动** `E:\ChatGPT_workspace\钢琴app开发`。
- **禁止向终端打印** `.musicxml`、`.mxl`、`.mid` 的原文或 XML 片段；校验器、适配器、CLI 只输出精简 JSON 摘要或短状态信息。
- OMR 引擎完整日志写入 `logs/last_run.log`；终端只回显末尾 **40 行**以内。
- 不要从网上下载版权曲谱；样张由用户放入 `samples/`。
- 不要凭猜测填写 Audiveris/MuseScore 命令行参数；必须以本机安装版本实测的 `-help` / `--help` / 版本输出为准。
- 不安装 `oemer`、MuseScore；`homr` 仅允许安装于独立隔离环境（如 `.venv-homr` 或用户自装 `uv tool install "homr[cpu]"`），严禁装入主 `.venv` 或打包进 `dist/pdf2score/`（AGPL-3.0 边界与轻量化）。
- 桌面程序本身不改系统环境变量、不访问其它工作区，也不联网静默安装 Audiveris / homr；模型权重仅由用户显式运行外部 `homr` 时按其官方机制下载。
- Web 层禁止另写 `subprocess.run` 调 OMR 引擎；统一调用 `pipeline.convert_pdf`，单工作线程串行执行，避免覆盖 `logs/last_run.log`。
- Web 默认仅绑定 `127.0.0.1:8765`，不得默认暴露 `0.0.0.0`；桌面版绑定 127.0.0.1 的空闲端口。
- 桌面版只做 `onedir`（`dist/pdf2score/pdf2score.exe`），不用 `--onefile`；`console=False`，`uvicorn.Config(log_config=None, access_log=False)`，冻结态 stdout/stderr 重定向到 `logs/desktop.log`。

## 运行期目录（paths.py）

- 只读资源目录 `paths.resource_dir()`：开发态为仓库根；冻结态为 `sys._MEIPASS`（PyInstaller 6 即 `_internal/`）。`static/index.html` 与 `config/engines.toml` 从这里定位。
- 可写数据目录 `paths.data_dir()`：
  1. 环境变量 `PDF2SCORE_DATA_DIR` 优先（测试隔离）；
  2. 冻结态默认 `%LOCALAPPDATA%\pdf2score\`（兜底 `~/AppData/Local/pdf2score`），启动自动创建 `output/`、`work/`、`logs/`、`config/`；
  3. 非冻结态保持仓库根（`output/`、`work/`、`logs/`、`config/`）。
- 用户设置存于 `<data_dir>/config/settings.json`（`audiveris_path`、`homr_path`、`ai_assist`），UTF-8 无 BOM 原子写。
- `Audiveris.exe` 解析顺序（`config.resolve_audiveris_executable`）：用户设置 → 环境变量 `PDF2SCORE_AUDIVERIS`（开发覆盖）→ `engines.toml` → PATH → 标准安装目录；都缺失时返回 `(None, "missing")`，不抛异常。
- `homr.exe` 解析顺序（`config.resolve_homr_executable`）：用户设置 → 环境变量 `PDF2SCORE_HOMR` → `engines.toml` → PATH → 标准安装目录（开发态 `.venv-homr`、`~/.local/bin/homr.exe`、`%LOCALAPPDATA%\Programs\homr\homr.exe`、`%LOCALAPPDATA%\uv\tools\homr\Scripts\homr.exe`）；都缺失时返回 `(None, "missing")`，不抛异常。

## 路径、编码与子进程

- 所有路径处理统一使用 `pathlib.Path`。
- 子进程统一使用列表参数：
  `subprocess.run([exe, *args], shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=...)`。
- 输入 PDF 先暂存/复制到 ASCII 临时目录 `work/<job_id>/input.pdf` 再交给 OMR 引擎；结果先写入临时目录，完成后由 Python 复制到用户目标路径，以兼容中文和空格路径。
- 输出到 `output/` 时，外层产物文件名沿用原 PDF 名（`paths.natural_stem` 仅替换 Windows 非法字符并限制长度）；`.mxl` 内部主 XML 仍固定为 ASCII 的 `score.musicxml`。
- 输出 MusicXML / `.mxl` 主 XML 必须是 UTF-8 无 BOM、`score-partwise`。

## Cadence · 落韵 v1.2 输出契约

- 优先输出 `.mxl`（ZIP 包），兼容裸 `.musicxml`。
- `.mxl` 内 `META-INF/container.xml` 的路径统一用正斜杠 `/`，主 XML 文件名尽量使用 ASCII。
- 优先单 `<part>` 双谱表（`<staves>2</staves>`，`staff 1` = 右手，`staff 2` = 左手）；同时兼容双 `<part>`。
- 关注 `<divisions>`、`<key>`、`<time>`、`<sound tempo>`、`<alter>`、成对 `<tie>`。
- 原生 `<fingering>` 仅保留单字符 `1`–`5`；异常指法在质检 JSON 的 `invalidFingerings` 中统计，不打印音符全文。
- 质检脚本 `verify_musicxml.py` 仅输出以下字段的 JSON 摘要，不打印 XML 原文：
  `format`、`partCount`、`staffCount`、`measureCount`、`noteCount`、`hasTempo`、`validFingerings`、`invalidFingerings`、`outOfRangeNotes`、`unmatchedTies`、`warnings`。

## 双引擎边界

- 默认引擎：`Audiveris`（印刷 PDF）。备选外部引擎：`homr`（扫描/拍照 PDF 及 `.png/.jpg/.jpeg`，独立安装于 `.venv-homr` 或用户环境）。
- 统一适配器接口位于 `src/pdf2score/engines/base.py`：
  `probe() -> EngineStatus`，`convert(pdf, job_dir, options) -> EngineResult`。
- 不从零手写 OMR 算法；适配器只负责组织真实 CLI 调用、收集日志和返回原始 MusicXML 路径。

## 目录结构

```text
AGENTS.md                 本文件（给 AI/协作者的精简硬约束）
ARCHITECTURE.md           人类可读的功能与架构总览（模块、接口、契约、测试、打包）
.gitignore
pyproject.toml
config/engines.toml       引擎可执行文件路径、超时、实测后的参数
src/pdf2score/
  __init__.py
  cli.py                  convert / verify / engines / ui 子命令
  pipeline.py             暂存 → 引擎 → 打包 → 校验 → 复制输出 → 写入 output/index.json
  catalog.py              output/index.json 曲名对照清单（原子写、历史产物兼容、路径校验）
  web.py                  FastAPI 本机界面：上传校验、串行任务队列、历史/下载/定位/删除、设置/引擎路径
  desktop.py              pywebview + 内嵌 uvicorn 桌面入口（空闲端口、无控制台、优雅退出）
  static/index.html       单页白色系前端（原生 HTML+CSS+JS，无构建链）
  models.py               JobOptions / EngineStatus / EngineResult
  paths.py                运行期目录解析（开发/冻结/环境变量）、ASCII job_id、暂存、安全复制
  config.py               engines.toml、settings.json、Audiveris.exe 多级探测
  mxl.py                  .mxl 打包、container.xml、UTF-8 无 BOM
  verify.py               MusicXML 质检核心（仅 JSON 摘要）
  engines/
    base.py               统一适配器协议 + 错误类型
    audiveris.py          已实测参数的 Audiveris 适配器
    homr.py               仅接口与“未安装”结构化提示
verify_musicxml.py        薄入口：python verify_musicxml.py <file> [--json]
start_ui.bat              纯 ASCII 启动脚本：双击启动本机 UI 并打开浏览器
build_exe.bat             纯 ASCII 打包脚本：PyInstaller onedir 构建
pdf2score.spec            PyInstaller 配置（console=False，资源 static/config，不打包 Audiveris）
run_desktop.py            冻结入口薄壳（导入 pdf2score.desktop.main）
tests/                    合成测试与手写微型 MusicXML / .mxl fixture
logs/                     运行时日志（last_run.log / desktop.log，内容不入库）
samples/                  用户样张 PDF（内容不入库）
output/                   转换产物与 index.json 对照清单（内容不入库）
work/                     每次任务的 ASCII 临时目录（不入库）
dist/                     打包产物 dist/pdf2score/（不入库）
build/                    PyInstaller 中间文件（不入库）
```

## 常用命令

```powershell
# 转换（实际参数以引擎探测结果为准）
.venv\Scripts\python.exe -m pdf2score.cli convert samples\demo.pdf --engine audiveris --out output

# 校验（只输出 JSON 摘要）
.venv\Scripts\python.exe verify_musicxml.py output\demo.mxl --json

# 引擎状态
.venv\Scripts\python.exe -m pdf2score.cli engines

# 启动本机界面（127.0.0.1:8765）
.venv\Scripts\python.exe -m pdf2score.cli ui --port 8765
# 或
.venv\Scripts\python.exe -m pdf2score.web --port 8765
# 或双击 start_ui.bat

# 开发态运行桌面入口
.venv\Scripts\python.exe -m pdf2score.desktop

# 打包目录版 exe（等价于双击 build_exe.bat）
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean pdf2score.spec
# 产物：dist\pdf2score\pdf2score.exe
```

## Step 3 界面边界

Step 3 本地轻量界面只能调用 `pdf2score.pipeline` 或 CLI。界面只负责选择文件、选择引擎、展示进度/日志尾部、展示 JSON 摘要与打开输出目录；不得在界面层重复实现 OMR、子进程调用、`.mxl` 打包或 XML 解析。
