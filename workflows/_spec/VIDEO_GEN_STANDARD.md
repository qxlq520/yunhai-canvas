# 云海 · 标准生视频参数模式（`video-gen-standard/v1`）

> 机器可读版本见同目录 `video_gen_standard.json`。
> 本文既是给人看的规范，也给 AI 助手当改造指令：按「给 AI 的改造指令」执行即可把任意生视频工作流接入本标准。

## 1. 面向用户的参数

本地引擎画质固定**标准档**，不出现在界面。参数面板对视频任务只显示：

| 组 | 用户看到的标签 | 档位 | 数据层来源 |
| --- | --- | --- | --- |
| 比例 | 比例 | 16:9 / 9:16 / 1:1 / 4:3 / 3:4 / 21:9（按模型能力裁剪） | `param_standard.json.ratio_options` |
| 分辨率 | 分辨率 | 480p / 720p / 1080p（短边口径） | `param_standard.json.tiers.video.options` |
| 时长 | 视频时长 | 5s / 10s | `video_gen_standard.json.duration_options` |
| 数量 | 生成数量 | 1 / 2 / 4 条；模板不支持批处理时不显示 | `video_gen_standard.json.count_options` |

控件形态：**胶囊按钮**（点选高亮），底部汇总：`16:9 · 720p · 5s`，有数量时追加 `· 2条`。

## 2. H3 适配：标准档是口径，MP 才是落点

H3 的 `ResolutionSelector` 只认 `aspect_ratio` 枚举全文 + `megapixels` 浮点，且按 32 像素网格取整。
因此「720p」这类标准档是**用户口径**，不是 H3 真输出的短边像素。本标准的映射写死在数据层：

| 标准档 | H3 MP | 面板标注 | 说明 |
| --- | --- | --- | --- |
| 480p | 0.4 | `480p · 0.4MP` | 低清省钱档 |
| 720p | 0.7 | `720p · 0.7MP` | H3 默认档，16:9 实际约 1152×640 |
| 720p+ | 1.0 | `720p+ · 1.0MP` | H3 常用高清档，16:9 实际 1376×768 |
| 1080p | 1.5 | `1080p · 1.5MP` | 最高档，16:9 实际 1664×928，不到真 1080p |

**不要**把 1.5MP 直接叫 1080p 而不标 MP；面板和汇总必须同时给出可核对的落地值。
时长同理：用户选 5s，H3 按 `frames = 17 * round((seconds * 24 - 5) / 17) + 5` 对齐，
面板附「H3 实际 N 帧 · X.XXs」，避免用户以为时长被偷偷改了。

## 3. 提交契约（不变）

胶囊选择在提交前合成标准字段写进 `params`，走 `POST /api/gen/tasks`：

- `resolution`：`WIDTHxHEIGHT`，由比例 + 档位查标准面得到（如 `16:9 + 720p → 1280x720`）。
  后端 `expand()` 再按模型的 `resolution.targets` 展开；H3 落 `aspect_ratio` + `megapixels`。
- `duration_seconds`：用户选的秒数（标准档 5 / 10 / 15，可自定义 1–30）。按帧表达的工作流由后端换算 `total_frames` / `fps`。
  H3 官方单段边界是 4–15s：超过 15s 只在外部模型上才有意义，面板会就地提示。
- `batch_size` / `n`：模板声明了批处理才提交，1~4 条。

**禁止**把 `quality` 写进 payload：本地引擎画质固定，旧字段会被无契约模板当成节点补丁名，导致运行 400。

## 4. 多视频结果展示

数量为 2 / 4 条时，结果区按网格铺开（最少两列），每条带序号角标、独立播放器与下载入口；
单条保持原样。序号只在多条时出现，避免给单条结果无意义地编号。

## 5. 给 AI 的改造指令（自动改造流程）

1. **识别产物类型**：确认输出是视频。图片走 `image-gen-standard/v1`，音频不走本标准。
2. **声明尺寸入口**：优先加 `resolution`（WxH）虚拟参数；或保留 `width`/`height` + `aspect_ratio`/`megapixels` 并在标准面登记换算。
3. **对齐分辨率档**：标准 480p/720p/1080p 取子集；H3 模板保留 32 网格与 MP 档，按 `h3_adapter.mp_labels` 标注，不伪造像素。
4. **固定画质**：采样链写死模板基线，不生成 `quality` 控件。
5. **时长走秒**：`duration_seconds` 作为标准字段；按帧表达的工作流登记 `total_frames`/`fps` 换算。
6. **数量按能力**：声明了 `batch_size`/`n` 才摆数量胶囊，选项 1/2/4；H3 一次一条，不摆。
7. **收口面板**：`.config.json` 的 `panel.hidden` 隐藏派生尺寸字段（width/height/aspect_ratio/megapixels/total_frames/fps），只留标准入口与业务自定义参数。
8. **核对验收**：逐条跑 `video_gen_standard.json.workflow_adaptation.acceptance`。

**自动改造工具**：

```bash
python scripts/video_gen_standardize.py <工作流.config.json>              # 只检查
python scripts/video_gen_standardize.py <工作流.config.json> --out new.json # 写出改造结果
python scripts/video_gen_standardize.py new.json                          # 复验
```

工具不写死模型名 / 节点号，不改动输入文件；只锁画质采样、收口派生尺寸、把时长档位固定到 5/10/15（1–30 自定义放滑块与数字框）、
把批处理释放到标准面并打上 `video_standard` 标记。

## 6. Demo 样例

- `examples/video-gen-standard-demo.json` —— 最小契约：只声明 `prompt` / `resolution` / `duration_seconds` / `batch_size`。
- `examples/video-gen-standard-adapted.json` —— 由自动改造工具处理真实 H3 工作流得到的 config 样例。

导入后应用页渲染成三组（或四组）胶囊 + 汇总行；画布节点与 H3 深链复用同一套档位。
