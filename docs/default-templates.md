# 默认模板：装完就能跑的那 13 个

安装包带 **13 个**内置模板：8 个图片（Qwen-Image 2.1 五件套 + MOSS 文生图 + 两套本地超分）+ 5 个视频（MiniMax H3）。  
图片共用一套权重走完「生成 → 编辑 → 重绘 → 扩图 → 消除」，超分两档：ESRGAN 只要一个权重，
VOSR2 + SeedVR2 要整合包里那套高清修复权重；  
视频共用 H3 底模走完「参考生视频 → 满血单采 → 对口型 → 段间接续」。
这些条目的依赖都在 ComfyUI 整合包里带齐；自己配 ComfyUI 的按第三节装插件、第四节对权重。

**其中 5 条是「节点工具」不是「生成模型」**：局部重绘、元素移除、扩图、ESRGAN 超分、VOSR2 超分。
它们作用在已经有的那张图上，所以只在图片节点的右键「AI 图像工具」里出现，
不进选模型下拉 —— 下拉是「换一个模型重新生成」，它们是「对这一张图做一道处理」。
目录里用 `tool: "image"` 标记，前端据此过滤（`canvas-model-menu.js`）。

源码仓库与安装包一致，`workflows/canvas/` 里**只有这 13 套**。
作者的实验模板（MV、语音克隆、H3 二采升格、私有分镜工程等）已挪到
`workflows/_local/`——下划线目录不参与工作流列表、也不进版本库，需要时再手动挪回。
原因见最后一节。

> **VOSR2 + SeedVR2 这条比别的重**：要 `ComfyUI-VOSR2`（含 7GB 权重）、孤海工具节点
> （`图像缩放V2_孤海` / `数学运算_孤海` / `GoohaiUniversalSlider`）与 SeedVR2 7B int8
> 权重，整合包里都装好了；自己配 ComfyUI 时缺哪样会在提交前明确报出来。
> 图片节点右键「图片基础操作 → 放大图片…」里可选 `×4 快速放大`（ESRGAN）、`2048 · 2K`、
> `4096 · 4K`、`6144 · 6K` 四档；后三档走这一套，按目标长边现算放大倍数。
> 目录 id 是 `builtin/upscale-vosr2-seedvr2`，走 `/api/gen/tasks` 与
> `/api/canvas/resources/compose` 两条通道都能提交（它不进选模型下拉，因为是「对这张图做处理」）。

---

## 一、图片八件套（Qwen-Image 2.1 五件 + MOSS 文生图 + 两套超分）

| 模板                         | 玩法             | 需要额外插件                                 | 需要权重              |
| -------------------------- | -------------- | -------------------------------------- | ----------------- |
| `IMG-Qwen21Turbo-t2i`      | 文生图            | `rgthree-comfy`、`comfyui-easy-use`     | 基础 3 件            |
| `IMG-Qwen21Turbo-edit`     | 多图编辑（最多 3 张参考） | `rgthree-comfy`、`comfyui-easy-use`     | 基础 3 件            |
| `IMG-Qwen21Turbo-inpaint`  | 局部重绘（涂抹区域）     | 上面两个 + `Goohaitools-comfyui`           | 基础 3 件 + 一致性 LoRA |
| `IMG-Qwen21Turbo-outpaint` | 扩图（改画布比例）      | 上面三个 + `ComfyUI_Comfyroll_CustomNodes` | 基础 3 件 + 扩图 LoRA  |
| `IMG-Qwen21Turbo-remove`   | 消除（去物体/去人）     | 上面三个 + `ComfyUI_LayerStyle`            | 基础 3 件 + 消除 LoRA  |
| `IMG-Moss-t2i`             | MOSS 文生图（照片感）  | 无（全原生节点）                              | MOSS 底模 + 文本编码器 + FLUX2 VAE + 观澜 LoRA |
| `IMG-Upscale-ESRGAN`       | 超分放大 4x（工具）    | 无（原生 `UpscaleModelLoader`）             | 一个 ESRGAN 权重      |
| `IMG-Upscale-VOSR2-SeedVR2` | 高清修复到目标长边（工具） | `comfyui-easy-use`、`Goohaitools-comfyui`、`ComfyUI_LayerStyle`、`ComfyUI-VOSR2`（SeedVR2 节点是 ComfyUI 原生） | VOSR2 套件 + SeedVR2 7B int8 底模与 VAE |

「基础 3 件」= 扩散模型 + 文本编码器 + VAE，见第四节。

> `t2i` 与 `edit` 只依赖两个最流行的公共包，是最小可跑集。
>
> 超分不需要 Qwen 那套权重，只要 `models/upscale_models` 里有一个 ESRGAN 类模型。
> 默认映射到 `4x-UltraSharpV2.safetensors`，换模型改 `.env` 的 `SIMPLE_MODEL_MAP`：
> `{"model-upscale-1.safetensors": "你的文件名.safetensors"}`。
> 它是**纯放大**，不重新生成画面，所以提示词和种子都不需要。

---

## 二、视频五件套（MiniMax H3）

H3 的参考生视频是这套产品的视频主链路：一个底模 + 一个加速 LoRA，靠「参考槽」决定  
人物、场景、镜头，靠「时长」按 17k+5 的帧网格换算。

| 模板                                            | 玩法                               | 参考槽                           | 需要额外插件                                                   |
| --------------------------------------------- | -------------------------------- | ----------------------------- | -------------------------------------------------------- |
| `WF-13-h3-lossless-canvas`（无损融合 · 单采满血 1.0MP） | **画布默认视频模板**。一次成片，带音轨            | 图 9 / 视频 3 / 音频 3             | `comfyui-videohelpersuite`                               |
| `H3-02_通用模板_单采`（满血 5 图 · 单采 0.7MP）            | 对齐官方满血 API 的采样链，短耗时、批量草稿         | 图 5                           | 无（原生 `CreateVideo` + `SaveVideo`）                        |
| `WF-14-h3-lipsync-canvas`（口型贴轨）               | 一条音频驱动口型，音频原样保留（`lock_source`）   | 图 3 + 驱动音频 1                  | `comfyui-minimax-h3-audio-T8`、`comfyui-videohelpersuite` |
| `WF-15-h3-anchor-continuation`（段间锚点接续）        | 取上一段尾部帧钉进 latent，解码后裁掉前缀，接缝免二次裁切 | 图 9 / 视频 3 / 音频 3 + **接续源视频** | `ComfyUI-MiniMaxH3-Myang`、`comfyui-videohelpersuite`     |
| `WF-16-h3-lipsync-anchor`（口播锚点接续）             | 边接上一段边对口型：两条链路同时生效               | 图 3 + 驱动音频 + **接续源视频**        | 上面两个都要                                                   |

三条使用约定，都是踩过坑写进去的：

1. **「单采」= 一次采样直接出片**，不做二采拼分辨率。要更高分辨率走仓库里未分发的  
   `H3-03`（二采升格），代价是两倍耗时与额外 upscaler 权重。
   **「满血」= 采样参数对齐官方 API**；两条满血路线的区别只在分辨率档：
   无损融合 1.0MP（出正片）、满血 5 图 0.7MP（出草稿、批量快）。
2. **口型模板必须挂驱动音频**，不挂会在提交前直接报「缺少必填素材：口型驱动音频」，  
   不会跑到 ComfyUI 才给一句含糊的节点错误。
3. **接续模板必须挂接续源视频**，同理报「缺少必填素材：接续源视频」。接续源与  
   「参考视频」是两件事：前者决定接缝，后者是 `<Video N>` 参考内容。

---

## 三、插件（ComfyUI Manager 里搜包名安装）

| 包名                              | 用途                                             | 谁要        |
| ------------------------------- | ---------------------------------------------- | --------- |
| `rgthree-comfy`                 | `Seed (rgthree)`、`Power Lora Loader (rgthree)` | 图片        |
| `comfyui-easy-use`              | `easy showAnything`                            | 图片        |
| `Goohaitools-comfyui`           | 孤海工具集：遮罩裁剪/还原、画板、缩放                            | 图片（重绘起）   |
| `ComfyUI_Comfyroll_CustomNodes` | `CR Text Concatenate`                          | 图片（扩图）    |
| `ComfyUI_LayerStyle`            | `LayerUtility: ColorImage`、`LayerFilter: GaussianBlur` | 图片（消除 / 高清修复） |
| `ComfyUI-VOSR2`                 | `VOSR2ModelLoader`、`VOSR2Upscale`                 | 图片（VOSR2 高清修复） |
| `comfyui-videohelpersuite`      | `VHS_VideoCombine`（带音轨输出）                      | 视频（除满血单采） |
| `comfyui-minimax-h3-audio-T8`   | `MiniMaxH3AudioConditioningT8`（音频条件）           | 视频（口型）    |
| `ComfyUI-MiniMaxH3-Myang`       | `H3AnchorContext` / `H3AnchorTrim`（段间锚点）       | 视频（接续）    |

H3 的采样主体（`MiniMaxH3ReferenceToVideo`、`ManualSigmas`、`ResolutionSelector`、  
`BlockSparseAttention`）都在 ComfyUI **原生节点**里，不需要第三方包。
`SeedVR2*`（高清修复的第二段）同样是原生节点（`comfy_extras/nodes_seedvr.py`），  
MOSS 文生图也全用原生节点，两者都只差权重。

装完确认节点表认到：

```bash
python run.py --check
```

它会比对模板里出现的 `class_type` 与本机 ComfyUI 的节点表，缺哪个直接点名。

---

## 四、权重与占位符

模板里写的是占位符，不是真实文件名。解析顺序（后者覆盖前者）：

| 顺序 | 来源                                        | 说明                                 |
| -- | ----------------------------------------- | ---------------------------------- |
| 1  | `workflows/_spec/model_map.default.json`  | **随包默认表**，20 个占位符，值全是公开权重文件名；装完即可跑 |
| 2  | `<SIMPLE_HOME>/.env` 的 `SIMPLE_MODEL_MAP` | 本机命名不同时改这里；升级不覆盖                   |
| 3  | 系统环境变量 / 仓库根 `.env`                       | 开发用法                               |

`SIMPLE_HOME` 在哪：桌面版是 `%LOCALAPPDATA%\com.yunhai.canvas`；`python run.py` 是仓库根。

### 4.1 图片（Qwen-Image 2.1）

| 占位符                                           | 默认指向                                            | 放哪                         |
| --------------------------------------------- | ----------------------------------------------- | -------------------------- |
| `model-qwen21-unet-1.safetensors`             | `qwen_image_2.1_turbo_int8_convrot.safetensors` | `models/diffusion_models/` |
| `model-qwen21-clip-1.safetensors`             | `Qwen\qwen3vl_8b_int8_convrot.safetensors`      | `models/text_encoders/`    |
| `model-qwen21-vae-1.safetensors`              | `qwen_image_2.1_vae_bf16.safetensors`           | `models/vae/`              |
| `model-qwen21-lora-consistency-1.safetensors` | `Qwen2.1 一致性无偏移_GH_V1.0.safetensors`            | `models/loras/`            |
| `model-qwen21-lora-outpaint-1.safetensors`    | `Qwen2.1_扩图_GH_3750.safetensors`                | `models/loras/`            |
| `model-qwen21-lora-remove-1.safetensors`      | `Qwen2.1_万物移除Remove_GH.safetensors`             | `models/loras/`            |

**上游来源**：前三个是阿里 Qwen 团队的公开模型（Qwen-Image 2.1 / Qwen3-VL 8B），  
ModelScope 与 HuggingFace 都能找到官方发布。三个 LoRA 是国内作者「孤海（GH）」发布的  
垂直能力微调，需要向作者获取。

### 4.2 视频（MiniMax H3）

| 占位符                            | 默认指向                                                              | 放哪                      |
| ------------------------------ | ----------------------------------------------------------------- | ----------------------- |
| `h3-base-model.safetensors`    | `minimax_h3_ref2va_pruned_int8_convrot.safetensors`               | `models/unet/`          |
| `h3-text-encoder.safetensors`  | `qwen3vl_32b_minimax_h3_int8_convrot.safetensors`                 | `models/text_encoders/` |
| `model-vae-2.safetensors`      | `minimax_h3_video_vae_fp16.safetensors`                           | `models/vae/`           |
| `model-vae-1.safetensors`      | `minimax_h3_audio_vae_fp32.safetensors`                           | `models/vae/`           |
| `model-weights-9.safetensors`  | `minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors` | `models/loras/`         |
| `model-weights-10.safetensors` | `qwen3vl_32b_minimax_h3_int8_convrot.safetensors`                 | `models/text_encoders/` |

底模必须是 **ref2va**（参考生视频）那一支；`fl2va`（首尾帧）跑不了参考槽，  
`hybrid` 也能用但要在 `.env` 里改名。VAE 是两个：视频一个、音频一个，缺音频 VAE  
会得到「有画面没声音」——H3 是原生带音轨的模型，这不是后处理能补的。

### 4.3 超分（ESRGAN / VOSR2 + SeedVR2）

| 占位符                      | 默认指向                                    | 放哪                       |
| ------------------------ | --------------------------------------- | ------------------------ |
| `model-upscale-1.safetensors` | `4x-UltraSharpV2.safetensors`       | `models/upscale_models/` |
| `model-unet-8.safetensors`    | `seedvr2\seedvr2_7b_int8_convrot.safetensors` | `models/unet/`    |
| `model-vae-6.safetensors`     | `seedvr2_ema_vae_fp16.safetensors`    | `models/vae/`            |

ESRGAN 那档是纯放大，一条权重就够。VOSR2 + SeedVR2 分两段：VOSR2 先把长边顶到目标值，
SeedVR2 再一步修细节 —— VOSR2 的 DiT / Qwen 2D VAE / DINOv2 三件套由 `ComfyUI-VOSR2`
自己的 `models/` 管，模板里 `VOSR2ModelLoader` 的 bundle 固定为 `VOSR2`，不走上面的映射表。
MOSS 的四条（底模 / 文本编码器 / FLUX2 VAE / 观澜 LoRA）见 `docs/DEPENDENCIES.md` 全表。

### 4.4 改本机命名

```dotenv
SIMPLE_MODEL_MAP={"model-qwen21-unet-1.safetensors":"qwen_image_2.1_turbo_bf16.safetensors","h3-base-model.safetensors":"minimax_h3_ref2va_bf16.safetensors"}
```

验证映射（提交前守护开着时，映射名写错会被拦下，不用等出图失败）：

```bash
python scripts/check_model_map.py
```

完整清单与报错对照表见 [`docs/DEPENDENCIES.md`](DEPENDENCIES.md)。

---

## 五、为什么不发 `_local/` 里那 9 个

按依赖分三类，全都不适合「装完就能跑」：

| 类      | 模板                                                          | 卡在哪                                                                                            |
| ------ | ----------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| 私有工程   | `WF-08-fl2v`、`H3-01_大闹天宫_赤龙5`、`FXN-TPL-7slot`、`FXN-V73-TPL` | 分镜与参考图是具体项目资产，模板本身就是那部片子的工程                                                                    |
| 重后处理   | `H3-03_通用模板_二采升格`、`VREV-9x16-768`、`GG-MV-30S-768`           | 额外依赖 `Comfyui_Minimax_h3_latent_Upscaler`、`selflift-Avatar`、`ComfyUI-YCNodes-MiniMax-H3` 与对应权重 |
| 单点玩法   | `AUDIO-VoiceClone-LongCat`                                  | 依赖 `ComfyUI-LongCat-AudioDIT-TTS` / `comfyui-qwen-asr` 与 TTS 权重                                |
| 公开权重备选 | `VID-Wan22-i2v`                                             | 只用 ComfyUI 原生 Wan2.2 节点、权重全部公开，作为 H3 之外的兜底留存；默认视频路线走 H3，所以不随包                                  |

它们已经挪出 `workflows/canvas/`，放在 `workflows/_local/canvas/`，元数据在
`workflows/_local/apps.local.json`；要恢复某一条，按第六节的办法把文件和条目录回原处即可。

---

## 六、怎么改这个集合

**唯一真源**：`workflows/_spec/builtin_apps.json` 里每条模板的 `ship` 字段。

```json
{ "id": "builtin/h3-lossless", "workflow": "canvas/WF-13-h3-lossless-canvas.json", "ship": true }
```

改完之后有**两层**生效，两边都读这一个字段：

| 层  | 在哪                                                      | 作用                                      |
| -- | ------------------------------------------------------- | --------------------------------------- |
| 打包 | `desktop/scripts/build_backend.py` 的 `shipped_canvas()` | 逐文件 `--add-data`，`_internal/` 里不含未标记的模板 |
| 落盘 | `app/workflow_seed.py` 的 `shipped()`                    | 冻结版首次启动只把标记过的模板铺到数据根                    |

为什么两层都要：只改打包，老用户数据根里已有的实验模板还在（**这是有意的**，用户可能  
已经在用）；只改落盘，`_internal/` 里仍然物理存在那些文件，用户翻目录就能看到。

**兜底**：清单读不出来、或整份没有 `ship` 字段时，两层都退回「整目录带」。  
宁可多发，也不能因为一次读文件失败让应用库变成空的。

改完跑门禁：

```bash
python desktop/scripts/build_backend.py       # 改了 ship 必须重建冻结包，否则门禁报旧产物
python scripts/release_check.py --full        # 「内置应用」查两个方向 + 冻结后端自检
python -m unittest tests.test_core.DefaultTemplateShipTests
```

`--full` 那一项会把结论写全：

```
冻结后端  yunhai-canvas-backend.exe · 52 MB · 自检通过 · 空数据根铺出 13 个模板
```

「空数据根铺出 N 个」是拿**临时目录**当 `SIMPLE_HOME` 起一次冻结后端、再数  
`workflows/canvas/*.json` 得来的：N 必须等于清单里 `ship: true` 的条数。这一步同时  
证明三层一致 —— `_internal/` 里只有这批、空数据根只铺这批、清单只标这批。

门禁查四件事：默认模板在仓库里、有同名契约、**已经进 git**、打包收的文件正好是这批。  
反向还查一条：没标 `ship` 的模板不能出现在冻结包里。

---

## 七、手工验证

```bash
# 1) 起一个空数据根，看铺了几个模板（应与 ship=true 条数一致）
set SIMPLE_HOME=%TEMP%\fresh-home
desktop\src-tauri\resources\backend\yunhai-canvas-backend.exe --check --quick

# 2) 打开 /apps，内置只应出现 10 条
# 3) 任选一条跑一次：视频优先试「无损融合」（1.0MP，5 秒起步）
#    想快出草稿就换「满血单采」（0.7MP）
```

