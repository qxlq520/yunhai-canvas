# 云海画布 · WorkBuddy 连接器

把本机画布暴露成一台 MCP 服务器，让 WorkBuddy（或任何 MCP 客户端）用自然语言
读取、编排、触发生成——操作的是**用户眼前正开着的那一屏画布**，不是磁盘上的旧 JSON。

## 为什么是「实况」而不是「文件」

| 方式 | 看得见未保存的改动 | 看得见选区 / 视口 | 改完页面立刻变 |
| --- | --- | --- | --- |
| REST 工具（`canvas_get` / `node_add`） | 否 | 否 | 否（刷新才见） |
| 实况工具（`canvas_state` / `node_create` / `flow_create`…） | 是 | 是 | 是 |

两条链路共用同一份 MCP 工具表：页面开着走实况，页面没开就明说「先打开画布」，
不会退回磁盘去改，免得覆盖用户没保存的东西。

## 目录

```text
connectors/workbuddy/
├── connector-meta.json        # 能力市场元信息（中英文名、描述、示例）
├── mcp.json                   # stdio 连接配置模板（__PYTHON__ / __CANVAS_ROOT__ 占位）
├── icon.svg                   # 64×64 市场图标
├── skills/canvas/SKILL.md     # WorkBuddy AI 的调度说明（工具选择、排版与说话规矩）
└── README.md
```

## 安装（本机，一条命令）

```bat
python scripts\install_workbuddy_connector.py
```

它会把真实路径填进 `mcp.json` 模板，合并写入 `~/.workbuddy/mcp.json`（已有条目不动，
改动前自动备份），然后打印下一步。只想看配置、不写文件：

```bat
python scripts\install_workbuddy_connector.py --print
```

装完在 WorkBuddy 的「连接器管理 → 右上角自定义连接器」里给 `listening-canvas` 点一次
**信任**——这是 WorkBuddy 的安全闸，脚本不替用户点。

## 自检（不经过 WorkBuddy）

```bat
python run.py                                   :: 先起服务
python scripts\live_tools.py status             :: 桥连了几屏、当前目标是哪一屏
python scripts\live_tools.py state              :: 读眼前这屏画布
python scripts\live_tools.py call node_create "{\"node_type\":\"prompt\",\"text\":\"雨夜老街\"}"
```

`status` 里 `clients: 0` 表示还没有页面连上来：打开浏览器访问 `/h3` 或 `/h3/<画布id>`，
页面会自动接上（右下角不用点任何东西）。

## 工具一览（21 个实况工具 + 13 个 REST 工具）

- **读**：`canvas_state`、`canvas_selection`、`node_list`、`node_get`、`generation_status`、`canvases_list`
- **建**：`node_create`、`node_create_many`、`flow_create`（一条链，含提示词与参考连线）
- **改**：`node_update`、`node_move`、`node_resize`、`node_delete`、`link_nodes`、`node_select`、`node_focus`、`viewport_set`、`viewport_fit`
- **跑**：`node_generate`（等同点卡片上的生成按钮，可一次给全画幅/清晰度/时长/种子，回 `task_id`）、`canvas_open`
- **通用编排**：`canvas_tools`（列出画布动作）、`canvas_agent_tool`（透传执行 `node.set_params` / `node.copy` /
  `node.group` / `node.generate_many` / `flow.batch` / `assets.save` / `pipeline.*` 等）

工具表唯一来源是 `app/live_spec.py`；页面执行器是 `static/js/canvas-live-bridge.js`。
加一个工具：两处各加一条，再补一个 `tests/test_live_bridge.py` 用例。

## 安全边界

- 桥只监听 `127.0.0.1`，`POST /api/live/tool` 必须带 `data/live_bridge.json` 里的令牌。
- 页面自己连 SSE（同源）不需要令牌——它本来就是画布的主人。
- 写工具在「设置 → MCP 服务 → 只读模式」下会从 `tools/list` 里消失，不是列出来再拒。

## 实现形态

实时工具调用的往返机制（页面连 SSE、服务端推 `tool_call`、页面执行后回传结果）
用 Python + 原生 JS 实现，桥并进 FastAPI 进程，不引入独立 Node 服务，
省掉一条跨进程连接与一套跨域令牌。
