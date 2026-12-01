# 云海 · 节点与插件开发手册

> 面向两类读者：**人类开发者**按顺序读本目录；**AI / Agent** 先读 [`AI_CONTRACT.md`](./AI_CONTRACT.md)、再按 [`SOP`](./AI_CONTRACT.md#sop-标准作业流程) 执行。
> 本手册是"怎么从零做一个节点并上架使用"的**唯一主线入口**。字段/错误码的权威在代码与本目录速查表，不再需要翻 500KB 的 `AGENTS.md`。

---

## 5 分钟上手

```bash
# 1) 选一个最接近的模板，复制出来改 id / label / 字段
cp -r examples/node-kit/minimal-display  data/canvas-node-types/my-first-node

# 2) 一键自测（不联网、不改主程序，几分钟内告诉你哪里不合规）
python scripts/node_kit_check.py data/canvas-node-types/my-first-node/manifest.json

# 3) 打开画布 →「添加节点」→ 找到你的节点；或走上传 API：
curl -X POST http://127.0.0.1:3200/api/canvas/node-type-pack/install \
     -H "Content-Type: application/json" --data-binary @data/canvas-node-types/my-first-node/manifest.json
```

看到 `{"ok": true, "installed": 1}` 且画布「添加节点」菜单出现该节点 → 已上架。

---

## 我该做哪一种？（30 秒决策）

| 你想做的事 | 走哪条路 | 模板 |
|---|---|---|
| 在画布上放一段说明/笔记/便签，不生成东西 | **纯展示节点**（无 runtime，`x-render`） | [`node-kit/minimal-display`](../../examples/node-kit/minimal-display/) |
| 连上素材，点一下用 ComfyUI 工作流生成图/视频 | **自定义节点 · comfyui 驱动** | [`NODE_DEV_GUIDE §4.2`](./NODE_DEV_GUIDE.md#42-路径-b自定义生成节点) |
| 连上素材，调用本机 HTTP 端点（如 ffmpeg 合成）出片 | **自定义节点 · http 驱动** | [`node-kit/http-tool`](../../examples/node-kit/http-tool/) |
| 做一套带自己界面、能读写数据/配置的小应用 | **渠道插件 v2**（iframe 沙箱 + 桥） | [`node-kit/plugin-node`](../../examples/node-kit/plugin-node/) |
| 想让"配方随节点走"、换配方不用改主程序 | **x- 扩展键 + steps 配方** | [`NODE_DEV_GUIDE §5`](./NODE_DEV_GUIDE.md#5-路径-c配方工具包workflowinline-思路) |

> 判断口诀：**不生成 → 展示节点；要生成 → 自定义节点；要界面 → 插件；要配方解耦 → x- 扩展键。**

---

## 文档地图

| 文档 | 给谁 | 内容 |
|---|---|---|
| [`NODE_DEV_GUIDE.md`](./NODE_DEV_GUIDE.md) | 人 + AI | **端到端主线**：四种路径的完整步骤、字段、bind、打包上架、使用、排错 |
| [`AI_CONTRACT.md`](./AI_CONTRACT.md) | AI / Agent | **机器可消费的单一契约**：必做清单、决策规则、错误码→修法、SOP、完成定义 |
| [`SCHEMA_REFERENCE.md`](./SCHEMA_REFERENCE.md) | 开发者 | 字段全表、driver/bind 契约、steps 白名单、沙箱阈值、REST API、错误码全集 |
| [`TESTING.md`](./TESTING.md) | 开发者 + AI | 三层测试法、自测工具用法、可复制测试模板、门禁命令、恶意样本清单 |
| [`TROUBLESHOOTING.md`](./TROUBLESHOOTING.md) | 所有人 | 症状 → 原因 → 修法速查表 |

权威源码（有疑问以代码为准）：`app/node_spec.py`（节点类型）、`app/resource_spec.py`（运行时）、`app/import_guard.py`（沙箱）、`app/routes_canvas_tools.py`（工具包）、`app/plugin_v2.py`（渠道插件）。

---

## 上架是什么意思（先说清楚边界）

本项目**没有插件市场/审核发布流程**。"上架"的实际含义是三件小事：

1. 节点声明被装进本机（放到 `data/canvas-node-types/` 或走安装 API）
2. 画布「添加节点」菜单里能看见、能新建、能连线执行
3. 节点数据随画布导出/导入跟随（这是自动的，声明只"认识"节点、不"裁剪"数据）

需要分享给别人时：把节点包目录或 zip 给对方，让对方安装即可。整机搬迁用「导出全部」会带上扩展类型定义。

---

## 下架：禁用还是卸载（别删错东西）

两者在「添加节点」菜单里就挨着：`⊘` = 禁用，`×` = 卸载。差别只在**文件还在不在**。

| | 禁用 ⊘ | 卸载 × |
|---|---|---|
| 磁盘上的 `.json` | **保留** | 删除 |
| 「添加节点」菜单 | 消失（收进「已禁用」分组） | 消失 |
| 已有节点 | 照常显示，但不再被接管、不会自动执行（卡片淡出 + 「已禁用」角标） | 退成「本机没有定义」的空图卡 |
| 数据 | 全在 | 全在 |
| 导出画布/节点包 | 带上完整声明 | 只剩 `external` 占位（换台机器认不出） |
| 恢复方式 | 点一下「已禁用」里的条目 | 重新安装 |
| 工具包配方 | 保留 | 一并删除 `data/canvas-tools/<id>/` |

口诀：**临时停手用禁用，彻底不要了才卸载。** 拿不准就禁用 —— 它没有副作用，恢复是一次点击。

实现细节（想手改的话）：禁用写在 `data/canvas-node-types/.disabled.json`，一个 id 一条，删掉文件等于「全部恢复」。被禁用的类型**仍在注册表里但被标记**，所以 `embed()` 导出照样能带声明 —— 禁用是「上不上架」，不是「有没有定义」。
