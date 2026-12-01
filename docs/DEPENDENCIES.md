# 依赖与模型配置

这份文档回答一个问题：**装完之后要让「默认模板」真的能出片，还需要准备什么。**

分三层：Python 运行依赖 → ComfyUI 与节点包 → 模型权重与文件名映射。前两层缺了会有明确报错；
第三层最容易踩坑——工作流里写的是**占位符**，不是真实文件名，见第 4 节。

---

## 1. 运行依赖

| 东西 | 版本 / 说明 | 检查 |
|---|---|---|
| Python | 3.10+（开发机 3.12） | `python --version` |
| `requirements.txt` | FastAPI / uvicorn / httpx / pillow / mcp | `pip install -r requirements.txt` |
| ffmpeg | 画布合成、缩略图、口型音频窗；**不在 PATH 里会降级** | `python run.py --check` 的 ffmpeg 项 |

没有显卡也能启动：`SIMPLE_GENERATION_ENABLED=0` 只看看画布，或者在「模型接入」里登记一家云端厂商。

---

## 2. ComfyUI

| 项 | 要求 |
|---|---|
| 地址 | 默认 `http://127.0.0.1:8188`，用 `SIMPLE_COMFY_URL` 改 |
| 版本 | 需要带 MiniMax H3 原生节点（`comfy_extras/nodes_minimax_h3.py`）的近版；`run.py --check` 会逐个核对模板用到的 `class_type` |
| 读盘目录 | 模板要能在 ComfyUI 的 `input/` 里找到素材；离线读盘用 `SIMPLE_COMFY_INPUT_DIR` / `_OUTPUT_DIR` / `SIMPLE_COMFY_ROOT` |

---

## 3. 默认模板要的模型

随包默认模板共 11 套：6 套图片（Qwen-Image 2.1 五件套 + 本地超分）+ 5 套视频（MiniMax H3）。
逐套的素材与参数落点见 [`default-templates.md`](default-templates.md)。
权重只需按**文件名**放对目录，仓库不提供下载；文件名对不上时用第 4 节的映射改名，**不要改工作流**。

### 3.1 Qwen-Image 2.1（图片五件套：文生图 / 编辑 / 局部重绘 / 扩图 / 消除）

| 用途 | 默认文件名 | 放哪 |
|---|---|---|
| 底模（Turbo） | `qwen_image_2.1_turbo_int8_convrot.safetensors` | `models/unet/`（或 `diffusion_models/`） |
| 文本编码器 | `qwen3vl_8b_int8_convrot.safetensors`（子目录 `Qwen\` 也认） | `models/text_encoders/`（或 `clip/`） |
| VAE | `qwen_image_2.1_vae_bf16.safetensors` | `models/vae/` |
| 一致性 LoRA（编辑） | `Qwen2.1 一致性无偏移_GH_V1.0.safetensors` | `models/loras/` |
| 消除 LoRA（remove） | `Qwen2.1_万物移除Remove_GH.safetensors` | `models/loras/` |
| 扩图 LoRA（outpaint） | `Qwen2.1_扩图_GH_3750.safetensors` | `models/loras/` |

### 3.2 MiniMax H3（视频：参考生视频 / 满血单采 / 对口型 / 段间接续）

| 用途 | 默认文件名 | 放哪 |
|---|---|---|
| 底模（参考生视频 ref2va） | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `models/unet/` |
| 文本编码器 | `qwen3vl_32b_minimax_h3_int8_convrot.safetensors` | `models/text_encoders/` |
| 视频 VAE | `minimax_h3_video_vae_fp16.safetensors` | `models/vae/` |
| 音频 VAE | `minimax_h3_audio_vae_fp32.safetensors` | `models/vae/` |
| 加速 LoRA（8 步） | `minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors` | `models/loras/` |

> 16G 显存是 H3 的底线：模型加载就要 14G 左右，所以本地执行端默认一次只放一条进 ComfyUI
> （`SIMPLE_COMFY_CONCURRENCY=1`）。8G 卡只能跑 0.7MP 单采，或把 `megapixels` 降到 0.4。

### 3.3 五套 H3 模板分别要什么

| 模板 | 定位 | 额外节点包 | 额外权重 |
|---|---|---|---|
| 无损融合 · 单采满血 1.0MP（`builtin/h3-lossless`） | 参考生视频主力，9 图 / 3 视频 / 3 音频参考槽 | VideoHelperSuite（输出视频） | 无 |
| 满血 5 图 · 单采 0.7MP（`builtin/h3-full-single`） | 官方满血参数、批量草稿 | 无（原生 `CreateVideo` + `SaveVideo`） | 无 |
| 口型贴轨（`builtin/h3-lipsync`） | 一条音频锁口型，人物参考图 3 张 | `comfyui-minimax-h3-audio-T8`、VideoHelperSuite | 无 |
| 段间锚点接续（`builtin/h3-anchor`） | 接上一段尾帧继续生成，接缝免裁切 | `ComfyUI-MiniMaxH3-Myang`、VideoHelperSuite | 无 |
| 口播锚点接续（`builtin/h3-lipsync-anchor`） | 边接上一段边对口型 | 上面两个都要 | 无 |

节点包怎么装：ComfyUI Manager 里按名字搜；或用 `python run.py --check` 看缺哪个 `class_type`，
再回 Manager 找提供它的包。装完**重启 ComfyUI**，`/object_info` 才会刷新。

---

## 4. 模型名占位符与 `.env`

工作流里不写真实文件名，只写占位符（例如 `model-qwen21-unet-1.safetensors`）。
仓库公开、命名各家不同，占位符让同一份模板在任何机器上都能用；运行时再透明替换。

### 4.1 三层来源，后者覆盖前者

| 顺序 | 来源 | 谁在用 |
|---|---|---|
| 1（最低） | `workflows/_spec/model_map.default.json` | 随包默认表，覆盖 `workflows/canvas` 全部 13 个模板的 20 个占位符，值都是公开权重 |
| 2 | `<SIMPLE_HOME>/.env` 的 `SIMPLE_MODEL_MAP` | **推荐改这份**：升级不覆盖、安装版唯一可写位置 |
| 3 | 系统环境变量 / 仓库根 `.env` | 开发用法；优先级最高 |

`SIMPLE_MODEL_*` 三个单项变量（H3 底模 / 单采底模 / 文本编码器）也在第 2 层生效。

### 4.2 改法

`<SIMPLE_HOME>/.env` 里写一行（等号后直接跟 JSON，一行写完）：

```ini
SIMPLE_MODEL_MAP={"model-qwen21-unet-1.safetensors":"qwen_image_2.1_turbo_fp8.safetensors","h3-base-model.safetensors":"minimax_h3_ref2va_int8_convrot.safetensors"}
```

改完**重启服务**（桌面版退出重开）。`SIMPLE_HOME` 在哪：
- 桌面版：`%LOCALAPPDATA%\com.yunhai.canvas`
- `python run.py`：仓库根（不设 `SIMPLE_HOME` 时）

### 4.3 默认模板用到的全部占位符

| 占位符 | 默认指向 | 角色 |
|---|---|---|
| `h3-base-model.safetensors` | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | H3 底模 |
| `h3-text-encoder.safetensors` | `qwen3vl_32b_minimax_h3_int8_convrot.safetensors` | H3 文本编码器 |
| `model-vae-2.safetensors` | `minimax_h3_video_vae_fp16.safetensors` | H3 视频 VAE |
| `model-vae-1.safetensors` | `minimax_h3_audio_vae_fp32.safetensors` | H3 音频 VAE |
| `model-weights-9.safetensors` | `minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors` | H3 加速 LoRA |
| `model-weights-10.safetensors` | `qwen3vl_32b_minimax_h3_int8_convrot.safetensors` | H3 文本编码器（单采模板） |
| `model-qwen21-unet-1.safetensors` | `qwen_image_2.1_turbo_int8_convrot.safetensors` | 图片底模 |
| `model-qwen21-clip-1.safetensors` | `Qwen\qwen3vl_8b_int8_convrot.safetensors` | 图片文本编码器 |
| `model-qwen21-vae-1.safetensors` | `qwen_image_2.1_vae_bf16.safetensors` | 图片 VAE |
| `model-qwen21-lora-consistency-1.safetensors` | `Qwen2.1 一致性无偏移_GH_V1.0.safetensors` | 一致性 LoRA |
| `model-qwen21-lora-remove-1.safetensors` | `Qwen2.1_万物移除Remove_GH.safetensors` | 消除 LoRA |
| `model-qwen21-lora-outpaint-1.safetensors` | `Qwen2.1_扩图_GH_3750.safetensors` | 扩图 LoRA |
| `model-upscale-1.safetensors` | `4x-UltraSharpV2.safetensors` | 超分权重（`models/upscale_models`） |
| `model-moss-unet-1.safetensors` | `Moss\moss_image_sft_int8_convrot.safetensors` | MOSS 底模 |
| `model-moss-clip-1.safetensors` | `Qwen\qwen3.5_9b_int8_convrot.safetensors` | MOSS 文本编码器 |
| `model-moss-vae-1.safetensors` | `FLUX2-IDEOGRAM4\flux2-vae.safetensors` | FLUX2 VAE（MOSS 解码） |
| `model-moss-lora-guanlan-1.safetensors` | `Moss\KOOK-MOSS-SFT_观澜.safetensors` | 观澜 LoRA |
| `model-weights-3.safetensors` | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | H3 底模（单采 / 续写 / 口型共用，与 `h3-base-model` 同一份文件） |
| `model-unet-8.safetensors` | `seedvr2\seedvr2_7b_int8_convrot.safetensors` | SeedVR2 超分底模 |
| `model-vae-6.safetensors` | `seedvr2_ema_vae_fp16.safetensors` | SeedVR2 超分 VAE |

上表 20 条对应 `workflows/canvas/` 下全部 13 个模板（含 SeedVR2 超分与 MOSS 模板），
所以**装完不配任何 `.env` 也能跑**。只有两种情况要动映射：自己新导入的工作流引入了新占位符，
或本机模型命名与上表不同（换量化版本、放别的子目录）——那就按 4.2 覆盖，缺了会在提交时明确报出缺哪几个。

---

## 5. 依赖检查与一键下载

前四节讲的是「手动核对」。这一节是自动的：**导入应用或工作流时会自动检查缺什么，能下的直接下。**

### 5.1 先配一次模型目录

不配的话，检查器不知道去哪找模型，点下载会报「没找到模型目录」。

```ini
# 扫描 + 落盘的位置；多个用系统路径分隔符（Windows 分号，macOS/Linux 冒号）
SIMPLE_COMFY_MODEL_DIRS=D:\ComfyUI\models

# 可选：国内直连 HuggingFace 拉不动时走镜像（换域名，路径不变）
SIMPLE_COMFY_MODEL_MIRROR=https://hf-mirror.com

# 可选：额外放行的下载域名（内网镜像）
SIMPLE_COMFY_MODEL_HOSTS=mirror.example.com
```

改完重启服务（`python run.py --kill --no-browser`），否则新配置不生效。

### 5.2 三种状态

| 状态 | 判定 | 该做什么 |
| --- | --- | --- |
| **已就绪** | 第一个模型目录的标准子目录里有同名文件 | 什么都不用做 |
| **别处已有** | 其它模型根，或非标准子目录里找到了 | 点「关联」记账；**以后任何应用导入都直接跳过** |
| **缺失** | 所有目录都没有 | 看有没有「下载」按钮，没有就自己拿文件 |

「别处已有」就是**跨目录去重**：模型放在 `E:\models\loras`、ComfyUI 读 `D:\ComfyUI\models`，检查器认得出这是同一份，不会让你下第二遍。

路径规则（`workflows/_spec/dependency_layout.json`，加类型只改数据不改代码）：

- `role_dirs`：每种角色（checkpoint / lora / vae / clip / unet / upscale …）的候选子目录
- `role_by_input`：节点输入名 → 角色
- `node_sources`：`class_type` → 仓库地址（只做指引）
- `skip_nodes`：内置连线/注释节点，不算依赖

### 5.3 清单一览

缺失项会给出可直接照做的信息：

```text
角色      文件名                                  放哪                              大小
lora      detail_tweaker.safetensors               loras/                            186 MB
vae       vae-ft-mse-840000.safetensors            vae/                              335 MB
节点      ComfyUI_IPAdapter_plus                   github.com/cubiq/ComfyUI_IPAdapter_plus
```

清单可以复制成文本发给别人（`GET /api/apps/dependencies/manifest?app_id=…`）。

### 5.4 一键下载

**下载来源从哪来**：读 ComfyUI 官方约定的节点 `properties.models[]`（`name` / `url` / `directory`）。本项目 `workflows/_local/ui/*.json` 本来就带这三个字段，所以从 UI 工作流导入时一定有按钮。

没有按钮的情况：应用包里的 `workflow.json` 是 API 格式，丢了这层元数据。清单照给，只是不能一键下。

**下载规矩**

| 规则 | 说明 |
| --- | --- |
| 域名白名单 | 只认 `huggingface.co` / `hf.co` / `civitai.com` / `hf-mirror.com`，可用 `SIMPLE_COMFY_MODEL_HOSTS` 追加 |
| 扩展名白名单 | 只认模型权重扩展名，`.exe` 之类直接拒 |
| 断点续传 | 先写 `<文件名>.part` + Range 续传，取消/断网后接着下，不从头再来几个 G |
| 原子落盘 | 完成后 `os.replace`，不会留半个文件 |
| 哈希校验 | 清单声明了 `sha256` 就核对；不符删掉 `.part` 并报错 |
| 落盘位置 | 第一个模型根 + 清单里的子目录，做 `relative_to` 越界校验 |

**同名文件怎么处理**（默认安全拒绝）

| 选择 | 做什么 | 什么时候用 |
| --- | --- | --- |
| 覆盖旧文件 | 新文件顶掉旧的 | 确定旧的是错的/过期的 |
| 旧文件改名备份 | 旧文件改成 `xxx (1).safetensors`，**新文件保留原名** | 想留后路，又不想改工作流 |
| 取消 | 不动 | 只是看看清单 |

> 改名改的是**旧文件**。新文件必须保留原名——ComfyUI 是按工作流里写死的文件名找权重的，新文件改名等于下了个用不上的文件。

备份名最多试到 `(99)`，满了会提示先手动清理目录。

### 5.5 两个入口，同一套逻辑

| 场景 | 怎么进 |
| --- | --- |
| 拖一份 UI 工作流 json | 工作流互通 → 极简导入 → 完成即弹面板 |
| 导入 `.libapp` 应用包 | AI 应用 → 导入应用 → 成功即弹面板 |
| 事后补查 | 应用卡片「依赖」按钮 |

**导入不会被依赖缺失拦住**：检测只是附加信息，ComfyUI 没开、目录扫不动都能照常导入，只标「未知」。

### 5.6 依赖账本

`data/dependency-ledger.json` 按「角色 + 文件名」记账。多个应用引用同一份权重只存一条；「关联」过的路径下次任何应用导入都直接命中。

### 5.7 节点为什么只给指引

自定义节点的源码**不打包、不自动安装**：任意第三方代码进包就等于会被执行，有安全与合规风险（项目 R5 依赖白名单、R18 插件沙箱两条红线）。所以节点依赖只给 `class_type` + 仓库地址 + 安装指引，由你自己在 ComfyUI Manager 里装。

### 5.8 接口

| 接口 | 说明 |
| --- | --- |
| `GET /api/apps/{id}/dependencies` | 重查某应用的依赖（三态清单） |
| `POST /api/apps/dependencies/relink` | 关联「别处已有」的权重，写进账本 |
| `GET /api/apps/dependencies/manifest?app_id=` | 导出可复制清单文本 |
| `POST /api/apps/dependencies/download` | 建下载任务（`file/role/url/dir/sha256/on_conflict`），冲突回 409 |
| `GET /api/apps/dependencies/download/{id}` | 查进度 |
| `POST /api/apps/dependencies/download/{id}/cancel` | 取消 |

---

## 6. 排查顺序

```bash
python run.py --check              # 依赖 / 数据根 / 端口 / ComfyUI / 节点 / 模型映射
python scripts/check_model_map.py  # 映射到的文件名 ComfyUI 认不认（带「最接近的是」）
python scripts/wf_matrix_test.py   # 每条模板 × 每种素材组合的组装体检（不需要 GPU）
```

| 报错 | 真因 | 处理 |
|---|---|---|
| `模型占位符没有映射到真实文件名` | 用了 `workflows/_local/` 里不随包的实验模板，或默认表里没有这个占位符 | 按 4.2 补 `SIMPLE_MODEL_MAP` |
| `模型文件名 ComfyUI 不认（… 最接近的是 …）` | 映射写了，但文件名/子目录不对 | 照「最接近的是」改名，或改映射 |
| `工作流用到的节点在本机 ComfyUI 没装` | 节点包缺失 | 按 3.3 装包并重启 ComfyUI |
| `缺少必填素材：接续源视频` | 接续模板没给上一段成片 | 画布节点上挂「接续源」 |
| `缺少必填素材：口型驱动音频` | 口型模板没给音频 | 挂一条 wav/mp3 |
| 出片是模板里的样图内容 | 旧版本残留的样图默认值 | 升级到当前版本，模板样图已清空 |
