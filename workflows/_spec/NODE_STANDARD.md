# 画布节点标准（node spec v1）

这份文档定义「画布上能放什么节点」这件事的通用契约。四个使用方读同一份描述：
画布前端（渲染）、后端（校验与导入导出）、插件（自带节点）、第三方工具（读写画布文件）。

一句话原则：**类型描述只用来「认识」节点，不用来「裁剪」节点。**
没声明的字段一律原样保留，认不出的类型也不丢数据 —— 这是兼容性唯一的兜底。

---

## 0. 三套标准的分工

| 标准 | 回答什么问题 | 唯一真相源 | 代码 |
| --- | --- | --- | --- |
| 画布节点 | 节点有哪些类型、卡片长什么样、能接什么 | `workflows/_spec/node_types.json` | `app/node_spec.py` |
| 插件包 | 第三方包怎么装、能拿什么权限、界面放哪 | manifest v2（`storyboard-channel-plugin`） | `app/plugin_spec.py` / `app/plugin_v2.py` |
| 工作流参数 | 一个工作流对外暴露哪些参数、单位怎么统一 | `workflows/_spec/standard_vars.json` | `app/workflow_spec.py` |

三者的关系：**插件可以声明画布节点**（manifest 的 `nodes` 段），节点可以绑定工作流
（`workflow` / `customModel` 字段），工作流参数走参数契约。同一套命名与校验规则贯穿。

---

## 1. 画布文档模型

画布文件（`data/canvases/<id>.json`）是**裸画布**，永远不带信封。信封只出现在导入导出：

```jsonc
{
  "format": "storyboard-canvas",      // 或 "infinite-canvas"（前端导出用这个名字）
  "version": 2,
  "exported_at": 1763000000000,
  "generator": { "app": "yunhai-canvas", "surface": "h3" },
  "nodeTypes": [ /* 非内置节点类型，见第 6 节 */ ],
  "canvas": { "title": "...", "icon": "🎬", "viewport": {...}, "settings": {...} },
  "nodes": [ ... ],
  "connections": [ ... ],
  "assets": [ { "url": "...", "kind": "image", "name": "..." } ]
}
```

- `format` 的两个取值都是既有契约，**不得改名**（改了旧画布全废，见 AGENTS R4）。
  导入端两个都认；导出端各写各的。
- `version: 2` 的唯一增量是 `nodeTypes`。v1 文件（没有这个字段）照常导入。
- 信封字段在落盘前一律剥掉：`canvas` / `format` / `version` / `exported_at` /
  `generator` / `assets` / `nodeTypes`（`app/canvas_store.py: ENVELOPE_KEYS`）。

### 节点

```jsonc
{
  "id": "H3-TGDS-A",          // 画布内唯一；导入时冲突会加后缀去重
  "type": "minimax",          // 决定用哪张类型描述
  "x": 120, "y": 80,          // 左上角坐标（画布坐标系，非屏幕）
  "w": 332, "h": 220,         // 只影响命中框；卡片真实尺寸是 cardW/cardH
  "nodeKind": "gen",          // gen=生成节点 / asset=素材；缺省时按结构推断
  "title": "", "category": "", "prompt": "", "...": "类型自带字段"
}
```

### 连线

```jsonc
{ "id": "c_xxx", "from": "节点A", "to": "节点B" }
```

v1 的连线只有两端，**没有端口**。扩展节点如需区分「接到哪个入口」，可加
`fromPort` / `toPort`（字符串），读不到就按「唯一入口」处理 —— 老画布与老前端
不会因为多这两个字段就不认这条线。

---

## 2. 节点类型描述符

一条描述就是一个 JSON 对象。顶层不许出现未声明的键，扩展键统一 `x-` 前缀。

| 字段 | 必填 | 取值 | 说明 |
| --- | --- | --- | --- |
| `id` | ✔ | `^[a-z][a-z0-9]*([._-][a-z0-9]+)*$`，≤64 | 内置 id 不含点；含点的都是扩展类型 |
| `label` | | ≤24 字 | 卡片标题兜底文案 |
| `kind` | | `gen` / `media` / `asset` | 生成 / 两用 / 素材 |
| `card` | | `video` / `image` / `audio` / `text` / `generic` | 用哪种卡片渲染 |
| `ports.in` / `ports.out` | | `image` `video` `audio` `text` `any`，各 ≤8 | 能接什么、能吐什么 |
| `caps` | | `generate` / `asset` / `container` / `passthrough` | 能力位，决定工具栏动作 |
| `fields` | | ≤24 项，见下表 | 卡片字段与校验规则 |
| `version` | | 整数 | 描述自身版本，默认 1 |
| `note` | | ≤200 字 | 给人看的一句话说明 |

### 字段（`fields[]`）

| 键 | 说明 |
| --- | --- |
| `key` | `^[A-Za-z][A-Za-z0-9_]{0,31}$`，同一类型内唯一 |
| `type` | `text` `textarea` `number` `int` `bool` `select` `media` `model` `aspect` `json` |
| `label` | ≤24 字 |
| `options` | `type=select` 时必填，1~32 项 |
| `min` / `max` / `step` | 数值范围；`min > max` 直接拒 |
| `multiple` | 该字段是数组 |
| `required` | 提交生成前必须给值 |
| `default` | 默认值 |
| `note` | ≤200 字 |

`media` 的合法形态有两种，两种都要认：`{url, kind, name}` 对象，或裸 URL 字符串。

### 扩展键（`x-`）

正式字段之外的东西一律挂 `x-` 前缀，键名限 `^x-[a-z0-9-]{1,24}$`。
这类键**不参与校验、不看值**，原样穿过 `validate()` 进目录 —— 认不出它们的旧前端
读不到就按缺省处理，不影响老画布。

| 键 | 取值 | 说明 |
| --- | --- | --- |
| `x-render` | `markdown` | 卡片正文怎么画。写了本机没实现的取值，空卡会写「画法「xx」本机没有实现」并在控制台警告一次，不会静默当没写 |
| `x-icon` | `text` / `note` / `image` | 菜单条目图标，认不出回落 `text` |
| `x-size` | `[宽, 高]` | 新建时的卡片尺寸，缺省 `380 × 240` |
| `x-sample` | 字符串 | 新建时的初始正文（存进节点的 `prompt`） |
| `x-empty` | 字符串 | 空卡占位那行字，缺省「类型名 · 双击写正文」 |
| `x-menu` | `false` | 不上架到「添加节点」菜单，只随插件或画布文档进来 |
| `x-nodekind` | `asset` | 按素材节点算。**纯展示节点（无 `runtime`、`caps` 不含 `generate`）一律按生成节点落地** —— 素材卡在节点坞里不出现，而坞就是这类节点唯一的正文入口 |

扩展键只影响**本机前端看上去什么样**，不写进导出语义 —— 换一台没装这个类型的机器，
节点仍是「外部」角标 + 数据原样。

---

## 3. 四类来源与命名空间

| 来源 | 位置 | id 规则 | 生效范围 |
| --- | --- | --- | --- |
| 内置 | `workflows/_spec/node_types.json` | 不含点（`image` / `minimax` / `voice` / `prompt` / `output`） | 全局，不可覆盖 |
| 本机扩展 | `<SIMPLE_HOME>/data/canvas-node-types/*.json` | 必须含点（如 `acme.storyboard`） | 全局 |
| 插件声明 | 插件 `manifest.json` 的 `nodes` 段 | 必须以 `<appid>.` 开头 | 随插件启停进出 |
| 文档内嵌 | 画布文件 `nodeTypes` 段 | 任意非内置 id | **仅本进程内存**，重启即忘 |

- 内置 id 是保留字：扩展包、插件、文档都覆盖不了，写了返回「内置类型 id 不可覆盖」。
- 文档内嵌的类型不落盘、不执行 —— 导入别人的画布不该顺带往本机装东西。
- 冲突按「内置 > 本机扩展 > 插件 > 文档」优先级取，低优先级的冲突进 `problems`。

### 扩展包文件格式

单文件单类型，或多类型：

```jsonc
{ "types": [ { "id": "acme.storyboard", "label": "场记板", "kind": "gen",
               "card": "generic", "ports": { "in": ["text"], "out": ["any"] },
               "caps": [], "fields": [ { "key": "note", "type": "textarea" } ] } ] }
```

坏文件不会拖垮整张目录：解析失败的进 `problems`，其余照常生效。

### 装进去的三条路

| 做法 | 操作 | 适合 |
| --- | --- | --- |
| 画布上传 | 「添加节点 → 上传节点类型…」，选一个 `.json` | 一次性试装，不用知道 `data/` 在哪 |
| 直接放文件 | 丢进 `<SIMPLE_HOME>/data/canvas-node-types/`，刷新画布 | 开发期反复改 |
| 走接口 | `POST /api/canvas/node-type-pack/install` | 脚本批量装 / CI |

三条路落点相同：都是 `<扩展目录>/<id>.json`，区别只是谁在写文件。上传走的是同一套
`validate()`，所以拒绝原因与别的入口完全一致（中文、带 `code`）：

- 全都不合规 → `400 all_rejected`，`rejected` 里逐条给原因；
- 部分合规 → 装能装的，装上的进 `installed`，剩下的进 `rejected`；
- 内置 id → `400 builtin_locked`，一个字都不写；
- 一个文件里放多个类型 → 按文件落盘，卸载时整份一起消失（删文件比按 id 抠声明更可预期）。

**整机搬迁**：「添加节点 → 导出我的节点类型…」把本机装过的全部声明打成一个包
（`GET /api/canvas/node-type-pack/export`，导的是原始声明：`note`、`x-` 键、原始
`version` 都在）。在另一台机器上「上传节点类型…」选这份包，一次装回，与原来逐字一致。
插件声明的类型不在这份包里 —— 它们随插件分发，装成文件会在插件卸掉后残留。


---

## 4. 内置类型一览

| id | card | 典型用途 | 关键字段 |
| --- | --- | --- | --- |
| `image` | image | 图片生成 / 图片素材（同一个 type，按 `nodeKind` 分） | `images` `finalUrl` `prompt` `imageModel` |
| `minimax` | video | 视频生成，一段一段出片 | `segments` `aspectRatio` `duration` `workflow` |
| `voice` | audio | 配音 / 音色克隆 | `history` `prompt` `voiceModel` |
| `prompt` | text | 提示词段落 | `prompt` `segments` |
| `output` | image | 素材汇总节点（多个生成节点汇到一处） | `images` `name` `url` |

完整字段定义见 `workflows/_spec/node_types.json`。

---

## 5. 纯展示节点：笔记 / 说明 / 外部数据

不是所有节点都要出片。笔记、分镜说明、客户给的参数表、外部系统拉的清单 —— 这些东西
需要一个能摆在画布上、能连线、能跟着导出走的卡片，但**不生成任何东西**。

写法就是第 2 节那份描述符，只是**不声明 `runtime`**，改用 `x-render` 说卡片怎么画：

```jsonc
// data/canvas-node-types/md.markdown.json
{
  "format": "storyboard-node-types", "version": 1,
  "types": [{
    "id": "md.markdown",
    "label": "Markdown 笔记",
    "kind": "asset",              // 不进生成链
    "card": "generic",            // 只是给人看的标注；实际画法由前端按内容推断，见下文
    "ports": { "in": ["text", "any"], "out": ["text"] },
    "caps": [],                   // 没有任何能力位，工具栏也就没有生成动作
    "fields": [{ "key": "prompt", "type": "textarea", "label": "Markdown 正文" }],
    "x-render": "markdown",
    "x-icon": "note",
    "x-size": [380, 260],
    "x-sample": "# 新节点\n\n双击卡片写正文。",
    "note": "纯展示节点，不参与生成"
  }]
}
```

装好后「添加节点」菜单底部多一组「自定义」，点一下就在落点建出卡片，正文取自
`x-sample`，改字即时重画（源文在节点的 `prompt` 字段，跟着画布一起存）。

### `x-render: markdown` 认哪些语法

| 支持 | 说明 |
| --- | --- |
| 标题 `#` ~ `######` | 卡片里最多排到 `h4`，再深也按 `h4` |
| 无序列表 `-` `*` `+` / 有序列表 `1.` | 单项列表，不支持嵌套 |
| 引用 `>` | 左侧竖线 |
| 围栏代码块（三个反引号）/ 行内代码 | 不做语法高亮 |
| 粗体 `**` / 斜体 `*` / 删除线 `~~` / 链接 `[]()` | 链接只放行 `http(s)` |
| 分隔线 `---` | 一条横线 |
| **不支持** | 表格、图片、任务列表、脚注 —— 卡片预览够用即可，不做完整 CommonMark |

安全口径：**先整体转义，再套标签**，原文里的 HTML 一律当文字；链接只放行 `http(s)`，
`javascript:` 之类会被当普通文字留下。渲染是前端本地的，不经后端、不执行脚本。

### 两条容易踩的

- **尺寸走 `cardW/cardH`，不看声明里的 `card`。** 前端 `cardKind()` 是按节点内容推断卡型的
  （只有内置 `prompt` 强制走 text 卡，那卡固定 300×110、不认自定尺寸），自定义类型一律落到
  带缩放柄的那条分支：新建时 `x-size` 写进 `cardW/cardH`（缺省 `380×240`），老节点没有这两个
  字段时按 `332×220`。所以 `card` 写 `generic` 还是 `image` 都不改变布局，别指望用它换卡片样式。
- **别用 `x-` 之外的名字放自己的说明键。** `validate()` 会当成拼错的正式字段直接拒
  （`bad_type`）。要加新画法，就在 `x-render` 里加取值，前端补一层分支。

### 想加新画法（例如 `table` / `gallery`）

前端只有两处，都在 `static/js/canvas-ext-nodes.js`：

1. 写一个 `paintXxx(el, node)`，往 `.h3-media` 里画；
2. 在 `RENDERERS` 表里登记 `{ xxx: paintXxx }` —— `decorate()` 按这张表分派，不用改。

没有登记的取值不会静默失败：空卡写「画法「xxx」本机没有实现」，控制台警告一次
（同一取值只报一次）。后端不用改 —— 它只负责把 `x-` 键原样送到前端。

### 声明里的字段，面板上真能填

`fields` 里除 `prompt` 之外的项，会渲染在当前编辑入口的正文框上方：**常态是节点坞**
（选中节点后浮出来的那条，`canvas-node-dock.js`），点开完整面板时则挂在面板正文框上。
`text` / `textarea` / `number` / `int` / `bool` / `select` 各对应一个控件，值写进节点的
`params`；不认识的控件类型退成单行文本（不报错、不丢值）。

`key` 为 `title` 的字段是**例外**：它直接写 `node.title`，卡片标题与坞标题跟着变
—— 这就是「卡片标题」那个字段，不用另外约定。

`prompt` 永远是基线那个编辑框（坞里的 textarea / 面板里的 contenteditable），
不重复渲染（两个输入口会互相盖值）。

> 为什么纯展示节点不能标成 `asset`：坞的 `isAssetCard()` 会把素材卡整块藏起来
> （素材卡只在卡片右上角有替换钮），面板又会被坞接管逻辑自动收回 —— 标成 asset
> 等于这个节点没有正文入口。所以补丁层在建节点时一律按 `gen` 落地，并让 dock 对
> 纯展示扩展节点放行（`__extNodes.isPlain()`）。

### 以后再新增一个节点，要动什么

分三种，只有第一种是零改动：

| 你要做的 | 改代码？ | 落在哪 |
| --- | --- | --- |
| **自己定义一个节点**（笔记、参数表、外部清单…） | 不用 | 写一份 json，菜单「上传节点类型…」装上即可 |
| **要参数面板 / 能真的跑**（comfyui、http、plugin） | 不用 | 声明里加 `runtime.driver` + `ui.sections`，由 `canvas-custom-node.js` 接管渲染与提交 |
| **换一种卡片画法**（`table` / `gallery` / 时间线…） | 要 | `canvas-ext-nodes.js` 的 `decorate()` 加一个 `x-render` 分支 |
| **往仓库里加内置类型** | 要一条声明 | `workflows/_spec/node_types.json` 加一条；基线菜单没有的 id 会自动进「自定义」组 |

不用改的部分：导出（三条通道都读 `used_ids` + `embed`）、导入（四条通道都调
`register_document`）、校验（`validate` 一处）、未知类型兜底（`external`）。

两处硬约束，写声明时就得知道：

- **字段控件类型是白名单**（`text/textarea/number/int/bool/select/media/model/aspect/json`）。
  加一种就要后端 `FIELD_TYPES` 与前端 `canvas-custom-node.js` 的 `control()` 同时改，
  否则声明会被 400 拒（`bad_field`）—— 这是刻意的，避免「后端收了、前端不认」。
- **顶层键也是白名单。** 自有说明一律用 `x-` 前缀，正式字段名拼错会被当成
  `bad_type` 拒掉，不会被静默忽略。

---

## 6. 导入导出规则

**三条导出通道，现在都带 `nodeTypes`**（这一点必须一致，否则类型会断在某一条路上）：

| 通道 | 形态 | 谁组装 |
| --- | --- | --- |
| `GET /api/canvases/<id>/export` | v2 信封 | `canvas_store.export_document()` |
| 全量包 zip 内 `canvases/<id>.json` | v2 信封（与上面同一份组装） | `canvas_store.export_document()` |
| 画布页「更多 → 导出画布 JSON」 | v1 文档 + `nodeTypes` | 前端补丁 `canvas-ext-nodes.js` 的 `buildDoc()` |

v2 信封规则：

1. 信封写 `version: 2`，画布数据整份放在 `canvas` 下；
2. `nodeTypes` 只带**非内置**类型 —— 内置类型的权威在本仓库，重复写入只会把语义冻进历史文件；
3. 完全不认识的节点也带上一条 `external` 描述（只有 id），保证对方知道「这里有个节点」。

画布页那个导出按钮**只在画布真的用到非内置类型时才接管**：全是内置节点时交回基线，
导出的仍是原来那份 v1 文档（不多一个字段），免得把一份复刻实现的风险摊到所有画布上。

导入（五条路，登记时机不同但都用 `node_spec.register_document()`）：

| 入口 | 登记点 |
| --- | --- |
| `POST /api/canvases/import`（单个/多个 JSON） | 每个 item 的 `nodeTypes`，先登记再落盘 |
| `POST /api/imports`（画布管理页「导入 → 画布 JSON」多文件任务） | 每条 entry 落盘前登记（`app/imports.py`） |
| 全量 zip 导入 | 包内每份画布的 `nodeTypes`，归一化之前先登记（归一化会剥掉信封） |
| 画布页「导入画布」 | 补丁层截住 change → `POST /api/canvas/node-type-pack/register` → **重放**一次 change 交给基线 |
| 画布「上传节点类型…」 | 不登记到内存，直接 `install` 落盘（长期共存走这条） |

前四条都是**内存登记**：进程内有效，重启即忘，不落盘不执行。这是刻意的 ——
导入别人的画布不该顺带往你机器上装东西；想长期用就把类型 `install` 到
`data/canvas-node-types/`。

登记之后仍然：

1. 认不出的 `type` **不拦导入**：节点原样保存，前端按 `generic` 卡片渲染并挂「外部」角标；
2. 响应里给体检结果：

```jsonc
{ "node_types": { "accepted": ["acme.storyboard"], "rejected": [{"id":"image","reason":"..."}],
                  "unknown": ["vendor.timeline"] } }
```

`unknown` 非空时，画布能用但那些节点是「哑」的：能移动、能连线、能原样导出，
不能生成 —— 需要装对应的节点包。

**画布页导入为什么要「拦截再重放」**：基线 `importCanvasFile()` 走的是「前端建画布」
（先 `POST /api/canvases` 再 `PUT` 节点），不经过后端导入接口，而 `parseCanvasDocument()`
只认节点数据，文件里的 `nodeTypes` 会被丢掉。拦截 → 登记 → 把同一个文件放回 input 重放
change，基线就会照原样跑完，导出/导入两侧都不需要改基线。

---

## 7. 插件声明节点

`manifest.json` 顶层加 `nodes` 数组，内容就是第 2 节的描述符，id 锁在 appid 命名空间：

```jsonc
{
  "format": "storyboard-channel-plugin",
  "version": 2,
  "id": "acme-storyboard-kit",
  "appid": "acme-storyboard-kit",
  "nodes": [
    { "id": "acme-storyboard-kit.shot", "label": "镜头卡", "kind": "gen",
      "card": "generic", "ports": { "in": ["image"], "out": ["video"] },
      "fields": [ { "key": "note", "type": "textarea" } ] }
  ]
}
```

- 声明不合规 → 安装时直接拒（中文原因，不是静默忽略）；
- 装好后启用才生效，停用 / 卸载即消失，**不删画布数据**；
- 插件不许声明内置 id，也不许跨 appid 声明。

---

## 8. 兼容矩阵

| 场景 | 行为 |
| --- | --- |
| 老画布（无 `nodeKind`） | 按 `type` + 结构推断，落盘时补写 |
| 老画布（`images` 里是裸 URL） | 归一成 `{url, kind, name}` 对象 |
| 旧版导出（v1，无 `nodeTypes`） | 照常导入，未知类型走 `unknown` |
| 前端导出的 `infinite-canvas` | 顶层 nodes 形态，导入端已归一 |
| 新画布在旧版本打开 | 未知类型当图片卡，数据不丢，再导出仍带类型描述 |
| 扩展类型未安装 | 能开、能存、能导出，不能生成 |
| 新增扩展类型（上传 / 落盘 / 插件） | 零改代码：刷新即进「自定义」组，卡片按 `x-render` 画 |
| 新增内置类型（`node_types.json` 加一条） | 基线菜单没有的 id 自动进「自定义」组（`ON_BASELINE_MENU` 之外） |
| 未声明 `x-render` | 仍按图片卡画，空态文案换成「类型名 · 双击写正文」，不留「待生成图片」 |
| 声明 `kind: asset` | 建出来的节点 `nodeKind=asset`（素材角标、坞里的动作跟着变） |
| 声明里出现新字段类型 / 新顶层键 | 必须同时进后端白名单（或用 `x-`），否则 `bad_field` / `bad_type` 400 |

---

## 9. 校验接口（第三方自查用）

```
GET  /api/canvas/node-types                  # 全量目录 + problems
GET  /api/canvas/node-types?ids=a,b          # 只取这些，missing 里报缺口
GET  /api/canvas/node-types/<type_id>        # 单个；未定义时返回 external 描述而不是 404
POST /api/canvas/node-types/validate         # 提交一条描述，通过则回归一化结果
```

`validate` 的请求体就是描述符本体，扩展类型可加 `"namespace": "acme"` 让 id 前缀被校验：

```bash
curl -s http://127.0.0.1:3200/api/canvas/node-types/validate \
  -H 'Content-Type: application/json' \
  -d '{"id":"acme.shot","label":"镜头卡","kind":"gen","namespace":"acme"}'
```

常见拒绝原因：`bad_id`（命名不合规 / 缺命名空间）、`bad_card`（card 不在枚举内）、
`bad_field`（key 不合法、select 缺 options、min > max）、`bad_type`（出现未声明的顶层键）。

### 安装 / 列表 / 卸载 / 临时登记

```
GET    /api/canvas/node-type-pack              # 本机扩展目录装了什么：files[] + types[] + problems[]
GET    /api/canvas/node-type-pack/export       # 把装过的声明打成一个包（原始声明，可再 install）
POST   /api/canvas/node-type-pack/install      # 装一份声明，写 <扩展目录>/<id>.json
POST   /api/canvas/node-type-pack/register     # 只登记到内存，不落盘（导入文件自带类型时用）
DELETE /api/canvas/node-type-pack/<type_id>    # 按 id 删对应的扩展文件
```

```bash
# 装
curl -s -X POST http://127.0.0.1:3200/api/canvas/node-type-pack/install \
  -H 'Content-Type: application/json' --data-binary @examples/node-types/markdown.json
# → {"ok":true,"installed":["md.markdown"],"files":[...],"rejected":[],"types":[{...}]}

# 临时登记（画布页导入那条路自己调；也可以手工喂一份声明试渲染）
curl -s -X POST http://127.0.0.1:3200/api/canvas/node-type-pack/register \
  -H 'Content-Type: application/json' -d '{"types":[{"id":"acme.tmp","label":"临时卡"}]}'
# → {"accepted":["acme.tmp"],"rejected":[],"external":[],"total":1,"ok":true,"persisted":false}

# 卸（内置 id 返回 400 builtin_locked，没有文件可删）
curl -s -X DELETE http://127.0.0.1:3200/api/canvas/node-type-pack/md.markdown
# → {"ok":true,"removed":"md.markdown","file":"...","still_defined":false}
```

`register` 与 `install` 的区别只有一件事：**落不落盘**。前者进程内有效、重启即忘，
用于「这个画布带了类型定义，先让它认得出来」；后者才是「我要一直有这个类型」。
两者的校验、内置 id 拦截、`x-` 透传完全一致。

`install` 的请求体三种形态都收：裸描述符、`{"types":[...]}`、`{"doc":{...}}`；
一次最多 20 个类型。全部不合规才报错，部分合规则装能装的那些。

> 路径别写成 `/api/canvas/node-types/install` —— 会被 `/api/canvas/node-types/{type_id}`
> 抢先匹配掉，返回 405。所以安装类接口单独走 `node-type-pack` 这个前缀。

---

## 10. 代码位置

| 文件 | 职责 |
| --- | --- |
| `workflows/_spec/node_types.json` | 内置类型目录（唯一真相源） |
| `app/node_spec.py` | 加载、校验、注册表、导出内嵌、导入登记 |
| `app/routes_canvas.py` | 三个只读接口 + 导入体检 |
| `app/routes_node_pack.py` | 安装 / 列表 / 卸载扩展类型（只写 `data/canvas-node-types/`） |
| `app/plugin_spec.py` | manifest `nodes` 段的命名空间校验 |
| `static/js/canvas-node-standard.js` | 前端补丁层：外部节点角标 + `window.__nodeStd` |
| `static/css/canvas-node-standard.css` | 角标样式（伪元素，不参与卡片布局） |
| `static/js/canvas-ext-nodes.js` | 前端补丁层：菜单上架 + `x-render` 渲染 + 面板收口（`window.__extNodes`） |
| `static/css/canvas-ext-nodes.css` | 自定义节点卡片与菜单样式 |
| `examples/node-types/markdown.json` | 可直接装的纯展示节点示例 |
