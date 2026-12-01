# 开源前的「写死」盘点

用途：开源发布前逐条过一遍。每条写明**在哪、会害到谁、怎么修、怎么验**。
修掉一条就把它挪到「已修」，并尽量在 `scripts/` 里补一条检查 —— 没有检查的修复会回来。

## 0. 先说结论

`scripts/open_source_check.py` 与 `scripts/hardcode_audit.py` 现在都是绿的，但它们只看四类：
模板文件名字面量、节点号落表、模型/工具清单、本机地址。**其它形态的「写死」不在视野里**：

- 节点号写进契约（`.config.json` 的 `"node": "425"`）—— 不是代码里的字面量，审计扫不到
- 模型占位符没有映射建议 —— 是数据文件，审计当数据层跳过
- 第三方节点依赖没清单 —— 只存在于模板 JSON 的 `class_type` 里
- 平台假设（只打 Windows 安装包、`.bat` 启动器）

所以「0 项」不等于「干净」。本文按**开源用户第一次跑起来会撞到什么**重排。

> **2026-11-21 更新**：P0-1（内置模板边界）已定并落地 —— 安装包只带 **10 个**默认模板
> （5 图片 + 5 视频），其余 10 个留在源码仓库但不打包，开关是清单里的 `ship` 字段。
> P0-2（占位符映射）也补上了**随包默认表**，装完不配 `.env` 也能跑。
> 见 §1.1 / §1.2 与 [`default-templates.md`](default-templates.md)、[`DEPENDENCIES.md`](DEPENDENCIES.md)。

---

## 1. P0：不修就跑不起来

### 1.1 内置模板的边界 —— 已定并落地（2026-11-21）

| | |
|---|---|
| 决策 | **安装包与仓库都只有 10 个默认模板**：图片 5 套（Qwen-Image 2.1：生成/编辑/重绘/扩图/消除）+ 视频 5 套（MiniMax H3：参考生视频单采满血、官方满血单采、口型贴轨、段间接续、口播接续）；其余 10 个挪到 `workflows/_local/`，不入库、不进列表 |
| 为什么不全发 | 剩下的依赖作者私有工程资产（分镜、参考图）、私有节点（`selflift-Avatar`、`H3Anchor*` 之外的第三方）与未公开权重，用户装完点开就是「缺模型」 |
| 为什么不直接删 | 二次开发与真机调试还要用；删了就得每次从别处恢复。`_local` 下划线开头，`list_workflows()` 与冻结落盘都不认它，等于「在盘上但不入库」 |
| 唯一真源 | `workflows/_spec/builtin_apps.json` 每条的 `ship` 字段 |
| 两层生效 | 打包 `build_backend.shipped_canvas()` 逐文件 `--add-data`；落盘 `workflow_seed.shipped()` 只铺标记过的。只做一层都漏：前者防 `_internal/` 泄露，后者防老用户数据根被污染 |
| 兜底 | 清单读不出来或无该字段 → 两层都退回整目录（宁可多发，不能让应用库变空） |
| 顺手修的 | 这 10 个默认模板此前**全是 `untracked`**：作者本地跑得好好的，clone 下来仓库里没有它们 |
| 顺手清的 | H3 五套模板里带着作者的私有默认素材（`F1_mad_bride (2).png`、`v73_U004A.wav`、`koubo_v6_psv_ctx_seg1.mp4`）与一整套《大闹天宫》分镜提示词，随包发等于把项目资产和别人的脸一起发出去 —— 已全部换成 `example_*.png/wav/mp4` 中性占位，长提示词清空 |
| 详细清单 | [`docs/default-templates.md`](default-templates.md)：10 个模板的插件/权重、12 个占位符来源、怎么改集合 |
| 验收 | `test_core` 562/562；`wf_matrix_test` 10/10；`release_check` 的「内置应用」同时查「该发的在不在」与「不该发的混没混进包」；冻结包重建后 `--full` 自检通过 |
| 真机验证 | 用空 `SIMPLE_HOME` 起冻结后端：数据根只铺 **20 个文件**（10 模板 + 10 契约），`/api/apps?scope=all` 只回 **10 条**内置应用 |

### 1.2 模型占位符缺映射表 —— 已修

| | |
|---|---|
| 现状 | 仓库内 20 个占位符，**全部**在 `workflows/_spec/model_map.default.json` 里有默认值，且默认值都是公开权重文件名 |
| 为什么这样做 | 安装包不带 `.env`，光写文档等于没配：用户装完点生成只会看到「占位符没有映射到真实文件名」 |
| 覆盖方式 | 三级：默认表 < `<SIMPLE_HOME>/.env` 的 `SIMPLE_MODEL_MAP` < 系统环境变量；用户改名只动数据根那份，升级不覆盖 |
| 体检 | `python run.py --check` 的「模型映射」项：解不掉的占位符会点名，ComfyUI 在线时还核文件认不认 |

### 1.3 第三方节点依赖没有清单 —— 默认模板已覆盖

| | |
|---|---|
| 现状 | 10 套默认模板依赖 8 个节点包。Qwen 侧 5 个：`rgthree-comfy`、`comfyui-easy-use`、`Goohaitools-comfyui`、`ComfyUI_Comfyroll_CustomNodes`、`ComfyUI_LayerStyle`；H3 侧 3 个：VideoHelperSuite（输出视频）、`comfyui-minimax-h3-audio-T8`（口型驱动）、`ComfyUI-MiniMaxH3-Myang`（段间锚点）。清单与装法见 `docs/DEPENDENCIES.md` |
| 最小可跑集 | `qwen21-turbo-t2i` 与 `edit` 只依赖前两个包，是验证环境的最短路径 |
| 剩余 | 无。`workflows/_local/` 里的实验模板不入库，它们引入的第三方命名空间（`selflift-Avatar` 等）不列清单，用户也拿不到模板 |
| 验收 | 干净 ComfyUI 装上述 8 个包 + 12 个权重，`python run.py --check` 对 10 套默认模板全绿 |

---

## 2. P1：能跑，但会静默出错

### 2.1 契约节点号与模板无校验 —— 已修（2026-11-21）

- **原来**：契约写 `"node": "425"`，模板被改名/替换后 `workflows.apply_params` 直接 `continue`，
  组装仍返回 200，素材静默消失。实测：给不存在的节点 999 写参数，`build_workflow` 一声不响。
- **现在**：`workflow_spec.missing_targets()` + `build_workflow` 在摘链**之前**报 400
  「工作流契约与模板不匹配：提示词（prompt → 节点 9999）」。
- **网**：`test_contract_targets_must_exist_in_template`；19 个内置模板 37 个落点全对，零误伤。

### 2.2 连接器端口写死 3200 —— 已修（2026-11-21）

- **原来**：`connectors/workbuddy/mcp.json` 的 `LISTENING_API_URL` 固定 `127.0.0.1:3200`，
  安装脚本「只替换解释器与仓库路径两个占位符」。用户改了 `SIMPLE_PORT` 就连不上，
  界面上只看到「连接失败」，看不出是端口。
- **现在**：模板改 `__PORT__`，`scripts/install_workbuddy_connector.py` 按
  `SIMPLE_PORT` → 仓库 `.env` → 3200 的顺序替换；`scripts/listening_bridge.py`、
  `scripts/live_tools.py` 的兜底同样读 `SIMPLE_PORT`。

### 2.3 控件判断靠类名前缀猜

- **在哪**：`app/resource_spec.py:_is_media_source` —— `class_type.startswith("Load")`
  且字段属于 `image/audio/file/video/mask` 时，「直接写文件名、不建 loader」。
- **风险**：命名不规范的第三方源节点（`ImageLoad`、`easy loadImage`、`VHS_LoadVideo`）
  会被判成「不是源节点」，于是往控件里写 `[节点, 0]` 连线 → ComfyUI 报
  `'NoneType' object has no attribute 'endswith'`，提示只有「没有可交付的文件输出」。
- **修法**：契约的 refs 声明加 `kind: "widget"`，导入时按 `/object_info` 的
  `input.required` 类型（COMBO 文件名 vs 连线）自动判定，别在运行时猜。

### 2.4 autogrow 槽位靠命名约定

- **在哪**：`app/workflow_slots.py:SLOT_ROLES` —— 只认 `ref_image_N` / `ref_video_N` /
  `ref_audio_N` 三种前缀（`app/workflow_spec.py:SLOT_NUMBER_PREFIX` 又各写一份）。
- **风险**：用户从别处导入的工作流若用 `image_1`、`ref_1`、`refs.image.0` 这类键名，
  整组参考槽认不出来 → 素材全丢。内置模板没问题，导入路径会踩。
- **修法**：导入时按「同字段后缀连续 0..n-1」推断（`workflow_import._indexed_slots` 已这么干），
  把推断结果写进契约，运行时只信契约，不再靠前缀认。

### 2.5 snapshots 写死 H3 节点号

- **在哪**：`app/snapshots.py` —— `_h3_node` 兜底 `"136"`（有类名+槽位键两级前置兜底，
  可接受）；`_primary_seed` 优先 `"129"`（有 `next(iter(...))` 兜底，可接受）；
  `_apply_seconds` 只读 `"132"`（**没有类名兜底**，节点号变了就返回 None 再退回 `length`）。
- **修法**：`_apply_seconds` 与 `_primary_seed` 一样，先按「申请秒数」的常量节点类找，
  找不到再退节点号。

---

## 3. P2：卫生与品牌

| 项 | 在哪 | 说明 |
|---|---|---|
| `release_check --full` 污染仓库根 | ~~`release_check.check_backend` 把 `SIMPLE_HOME` 指向仓库根~~ | **已修（2026-11-21）**：冻结后端自检会顺手把内置模板铺到数据根下（设计如此），指到仓库根就在根目录留下 `.workflow-seed.json` 与工作流副本，紧接着 `open_source_check` 判「根目录多了文件」—— 门禁把门禁打红。现在自检走临时数据根，并把「空数据根铺出 5 个模板」写进 `--full` 的输出，等于每次发布顺手验一遍两层过滤 |
| `__pycache__` 残留 | ~~`app/__pycache__`、`tests/__pycache__`~~ | **已修（2026-11-21）**：原来只要有缓存目录就报 P1，跑一次测试就变红，人很快会无视这道门禁。现在按 git 事实判定 —— 被 `.gitignore` 盖住且没进索引 → 放过；真被 `git add -f` 塞进库（`git ls-files` 能查到）→ 升 P0。见 `open_source_check._git_ignored/_git_tracked` 与 `test_cache_warning_tracks_git_reality` |
| 品牌未定 | 「云海」62 处（前端文案 + 后端注释）、`com.yunhai.canvas`、`YunHaiCanvas` | 保留原品牌开源就无需改；要中性化就得同时改 `tauri.conf.json` 的 identifier（fork 会冲突） |
| 桌面板只打 Windows | `desktop/src-tauri/tauri.conf.json` `"targets": ["nsis"]` | Linux/macOS 用户只能跑 `run.sh` + 浏览器；README 要写清 |
| 审计盲区 | `scripts/hardcode_audit.py` 4 条规则 | 「合计 0 处」只代表没有这四类写法；本文第 1、2 节的问题它一条都扫不到 |
| 中文写死 | 全部 UI 文案 | 没有 i18n 层。开源若面向海外，这是独立工程；不面向就写进 README「仅中文」 |

---

## 4. 已确认「不算写死」的地方（别重复怀疑）

这些看起来像硬编码，但机制是对的，**不要改**：

- **端口 / 主机 / ComfyUI 地址**：`app/config.py` 全部 `env("SIMPLE_*", 默认值)`，
  `.env.example` 有说明；`mcp_server.py`、`agent_server_tools.py` 显式注释「不写死 3200」
  并读 `config.PORT`。
- **数据根**：`ROOT = Path(__file__).resolve().parent.parent`；`SIMPLE_HOME` 可把
  `data/assets/logs` 搬到仓库外；冻结版走 `workflow_seed` 落到数据根。
- **ComfyUI 目录探测**：`config.py:240-290` 三平台候选（Windows Desktop 三种布局、
  macOS Application Support、Linux XDG、`/opt`）+ 显式 `COMFY_*_DIR` 覆盖。
- **平台分支**：`app/sysenv.py` 统一 `IS_WINDOWS / IS_MACOS / IS_LINUX`，路径分隔符
  走 `split_paths`，没有 `;` 写死。
- **模型名**：占位符机制本身是对的（`.env` 映射 + `SIMPLE_MODEL_MAP` + 加载时透明替换），
  问题只是**没有给建议值**（1.2），不是机制错。
- **前端清单数组**（尺寸比例、颜色、图标、导航项）：属渲染细节，`hardcode-audit: ui-form`
  标记下已说明。
- **`tests/` 里的端口**（18188 / 28188 / 9999）：全是假端口，不连真实服务。
- **清单条目的 `request` 落点**（`"node": "138"`、`"slot": "900.file"`）：
  看着像私有结构，其实是**节点号**，脱离那份模板就毫无意义；另外
  `workflow_builtin._request_from_contract()` 本来就会按契约重新反推
  `request`，清单里那份只是历史覆盖值。结论：不动 —— 改它要连带改十余处拿
  `builtin/h3-lossless` 当夹具的测试，收益为零。

---

## 5. 发布前验收

```bat
python scripts\open_source_check.py --tier release      :: 必须 0 项 P0 / 0 项 P1
python scripts\hardcode_audit.py --check                :: 不得新增
python scripts\wf_matrix_test.py                        :: 19 模板全过（缺必填报错属预期）
python run.py --check                                   :: 依赖 / 数据根 / 端口 / 节点 / 模型
python desktop\scripts\build_backend.py                 :: 重建冻结包（改了 ship 清单就必须重跑）
python scripts\release_check.py --full                  :: 一条命令收口：内置应用 / 冻结后端自检 / 安装包
```

`release_check` 收尾时允许留两个 warn：更新地址仍是占位符、安装包未签名 ——
这两个在**对外下载**前必须清掉，内部测试包可以先发。

外加两条**手动**（脚本替代不了）：

1. 空 ComfyUI（干净插件目录）+ 空 `SIMPLE_MODEL_MAP` 起服务 → 打开 `/apps`，
   按 1.2 / 1.3 的表逐条配，直到能出第一张图。
2. 改 `SIMPLE_PORT=3300` 重启 → 装连接器 → 桥能连上（验 2.2 的修复在真机上成立）。
