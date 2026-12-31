# 拾谱 · ScoreLoom（pdf2score）
> 当前版本：`0.2.0` ｜ 平台：Windows 10 / 11（64 位）

---

## 下载（Windows 64 位）
- **Releases 页面**：https://github.com/Moumouzhao/pdf2score/releases/latest
- **直链下载**：[pdf2score-0.2.0-win64.zip](https://github.com/Moumouzhao/pdf2score/releases/download/v0.2.0/pdf2score-0.2.0-win64.zip)

1. 将压缩包**完整解压**到任意目录（不要只在压缩包内双击运行，也不要只复制单个 `.exe`）。
2. 双击 `pdf2score\pdf2score.exe` 启动桌面窗口（无黑框）。首次运行如遇 SmartScreen 提示，点击「更多信息 → 仍要运行」。
3. 按需独立安装至少一个外部 OMR 引擎（本桌面包不内置引擎与模型）：
   - **Audiveris 5.11.0（清晰印刷 PDF，默认）**：从 [Audiveris Releases](https://github.com/Audiveris/audiveris/releases) 安装自带 JRE 的官方 Windows 包；若顶栏未自动就绪，点击页面内「选择 Audiveris.exe…」保存检测。
   - **homr（扫描/拍照 PDF 及 `.png / .jpg / .jpeg` 图片谱，可选）**：在独立环境中执行 `uv tool install "homr[cpu]"`（首次运行会自动下载约 150 MB ONNX 模型权重，之后可离线使用）；如需手动指定路径，点击页脚「设置 homr 路径」。

---

## 界面预览

### 浅色主界面
![拾谱 · ScoreLoom 浅色主界面](docs/screenshots/home-light.png)

### 深色主界面
![拾谱 · ScoreLoom 深色主界面](docs/screenshots/home-dark.png)

### 内置乐谱校对工作台
![内置乐谱校对工作台](docs/screenshots/proofread-workbench.png)

---

## 核心功能

- **双外部 OMR 引擎**：默认 **Audiveris** 处理印刷 PDF，可选 **homr** 处理扫描/拍照 PDF 与 `.png / .jpg / .jpeg` 图片谱，支持自动探测与页面手动配置路径。
- **预处理、自动修复与质检**：支持 Audiveris 页码筛选与 OCR 语言包体检；转换后可一键自动修复（双 `<part>` 合并双谱表、清理未闭合 `<tie>`、归正异常指法、补齐缺省速度/调号/拍号），并输出精简 11 字段 JSON 质检摘要（不打印 XML 原文）。
- **内置乐谱校对工作台**：左侧对照原谱 PDF / 图片（或临时加载本地原谱），右侧交互式 SVG 大谱表支持 Web Audio 钢琴试听与倍速、点选改音高/移八度/切谱表/补指法 `1–5`/清连线/删噪点/`+ 补音`、异常小节筛选、对比原版与一键还原。
- **可选 AI 辅助（默认关闭）**：可在页脚配置 Gemini 或 OpenAI 兼容接口（API Key 脱敏保存），在校对工作台辅助提取元信息或诊断异常小节。
- **批量排队与产物管理**：支持多文件拖入串行排队、流式进度展示、随时取消任务与同名策略（覆盖 / 自动编号保留）；结果自动登记到 `output/index.json`，支持搜索、改显示名、下载、定位与两段删除。
- **三种入口与双主题**：提供无黑框桌面版（`pdf2score.exe`）、本机 Web 界面（`127.0.0.1:8765`）与 CLI；支持浅色 / 深色切换，零外部 CDN，纯本机回环运行。

---

## 从源码运行

需要 Python 3.11+。在项目虚拟环境 `.venv` 中安装依赖：

```powershell
pip install -e ".[desktop,dev]"
```

常用命令：

```powershell
# 使用 Audiveris 转换印刷 PDF（支持页码筛选、自动修复、缺省速度与保留旧文件）
.venv\Scripts\python.exe -m pdf2score.cli convert samples\demo.pdf --engine audiveris --sheets "1-3" --auto-fix --default-tempo 96 --conflict rename

# 使用 homr 转换扫描/拍照 PDF 或图片谱
.venv\Scripts\python.exe -m pdf2score.cli convert samples\photo.png --engine homr --auto-fix

# 质检（仅输出 JSON 摘要）
.venv\Scripts\python.exe verify_musicxml.py output\demo.mxl --json

# 探测引擎状态
.venv\Scripts\python.exe -m pdf2score.cli engines

# 启动本机 Web 界面（或双击 start_ui.bat）
.venv\Scripts\python.exe -m pdf2score.cli ui --port 8765

# 开发态启动桌面窗口
.venv\Scripts\python.exe -m pdf2score.desktop

# 运行单元测试
.venv\Scripts\python.exe -m unittest discover -s tests -t . -v

# 构建目录版 exe（或双击 build_exe.bat → dist\pdf2score\pdf2score.exe）
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean pdf2score.spec
```

---

## 数据目录与环境变量

| 运行模式 | 可写数据目录 |
|---|---|
| 桌面打包版 | `%LOCALAPPDATA%\pdf2score\` |
| 源码开发态 | 仓库根目录 |

可通过环境变量覆盖：

- `PDF2SCORE_DATA_DIR`：指定独立数据目录（最高优先级）。
- `PDF2SCORE_AUDIVERIS`：直接指定 `Audiveris.exe` 路径（优先级次于 `settings.json`）。
- `PDF2SCORE_HOMR`：直接指定 `homr.exe` 路径（优先级次于 `settings.json`）。
- `PDF2SCORE_CONFIG`：覆盖 `config/engines.toml` 路径。

---

## 注意事项

- **WebView2 Runtime**：桌面版依赖 Microsoft Edge WebView2（Windows 11 自带；Windows 10 缺失时会弹窗引导）。
- **Audiveris 未安装 OCR 语言包时**：音符 / 小节 / 谱表正常导出，但速度（`<sound tempo>`）、调号（`<key>`）或指法可能缺失，可在内置校对工作台直接补齐。
- **homr 使用说明**：暂不支持按页码筛选（需整本/整图转换）；CPU 推理速度取决于页面复杂度与处理器核数；首次运行需联网下载约 150 MB ONNX 模型权重。
- **未做代码签名与自动更新**：首次运行可能触发 SmartScreen 提示；升级请重新解压新版本压缩包。

---

## 相关文档

- 详细架构、模块职责与 API 说明：[ARCHITECTURE.md](ARCHITECTURE.md)
- 第三方依赖与许可边界声明：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
