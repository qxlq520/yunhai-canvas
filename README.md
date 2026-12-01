# 云海 Canvas

![云海 Canvas：每个镜头一张卡，连线表示用了哪张参考图](docs/images/home.webp)

**云海 Canvas 是一款面向 AI 视频创作的开源无限画布工作台。**

**👉 在线体验：[demo.oneops.top](https://demo.oneops.top/)** — 不用装、不用注册，浏览器直接开一个画布试。

**⬇️ Windows 桌面版：[夸克网盘下载](https://pan.quark.cn/s/14fcc3710ebd)**（提取码 `9wnH`）— 不用装 Python、不用命令行，双击安装包就能用。网盘里看 `云海画布-版本专用/windows安装包`，按版本号挑最新的那个；装法与升级见 [DESKTOP.md](docs/DESKTOP.md)。

![Version](https://img.shields.io/badge/version-0.2.41-6366f1)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab)
![Runtime deps](https://img.shields.io/badge/runtime%20deps-6-22c55e)
![License](https://img.shields.io/badge/license-Apache--2.0-blue)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-6b7280)
[![Live Demo](https://img.shields.io/badge/live%20demo-demo.oneops.top-22c55e)](https://demo.oneops.top/)

[在线体验](https://demo.oneops.top/) · [Windows 下载](https://pan.quark.cn/s/14fcc3710ebd) · [它解决什么](#它解决什么) · [功能](#功能) · [界面](#界面) · [跑起来](#跑起来) · [模板](#模板) · [三种跑法](#三种跑法一套后端) · [文档](#文档) · [许可](#许可)

---

## 它解决什么

做一条由十几个镜头组成的片子，难的不是生成某一镜，是改。普通工具里填一次词出一个结果，想改一镜只能整条重来。

这里把每个镜头、每张参考图、每段提示词都做成一张独立卡片，用线连起来表示"这一镜用了哪张图"。于是：

- **改哪一镜，只重新生成哪一镜**，其他镜头原样保留。
- **每次生成的结果留在卡片上**，可以并排对比，随时用回旧版。
- **从连线就能看出这一镜用了什么**，不用翻聊天记录找参数。

---

## 功能

### 画布

| 功能 | 具体能做什么 |
| --- | --- |
| 无限画布 | 一张没有边界的画布，节点随便摆；缩到最小看全片结构，放大抠一镜的细节。 |
| 一张卡 = 一个镜头 | 镜头、参考图、配音各是一张独立卡片，提示词和素材挂在卡上，不用另开面板找。 |
| 连线 = 用了谁 | 从素材卡拉线到镜头卡，表示这一镜用了这张图；连线顺序决定提示词里 `<Picture 1>` 指哪张。 |
| 改一镜重新生成一镜 | 每张卡存自己的版本和结果。第 8 镜不满意就只重新生成第 8 镜，其他镜头不动。 |
| 版本对比 | 同一张卡的多个结果左右滑动对比，随时用回旧版。 |
| 框选与分组 | 框选批量拖动；同类两张自动开对比；组框只做归类，不改节点数据。 |
| 一键排版 | 按镜头顺序重新排列节点；画布连同节点可存成版本、导出导入。 |
| 镜头接续 | 上一段的尾帧喂给下一段，接得上接不上，看连线就知道。 |

### 生成

| 功能 | 具体能做什么 |
| --- | --- |
| 视频模板 ×5 | 无损融合（默认，1.0MP 一次出片带音轨，9 图 / 3 视频 / 3 音频参考，最长 15 秒）、满血 5 图 0.7MP 草稿、口型贴轨、镜头接续、口播接续。 |
| 图片模板 ×6 | Qwen2.1 Turbo 九步：生图 / 多图编辑 / 局部重绘 / 元素移除 / 扩图；另有 MOSS 照片感生图（25 步）。 |
| 一个下拉选全部模型 | 本地模板、云端模型、第三方 API 排在同一条里按用途分组；视频节点只列视频模型，图片节点只列图片模型。 |
| 导入 ComfyUI 工作流 | 自动认出参数和素材落点，装好即用；也能把一条应用打包成 `.libapp` 发出去。 |
| 接云端 API | 设置 → 模型接入，任意 OpenAI 兼容接口都能挂。 |

### 节点工具

右键节点即可调用，**结果一律落在新节点上，原素材不动**。

| 工具 | 具体能做什么 |
| --- | --- |
| 局部重绘 / 元素移除 / 扩图 | 在图上圈一块区域改掉或抹掉；扩图按原图往外补。 |
| 截帧工作室 / 截首尾帧 | 从视频里取任意一帧，或只取头尾两帧。 |
| 音频分段 | 把一段音频按静音或时间切开。 |
| 滑动对比 | 两张图左右滑动看差异。 |
| 放大 | 图片局部超分；视频暂无放大工具，菜单不给假入口。 |

### 素材与 AI

| 功能 | 具体能做什么 |
| --- | --- |
| 资产库 | 手动收录素材、自定义分类、写提示词备注；生成产物不会偷偷入库，要存才存。 |
| 灵感市集 | 12 条精选 + 11 个提示词库（4800 余条），按类目风格筛；看中哪条，把"提示词 + 参考图"两个节点一键送进画布。 |
| MCP 服务 | 34 个工具：13 个改磁盘上的画布文件，21 个推到你看的那一屏；开实况桥后 AI 每步当场可见。 |
| 本地优先 | 数据在 `SIMPLE_HOME` 下的 `data/` `assets/` `logs/`，就是 JSON 文件；没有账号、没有云同步、没有后台轮询；删除只软删。 |

---

## 界面

**分镜台**：一个节点一个镜头，连线就是参考关系。版本对比、分组、导入导出都在画布上完成，不用换页。

![分镜台：大闹天宫项目的角色素材节点与连线](docs/images/canvas.webp)

**AI 应用库**：本地模板与云端模型排在一起，先按用途分组，组内再按来源。导入 ComfyUI 工作流后会自动读出参数与素材落点。

![AI 应用库：本地模板与云端模型](docs/images/apps.webp)

**灵感市集**：提示词按类目与风格筛选，看中哪一条直接送节点进画布。

![灵感市集：提示词库与一键送进画布](docs/images/market.webp)

---

## 跑起来

> 只是想先看看长什么样？开 **[demo.oneops.top](https://demo.oneops.top/)** 就够了，不用装东西。下面是装到自己机器上的方式。

```bat
:: Windows
run.bat
```

```bash
./run.sh                      # Linux / macOS
python run.py                 # 任何平台
python run.py --check         # 启动前自检：依赖 / 数据根 / 端口 / ComfyUI / 缺哪些节点
```

需要 **Python 3.10+**，六个运行依赖：

```bash
pip install -r requirements.txt
```

`fastapi` `uvicorn` `python-multipart` `pillow` `httpx` `mcp` —— 不需要 torch、numpy，也没有要编译的东西。生成任务交给 ComfyUI 或云端 API，**本项目不含模型权重，也不在本机跑推理**。前端是原生 ES 模块，没有 npm / vite / CDN，断网照常开机。

| 入口 | 地址 |
| --- | --- |
| 首页 / 画布管理 | <http://127.0.0.1:3200/> |
| 分镜台 | `http://127.0.0.1:3200/h3/<canvasId>` |
| AI 应用库 | <http://127.0.0.1:3200/apps> |
| 资产管理 | <http://127.0.0.1:3200/asset-manager.html> |
| AI 助手 | <http://127.0.0.1:3200/pipelines> |
| 模型接入 | <http://127.0.0.1:3200/model-providers> |
| 接口文档 | <http://127.0.0.1:3200/docs> |

数据默认落在仓库内 `data/` `assets/` `logs/`（已 gitignore）。长期使用建议搬到仓库外：

```bat
setx SIMPLE_HOME "%LOCALAPPDATA%\yunhai-canvas"
```

**第一次打开模板在、但生成不出图？** 这不是坏了：模板写的是占位符文件名，权重要自己下载并放到对应目录，再用 `.env` 的 `SIMPLE_MODEL_MAP` 映射。详见 [DEPENDENCIES.md](docs/DEPENDENCIES.md)。只想当画布和资产库用就设 `SIMPLE_GENERATION_ENABLED=0`。

---

## 模板

源码仓库与安装包一致，开箱可用（**模型权重需自备**）：

| 类型 | 模板 | 参考槽 |
| --- | --- | --- |
| 视频 | 无损融合 · 单采满血（1.0MP，默认） | 9 图 / 3 视频 / 3 音频，最长 15 秒 |
| 视频 | 满血 5 图 · 单采 0.7MP（草稿） | 5 图 |
| 视频 | 口型贴轨（唱段 / 对白） | 音频 + 1–3 图 |
| 视频 | 段间锚点接续（多分镜无缝） | 上一段尾帧 |
| 视频 | 口播锚点接续（口型贴轨 + 段间锚点） | 音频 + 尾帧 + 参考图 |
| 图片 | Qwen2.1 Turbo 九步 · 生图 | 0–3 图 |
| 图片 | MOSS 照片感生图 · 25 步 | 0–1 图 |
| 图片 | Qwen2.1 Turbo 九步 · 多图编辑 | 1–3 图（`<image1>` `<image2>` 指定） |
| 图片 | Qwen2.1 Turbo 九步 · 局部重绘 | 原图 + 蒙版 |
| 图片 | Qwen2.1 Turbo 九步 · 元素移除 | 原图 + 蒙版 |
| 图片 | Qwen2.1 Turbo 九步 · 扩图 | 原图 |
| 工具 | 本地超分 · ESRGAN 4x | 图片 |
| 工具 | VOSR2 + SeedVR2 · 极速高清修复 | 图片 |

每套模板要放几张参考图、参数落在哪个节点，见 [default-templates.md](docs/default-templates.md)。视频插帧、截帧、滑动对比不是「另一个模型」，是节点工具，不会出现在选模型的下拉里。

---

## 三种跑法，一套后端

| 跑法 | 启动 | 界面 | 适合 |
| --- | --- | --- | --- |
| 终端 / 浏览器 | `python run.py` | 系统浏览器 | 开发、局域网、服务器 |
| 桌面壳 | [YunHaiCanvas 安装包](https://pan.quark.cn/s/14fcc3710ebd)（夸克网盘，提取码 `9wnH`） | 独立窗口 | 交付给不碰命令行的用户 |
| Agent / MCP | 设置里打开 MCP 服务 | 无界面 | Claude Desktop、Cursor、WorkBuddy |

三种方式跑的是**同一套后端，只换外壳**：桌面版启动前先探测端口，已有实例在跑就直接复用；关窗口时只回收它自己拉起的进程。桌面版端口固定 `3200`（被占用时在 3200–3209 内顺延），配在 MCP 客户端里的地址不会因为重启或升级失效。安装与升级见 [DESKTOP.md](docs/DESKTOP.md)。

---

## 文档

不知道怎么找？[docs/README.md](docs/README.md) 按「你是谁、想干什么」导航。让 AI 读就给它 [llms.txt](llms.txt)。

| 想干什么 | 看哪篇 |
| --- | --- |
| 15 分钟装好、配好、出第一张图 | [QUICKSTART.md](docs/QUICKSTART.md) |
| 报错原文 → 真因 → 处理 | [FAQ.md](docs/FAQ.md) |
| 建节点、连线、提示词语法、分组、快捷键、版本、导入导出 | [CANVAS.md](docs/CANVAS.md) |
| 选模型、参数与分辨率、排队、任务中心、应用库 | [GENERATION.md](docs/GENERATION.md) |
| 裁剪、放大、重绘、移除、扩图、插帧、截帧、音频分段、滑动对比 | [MEDIA-TOOLS.md](docs/MEDIA-TOOLS.md) |
| 资产库、灵感市集、提示词模板 | [ASSETS.md](docs/ASSETS.md) |
| 13 套模板的素材与参数落点 | [default-templates.md](docs/default-templates.md) |
| Windows 桌面版：安装、升级、数据位置 | [DESKTOP.md](docs/DESKTOP.md) |
| 模型权重、占位符映射、节点包、依赖检查 | [DEPENDENCIES.md](docs/DEPENDENCIES.md) |
| 导入 ComfyUI 工作流、接外部 API、渠道与注册表 | [MODELS.md](docs/MODELS.md) |
| 渠道、插件、执行端与任务记录 | [CHANNELS.md](docs/CHANNELS.md) |
| AI 应用库：外部 API、`.libapp` 应用包、设为默认 | [APPS.md](docs/APPS.md) |
| 环境变量清单与数据根 | [CONFIG.md](docs/CONFIG.md) |
| MCP / CLI / 实况桥：把画布交给本地 Agent | [MCP.md](docs/MCP.md) |
| 34 个 MCP 工具的字典、场景配方与错误语义 | [MCP-TOOLS.md](docs/MCP-TOOLS.md) |
| HTTP 接口一览 | [API.md](docs/API.md) |
| 目录结构、节点标准、资源模型 | [INTERNALS.md](docs/INTERNALS.md) |
| 跑测试与验证 | [DEVELOPMENT.md](docs/DEVELOPMENT.md) |
| 打安装包、发布门禁 | [RELEASE.md](docs/RELEASE.md) |
| 改代码前必读：契约、红线、开源发布规范 | [AGENTS.md](AGENTS.md) |

---

## 边界：明确不做的

- **不带模型权重**，不内置推理引擎；生成能力取决于你接的 ComfyUI 或云端账号。
- **没有账号体系、云同步、多人协作**；数据全在本机。
- **资产库只手动收录**：没有目录扫描、自动同步、后台轮询；生成产物也不会自动入库。
- **不加前端构建链**（无 npm / vite / CDN），不引入需要编译的依赖。
- 提示词库、星图工作台、3D 导演台、画布 V2：不做，相关入口会明确说明。

---

## 贡献

- 改代码前先读 [AGENTS.md](AGENTS.md) —— 里面写着不能碰的红线（共用的画布基线、URL 契约、依赖白名单、用户数据只增不毁等）与开源发布规范。
- 跑一遍门禁再提 PR：`python -m unittest tests.test_core`、`python tests/test_e2e.py`、`python scripts/open_source_check.py`。
- 报 Bug 请带上 `python run.py --check` 的输出；报生成失败请附任务 ID 与 `logs/` 里对应片段。

---

## 许可

核心 Apache License 2.0（含专利授权与报复条款），`examples/` 下的示例与插件作者材料 **MIT**（分层授权）。
可以商用、可以闭源分发、可以收费部署；条件是保留 `LICENSE` / `NOTICE` / 版权声明。

版权所有 © 2026 沈听音（抖音同名）· 在线体验：[demo.oneops.top](https://demo.oneops.top/)

分层授权与商标规则见 [LICENSING.md](LICENSING.md)，数据与隐私见 [PRIVACY.md](PRIVACY.md)，第三方依赖与声明见 [NOTICE](NOTICE)。

仓库不包含任何模型权重；工作流里写的是占位符文件名，真实文件名由你在 `.env` 里指定。
