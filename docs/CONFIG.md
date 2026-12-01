# 配置

所有变量前缀统一 `SIMPLE_`，写在 `.env`（仓库根或 `<数据根>/.env`）或系统环境变量里。完整带注释的模板见 [`.env.example`](../.env.example)。

**改完要重启服务**才生效（桌面版退出重开）。

---

## 数据根

`SIMPLE_HOME` 决定 `data/` `assets/` `logs/` 落在哪。默认是仓库目录；长期使用建议搬到仓库外，升级与重装都不会碰它。

```bat
:: Windows
setx SIMPLE_HOME "%LOCALAPPDATA%\yunhai-canvas"
```

```bash
# macOS / Linux
export SIMPLE_HOME="$HOME/.local/share/yunhai-canvas"
```

桌面版默认数据根是 `%LOCALAPPDATA%\com.yunhai.canvas`。

---

## 服务与网络

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SIMPLE_HOST` | `127.0.0.1` | 监听地址（也可在「设置 → 常规 → 服务监听」里改） |
| `SIMPLE_PORT` | `3200` | 监听端口（同上；桌面版被占用时在 3200–3209 顺延） |
| `SIMPLE_ALLOW_REMOTE` | `0` | 默认只接受 Host 为本机名的请求（其它返 421）。对外服务**必须先开启访问鉴权** |
| `SIMPLE_AUTH_DISABLED` | 空 | 设 `1` 强制关闭访问鉴权（忘了密码时的逃生口）；正常开关在「设置 → 常规 → 访问鉴权」 |
| `SIMPLE_OPEN_BROWSER` | `1` | 启动后自动开浏览器 |

### 在界面里改监听地址与端口

`设置 → 常规 → 服务监听` 可以直接改这两项，落盘到 `<数据目录>/network.json`，
**改完要重启**（监听 socket 在启动时就绑定了）：桌面版点「立即重启」，网页版关窗口重跑
`start-service.bat`（或 `python run.py`），用新地址打开。

优先级：**命令行 `--port` > `network.json` > 环境变量 / `.env` > 默认值**。
文件排在环境变量前面是刻意的——桌面版每次启动都会注入它自己挑的 `SIMPLE_PORT`，
否则「设置里改端口」在桌面版永远不会生效。临时换端口用 `python run.py --port 3210`
（只影响本次启动，不改保存值）。

两个硬约束：

- **地址必须写 IP**（`127.0.0.1` / `0.0.0.0` / `192.168.1.10`），不接受域名——域名要过 DNS，
  解析失败服务就起不来；
- **改成非回环地址（如 `0.0.0.0`）前必须先开访问鉴权**，否则保存会被拒绝。保存成功后
  Host 白名单随之放行（不用再设 `SIMPLE_ALLOW_REMOTE`），但 HTTP Basic 不加密传输，
  公网仍要自己做 HTTPS 反向代理。

**访问鉴权**默认关闭，账号密码在界面里设（`设置 → 常规 → 访问鉴权`），落盘到 `<数据目录>/auth.json`，密码只存 PBKDF2-HMAC-SHA256 派生值。打开后全站走 HTTP Basic：页面、图片、缩略图、iframe 嵌入页、文件下载一起受保护；`/api/mcp` 例外，那里仍用 MCP 自己的令牌。想给局域网/公网提供服务时：先开鉴权，再改监听地址（或设 `SIMPLE_ALLOW_REMOTE=1`）。

---

## 目录覆盖

一般不用改，测试或特殊部署时才用。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SIMPLE_DATA_DIR` | `<数据根>/data` | 配置、任务、注册表 |
| `SIMPLE_CANVAS_DIR` | `<数据根>/data/canvases` | 画布 JSON |
| `SIMPLE_ASSET_DIR` | `<数据根>/assets` | 素材与产物 |
| `SIMPLE_LOG_DIR` | `<数据根>/logs` | 日志 |
| `SIMPLE_PREVIEW_DIR` | `<数据根>/assets/_preview` | 缩略图缓存 |
| `SIMPLE_DB_PATH` | `<数据根>/data/library.db` | 资产库索引（SQLite）；删了只丢分类标签，文件不受影响 |
| `SIMPLE_LEGACY_ASSET_ROOTS` | 空 | 只读历史素材根，多个用系统路径分隔符 |
| `SIMPLE_UPLOAD_MAX_MB` | `200` | 单文件上传上限 |

---

## 生成开关与执行端

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SIMPLE_GENERATION_ENABLED` | `1` | `0` = 关掉生成通道（提交直接报「已关闭」），只看画布 |
| `SIMPLE_COMFY_URL` | `http://127.0.0.1:8188` | 内置执行端初始地址；之后在 `/plugins` 里可改、可切默认渠道 |
| `SIMPLE_COMFY_ROOT` | 自动探测 | 只读：显示只存在于 ComfyUI 目录的素材 |
| `SIMPLE_COMFY_INPUT_DIR` / `_OUTPUT_DIR` | 自动探测 | 同上，指定素材读写目录 |

---

## 并发与重试

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SIMPLE_COMFY_CONCURRENCY` | `1` | 本地执行端并发上限：一次放几条进 ComfyUI，其余排队。**16G 卡跑 H3 就占 14G，别调大** |
| `SIMPLE_COMFY_QUEUE_TIMEOUT` | `1800` | 排队上限（秒），超时报「排队超时」而不是无限等 |
| `SIMPLE_COMFY_RETRY` | `1` | 瞬时错误（显存不足 / 连接被拒）自动重试次数；**超时不重试** |

运行期还能在 `/api/gen-concurrency` 改模式（串行 / 并行）与上限 1–32，降上限不砍正在跑的。

---

## 模型目录与下载

依赖检查与一键下载要用。不配的话点下载会报「没找到模型目录」。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SIMPLE_COMFY_MODEL_DIRS` | 空 | **扫描与落盘**的模型根，多个用系统路径分隔符（Windows 分号 / 其它冒号）。第一个是主根，其余用于「别处已有」判定 |
| `SIMPLE_COMFY_MODEL_HOSTS` | 空 | 追加放行的下载域名（逗号分隔），内网镜像用 |
| `SIMPLE_COMFY_MODEL_MIRROR` | 空 | 镜像根：换域名不换路径，例如 `https://hf-mirror.com` |

```ini
SIMPLE_COMFY_MODEL_DIRS=D:\ComfyUI\models
SIMPLE_COMFY_MODEL_MIRROR=https://hf-mirror.com
```

内置白名单已含 `huggingface.co` / `hf.co` / `civitai.com` / `hf-mirror.com`，只接受模型权重扩展名。

---

## 模型占位符映射

工作流里写的是占位符，运行时替换成真实文件名。详见 [DEPENDENCIES.md](DEPENDENCIES.md) 第 4 节。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SIMPLE_MODEL_H3_UNET` | 空 | H3 底模（参考生视频） |
| `SIMPLE_MODEL_H3_UNET_SINGLE` | 空 | H3 单采底模 |
| `SIMPLE_MODEL_H3_TEXT_ENCODER` | 空 | H3 文本编码器 |
| `SIMPLE_MODEL_MAP` | 空 | 其余占位符映射，一行 JSON：`{"占位符":"真实文件"}` |

优先级：`workflows/_spec/model_map.default.json` < `<数据根>/.env` < 系统环境变量。

---

## 插件

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SIMPLE_PLUGIN_DIR` | `<数据根>/data/plugins` | 插件包目录 |
| `SIMPLE_PLUGIN_REGISTRY_FILE` | `<数据根>/data/plugins.json` | 插件注册表 |
| `SIMPLE_PLUGIN_MAX_ZIP_MB` | `8` | 插件 zip 大小上限 |
| `SIMPLE_PUBLIC_BASE_URL` | 空 | 外部 API 渠道取参考素材用的公网基址；不配则把素材内联成 base64 |

---

## 排查

```bash
python run.py --check        # 逐项检查依赖 / 数据根 / 端口 / ComfyUI / 节点 / 模型映射
```

配置读的是哪一份、数据根到底在哪：

```
GET /api/status      # 返回 version / port / data_dir / 降级记录
```

| 现象 | 原因 |
| --- | --- |
| 改了 `.env` 没生效 | 没重启服务 |
| 配置被覆盖了 | 写到了仓库根 `.env`，而桌面版读的是 `<数据根>/.env` |
| 端口一直变 | 3200 被占用，在 3200–3209 顺延；固定端口用 `SIMPLE_PORT` |
| 局域网访问 421 | 没开 `SIMPLE_ALLOW_REMOTE` |
