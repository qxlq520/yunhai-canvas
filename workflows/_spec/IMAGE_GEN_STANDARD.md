# 云海 · 标准生图参数模式（`image-gen-standard/v1`）

> 机器可读版本见同目录 `image_gen_standard.json`。
> 本文既是给人看的规范，也是给 AI 助手看的改造指令——按「给 AI 的改造指令」一节执行即可把任意生图工作流接入本标准。

## 1. 面向用户只有三组参数

本地引擎画质固定为**标准档**，不出现在界面。参数面板对生图任务只显示：

| 组 | 用户看到的标签 | 档位 | 数据层来源 |
| --- | --- | --- | --- |
| 比例 | 比例 | 1:1 / 4:3 / 3:4 / 16:9 / 9:16 / 3:2 / 2:3 / 21:9（按模型能力裁剪） | `param_standard.json.ratio_options` |
| 分辨率 | 分辨率 | 1K / 2K / 4K（长边 1024 / 2048 / 4096） | `param_standard.json.tiers.image.options` |
| 数量 | 生成数量 | 1 / 2 / 4 张 | `image_gen_standard.json.count_options` |

控件形态：**胶囊按钮**（点选高亮），底部一行汇总：`16:9 · 2K · 1张`。

## 2. 提交契约（不变）

三组选择在提交前合成两个标准字段写进 `params`，走 `POST /api/gen/tasks`：

- `resolution`：由「比例 + 分辨率」查 `param_standard.json.matrix.image[ratio][tier]` 得到 `WIDTHxHEIGHT`，例如 `16:9 + 2K → 2048x1152`。后端 `expand()` 再按 `resolution.targets` 展开成画幅/清晰度/宽/高。**前端不直接摆这些派生字段。**
- `batch_size`：等于「数量」，1~4，受模型能力裁剪。

**禁止**把 `quality` 写进 payload：本地引擎画质固定，旧字段会被无契约模板当成节点补丁名，导致运行 400。

## 3. 多图结果展示

数量为 2 / 4 时，结果区按网格铺开（最少两列）：每张带真实像素角标、序号、独立下载、点击设为效果示例 / 放大。像素角标读图片真实尺寸，不写档位标称值。

## 4. 给 AI 的改造指令（自动改造流程）

把任意 ComfyUI 生图工作流接入本标准时，AI 助手按以下顺序执行，每条都可在仓库内机械核对：

1. **识别产物类型**：确认输出是图片（不是视频/音频）。非图片不走本标准。
2. **声明尺寸入口**：
   - 优先给工作流加一个 `resolution` 虚拟参数（WxH）；
   - 或保留 `width` / `height` + `aspect_ratio` / `megapixels`，并在 `param_standard.json.matrix` 中登记换算。
3. **补齐比例档位**：比例取标准 `ratio_options` 的子集；每一档的 1K/2K/4K 都要有尺寸，缺的按 64 网格补齐（`gen_presets.image_presets()` 已有此能力）。
4. **固定画质**：把 steps / sampler / scheduler 取模板基线写死在节点里，**不要**生成 `quality` 控件或参数声明。
5. **数量走批处理**：用 `batch_size`（或等价批处理节点）实现多图，**不要**用循环外挂。上限取能力裁剪后的最大值。
6. **收口参数面板**：在 `.config.json` 的 `panel.hidden` 里隐藏派生尺寸字段（width/height/aspect_ratio/megapixels/seed 按需），只留 `resolution` 与业务自定义参数。
7. **核对验收**：逐条跑 `image_gen_standard.json.workflow_adaptation.acceptance`：
   - 应用页只显示三组胶囊 + 一行汇总；
   - 切比例不丢分辨率、切分辨率不改比例；
   - 选 2 张返回 2 张、结果区网格带角标；
   - payload 无 `quality`；
   - 画布节点选中同模型自动显示同一套胶囊。

改造完成后，用下方 demo 作为结构参照自检。

**自动改造工具**：`scripts/image_gen_standardize.py` 把上面的规则做成了机械检查 + 改写：

```bash
python scripts/image_gen_standardize.py <工作流.config.json>              # 只检查，打印 6 项结论
python scripts/image_gen_standardize.py <工作流.config.json> --out new.json # 写出改造后的 config
python scripts/image_gen_standardize.py new.json                          # 复验，应全 OK
```

工具不写死模型名 / 节点号（从原 config 反查），不改动输入文件，只把画质采样参数锁进
`locked`、`batch_size` 释放到标准面并固定 1/2/4、移除多余的宽高可编辑框、打上
`image_standard` 标记。AI 助手可以直接跑它来「自动按标准改造」。

## 5. Demo 样例

- `examples/image-gen-standard-demo.json` —— 符合本标准的最小应用契约：只声明
  `prompt` / `resolution` / `batch_size`，`panel.hidden` 收口派生字段，`quality` 不出现。
- `examples/image-gen-standard-adapted.json` —— 由自动改造工具处理真实工作流得到的
  config 样例，可直接对照「改造前 / 改造后」。

导入后应用页即渲染成三组胶囊 + 汇总行，画布节点自动复用同一套。
