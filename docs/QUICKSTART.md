# 快速上手

15 分钟从零到出第一张图。三条路选一条走。

---

## 第 0 步：选一条路

| 你的情况 | 走哪条 | 需要什么 |
| --- | --- | --- |
| Windows，只想用 | 装桌面版 | 安装包 |
| 有 Python，想改代码 / 跑服务器 | 源码运行 | Python 3.10+ |
| 什么都还没装，先看看界面 | 源码运行 + 关掉生成 | Python 3.10+ |

---

## 第 1 步：跑起来

**桌面版**：双击安装包 → 装完启动 → 自动进画布。

**源码**：

```bash
git clone <仓库地址> && cd yunhai-canvas
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
python run.py
```

Windows 也可以直接双击 `run.bat`；Linux / macOS 用 `./run.sh`。

启动后浏览器打开 `http://127.0.0.1:3200/`。

**只想看看界面**（不装 ComfyUI）：

```bash
SIMPLE_GENERATION_ENABLED=0 python run.py
```

画布、资产库、应用库、MCP 都能用，点生成会明确报「已关闭」。

---

## 第 2 步：自检

```bash
python run.py --check
```

它会逐项告诉你：依赖装没装 / 数据根在哪 / 端口通不通 / ComfyUI 在不在线 / 模板要的节点缺哪个 / 模型映射对不对。

**每项都有明确结论**，不用猜。看到红的先解决红的。

---

## 第 3 步：让生成能跑（三种情况）

### 情况 A：我有 ComfyUI 和模型权重

只需要确认文件名对得上：

```bash
python scripts/check_model_map.py
```

报「ComfyUI 不认 xxx，最接近的是 yyy」就照它改名，或在 `.env` 里改映射。完整清单见 [DEPENDENCIES.md](DEPENDENCIES.md)。

### 情况 B：我有 ComfyUI，但没有这些权重

打开任意应用 → 卡片上「依赖」按钮 → 看缺什么。

- 有「下载」按钮的直接点（需要先配模型目录，见下）
- 没有按钮的，按清单里的「名称 + 放哪」自己下载

先配一次模型目录（`<数据根>/.env`）：

```ini
SIMPLE_COMFY_MODEL_DIRS=D:\ComfyUI\models
SIMPLE_COMFY_MODEL_MIRROR=https://hf-mirror.com
```

改完重启服务。

### 情况 C：我没有显卡 / 不想装 ComfyUI

去「模型接入」（`/model-providers`）接一家云端 API：

1. 新建连接 → 填地址 → 设置 Key（只写不读）
2. 「测连接」看到「连得上（xxx ms）」就通了
3. 去画布选模型，云端模型会带「云端」徽标

---

## 第 4 步：出第一张图

1. 首页「新建画布」
2. 双击空白 →「图片生成」
3. 在节点上写提示词，比如：`一只橘猫坐在窗台上，午后阳光，胶片质感`
4. 工具条点「参数」，选比例与清晰度（默认 16:9、1K 就行）
5. 点「生成」

节点角标会显示 `排队中` → `生成中 12s` → 出图。不满意的版本不会覆盖旧的，点节点上的「N 版 ›」可以来回切。

---

## 第 5 步：出第一段视频

1. 把刚才那张图当参考：从图片节点**右侧圆点**拖线到新的视频节点（方向很重要，素材 → 生成）
2. 视频节点提示词写：`镜头缓慢推近，人物抬头看向镜头`
3. 选模型（默认是 H3 无损融合）、设时长 5 秒
4. 点生成

参考图进了镜头，提示词里可以用 `<Picture 1>` 精确指它。

第一次跑 H3 会比较慢（模型加载就要十几秒），之后就快了。

---

## 第 6 步：把画布交给 AI（可选）

设置 → 常规 → MCP 服务 → 复制那段 JSON 到你的客户端配置里。

```json
{
  "mcpServers": {
    "listening": {
      "type": "http",
      "url": "http://127.0.0.1:3200/api/mcp",
      "headers": { "Authorization": "Bearer mcp-你的令牌" }
    }
  }
}
```

然后对 AI 说「在画布上建三个分镜节点，第一个是雨夜街头」—— 它就能直接改你眼前这一屏。

工具清单与配方见 [MCP-TOOLS.md](MCP-TOOLS.md)。

---

## 第 7 步：把数据搬出仓库（长期使用建议）

默认数据落在仓库里的 `data/` `assets/` `logs/`（已 gitignore）。长期用建议搬走，升级重装都不碰它：

```bat
:: Windows
setx SIMPLE_HOME "%LOCALAPPDATA%\yunhai-canvas"
```

```bash
# macOS / Linux，写进 ~/.bashrc 或 ~/.zshrc
export SIMPLE_HOME="$HOME/.local/share/yunhai-canvas"
```

重启服务生效。

---

## 接下来看什么

| 想做的事 | 文档 |
| --- | --- |
| 学会画布全部操作 | [CANVAS.md](CANVAS.md) |
| 搞懂模型、参数、任务 | [GENERATION.md](GENERATION.md) |
| 图片/视频/音频工具 | [MEDIA-TOOLS.md](MEDIA-TOOLS.md) |
| 资产库与灵感市集 | [ASSETS.md](ASSETS.md) |
| 接自己的模型 | [MODELS.md](MODELS.md) |
| 让 AI 操作画布 | [MCP.md](MCP.md) / [MCP-TOOLS.md](MCP-TOOLS.md) |
| 装不上的东西怎么修 | [FAQ.md](FAQ.md) |
