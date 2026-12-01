# desktop/ — 云海画布 Windows 桌面板

Tauri 2 壳，只做「浏览器干不了」的事；画布业务仍全部在 `../app/` 与 `../static/`，本目录**不改它们一行**。

规划文档：`libtvs_Windows桌面板规划.md`（在 WorkBuddy 工作区）。

## 状态

| 里程碑 | 状态 | 内容 |
|---|---|---|
| M0 骨架 | **完成 2026-11-17** | 窗口 + loading 页 + 端口轮询 + 就绪后导航 + 屏幕尺寸收敛 |
| M1 进程打通 | **完成 2026-11-17** | 壳自己拉后端、复用已有实例、Job Object 回收、单实例、日志落盘 |
| M2 桌面体验 | **完成 2026-11-22** | 数据根复用旧数据、窗口尺寸记忆、bridge 注入、6 个原生命令 + 能力契约表；**拖放与剪贴板已放开**（见「WebView2 的两个默认值」） |
| M3 打包 | **完成 2026-11-17** | PyInstaller sidecar + NSIS 安装包 + 运行库前置 |
| M3.5 公开发布 | **进行中** | 已做：NOTICE/隐私声明、开源合规门禁、**自动更新（签名 + latest.json）**、用户数据与安装目录分离；未做：代码签名证书 |
| M4 扩展闭环 | 未开始 | `driver=plugin` 分派 + effect 委托 |

## 加载与进程模型

窗口**不能**用 `tauri://localhost` 或自定义协议加载前端 —— `app/main.py` 的 Host 闸只放行
`127.0.0.1 / localhost / ::1`，别的来源一律 421。所以：

```
启动 → 显示内嵌 loading 页 → 找后端 → 端口通了 → navigate 到 http://127.0.0.1:<port>
```

「找后端」的规则（`src/backend.rs::prepare`）：

1. `desktop.config.json` 里的端口**已经在监听** → 直接复用，不动它（别人的进程归别人管）；
2. 没在监听且 `autoStart=true` → 系统分配空闲端口，拉起子进程；
3. 拉起时注入 `SIMPLE_PORT / SIMPLE_HOME / LIBTVS_DESKTOP=1`，参数带 `--no-browser --port`；
4. 子进程挂进 **Job Object**（`KILL_ON_JOB_CLOSE`），壳退出或崩溃时整棵树一起结束，
   包括 Python 派生的 ffmpeg —— 不会留孤儿进程；
5. 窗口进程被**单实例**插件拦住：第二次启动只聚焦已有窗口，不产生第二套后端。

| 项 | 值 |
|---|---|
| 数据根（`SIMPLE_HOME`） | 见下面「数据根」一节，**不一定是** `%LOCALAPPDATA%` |
| 后端日志 | `<数据根>\logs\desktop-backend.log` |
| 工作流模板 | `<数据根>\workflows\`（`_spec`/`canvas` 随包播种，`imported`/`custom` 是用户的） |
| 可替换后端 | `<数据根>\backend\yunhai-canvas-backend.exe`（有就优先用，见下节） |
| 窗口状态 | `%APPDATA%\com.yunhai.canvas-lite\window-state.json`（上次关窗的样子） |
| 窗口大小偏好 | `%APPDATA%\com.yunhai.canvas-lite\window-prefs.json`（设置里选的那一档） |
| 壳日志 | 控制台（debug 构建）；发布版走 stdout 重定向 |
| 程序解析顺序 | `LIBTVS_BACKEND_EXE` → `<数据根>\backend\…exe` → `resources/backend/…exe` → 工程根 `.venv\Scripts\python.exe run.py`（仅 debug） |

## WebView2 的两个默认值（2026-11-22 修）

壳的窗口是**代码里建的**（`tauri.conf.json` 的 `windows` 是空数组），所以 Tauri 的默认值
就等于 WebView2 的行为。两个默认值会让桌面版比网页版少功能：

| 默认 | 后果 | 现在 |
|---|---|---|
| `drag_drop_handler_enabled = true` | Tauri 接管 WebView2 的拖放处理器去发自己的 `DragDropEvent`，接管期间页面**收不到** `dragover`/`drop` —— 拖文件进画布/上传区毫无反应（网页版正常） | `.disable_drag_drop_handler()`：壳不用 `DragDropEvent`，拖放还给页面，与网页版走同一条 JS |
| `clipboard = false` | Windows 上 WebView2 拒绝 `navigator.clipboard.*`，前端 29 处「复制」（提示词/路径/日志）静默抛 `NotAllowedError` | `.enable_clipboard_access()`：只放行本机 `127.0.0.1` 页面 |

排查顺序：**包是不是旧的**（包内 `static/js` 与仓库逐文件 `cmp`）→ 拖放 → 剪贴板。
`app/` 与 `static/` 两边共用，桌面版功能缺失只可能来自壳的配置或 WebView2 的能力边界。

## 工作流落点：为什么不在安装目录

冻结后 `config.ROOT` 是 `<安装目录>\resources\backend\_internal`，如果 `WORKFLOW_DIR` 仍取
`ROOT/workflows`，用户导入的模板与 `.libapp` 解出来的工作流就写在安装目录里 ——
覆盖安装或卸载时一起消失，而同一批用户的画布、素材、日志因为在 `SIMPLE_HOME` 下安然无恙。
两批数据命运相反，只因为落在了两个目录。

现在（`app/workflow_seed.py`）：

| 目录 | 性质 | 升级时 |
|---|---|---|
| `<数据根>\workflows\_spec` `canvas` | 内置，随包分发 | 按内容指纹比对，包里有新版就**逐文件覆写**；目标独有的文件（如 `_spec/custom_params.json`）保留 |
| `<数据根>\workflows\imported` `custom` `ui` `comfyui` | 用户 | 只从旧安装目录往这里**补**缺失文件，从不删除、从不覆盖 |

指纹（`<数据根>\.workflow-seed.json`）取自包内文件的「相对路径 + 大小 + mtime」，
构建产物一变就刷新；每次启动只比一次指纹，命中就什么都不做。
数据根不可写时退回安装目录（能用优先于正确）。

源码运行（`python run.py`）完全不受影响：`WORKFLOW_DIR` 仍是仓库里的 `workflows/`。

## 更新

三条路，按「改了什么」选。

### 用户：设置 → 关于 → 更新

按钮是「前往下载页」：读数据目录的 `distribution.json`（经 `/api/dist` 下发），
用系统浏览器打开网盘分享页。用户在页面上对照自己的版本号，选更新的安装包手动
下载、运行。整包里既有壳也有冻结后端，所以业务代码、内置模板一起更新；画布、
素材、导入的应用在用户数据目录，升级不会动它们。

**这里刻意不自动判版本**：没有可达的查询源（Tauri updater 的地址编译期写死，
现在是占位符；GitHub 仓库没有 Release），而用户机器上的 `distribution.json` 只记录
「自己这一版」——拿它比大小只会永远说「已是最新」。与其撒谎或报「检查失败」，
不如直接把下载页交给人看。这条链路**不需要更新服务器**：不读 `latest.json`、
不要 `.sig`、不发注定失败的请求。换网盘只改那个 JSON，刷新设置页即生效。

### 只改了业务代码：换后端目录即可，不用重装

壳优先从 `<数据根>\backend\` 找后端。把新的冻结后端目录（`yunhai-canvas-backend.exe` +
`_internal\`）解到 `<数据根>\backend\`，下次启动就生效：

```powershell
.venv\Scripts\python.exe desktop\scripts\build_backend.py
Copy-Item -Recurse -Force desktop\src-tauri\resources\backend\* `
  "$env:LOCALAPPDATA\com.yunhai.canvas-lite\backend\"
```

不需要管理员、不碰安装目录、用户数据一个字节都不动。壳自身改了还是得重装。

### 所有人都要更新：发版

一键（构建 + 清单）：

```powershell
# 0. 密钥（一次性；私钥在用户目录，*不要* 进仓库）
npx tauri signer generate -w $env:USERPROFILE\.tauri\libtvs.key

# 1. 带 updater 产物构建 + latest.json + 门禁
python desktop/scripts/build_winexe.py --updater --notes "这一版改了什么"

# 2. 推到自己的服务器（按「先包后清单」的顺序传）
python scripts/publish_update.py `
  --host root@updates.example.com --dest /var/www/yunhai-canvas `
  --notes "这一版改了什么"
```

手工分步（排障用）：

```powershell
# 1. 冻结后端 + 自检
.venv\Scripts\python.exe desktop\scripts\build_backend.py
.venv\Scripts\python.exe desktop\scripts\build_backend.py --skip-build --check

# 2. 带 updater 产物构建（多出一个同名 .sig）
cd desktop
$env:TAURI_SIGNING_PRIVATE_KEY = "$env:USERPROFILE\.tauri\libtvs.key"
npx tauri build --config src-tauri\tauri.updater.conf.json

# 3. 生成清单（latest.json，与安装包同目录）
cd ..
.venv\Scripts\python.exe scripts\make_latest_json.py --notes "这一版改了什么"

# 4. 推到自己的服务器
.venv\Scripts\python.exe scripts\publish_update.py `
  --host root@updates.example.com --dest /var/www/yunhai-canvas `
  --notes "这一版改了什么"
```

CI 也能发版：推 `v*` tag 走 `.github/workflows/build-winexe.yml`，
构建 → 门禁 → GitHub Release 一条龙（签名 Secret 配置见该文件头注释）。

`latest.json` 是唯一真相：客户端拿它的 `version` 比大小，按 `platforms.windows-x86_64.url`
下载、用 `signature` 验签。`publish_update.py` 会自己保证顺序——**先传包，再原子替换清单**；
手动传的话务必照这个顺序，反过来会有一段时间让客户端下载到 404。

### 安装包发在哪：`<数据目录>/distribution.json`

0.2.3 起「最新安装包在哪下载」只有一份配置，网页版「设置 → 关于 → Windows 安装包」
直接读它，页面上不再出现第二个地址：

```json
{
  "windows": {
    "share_url": "https://pan.quark.cn/s/xxxxxxxx",
    "passcode": "<你的提取码>",
    "folder": "云海画布-分享版/windows安装包",
    "latest": {
      "version": "0.2.3",
      "file": "YunHaiCanvas_0.2.3_x64-setup.exe",
      "size": 50377163,
      "sha256": "7816fa31…"
    },
    "archive": [{"version": "0.2.2", "file": "YunHaiCanvas_0.2.2_x64-setup.exe", "size": 50379823}]
  }
}
```

- **位置**：网页版是仓库 `data/distribution.json`，桌面版是
  `%LOCALAPPDATA%\com.yunhai.canvas\data\distribution.json`。第一次打开「关于」时自动
  生成（`/api/dist?ensure_file=1`），之后只改这份文件，刷新页面即生效。
- **发新版两步**：把新的 `-setup.exe` 传进网盘那个目录 → 把 `latest` 三行（版本 / 文件名 / 大小）
  换掉。`sha256` 不填也能用，填了 `dist_check` 会真的去算。
- **核对**：`python scripts/dist_check.py --share` 会把配置、代码版本、本机产物、网盘目录
  四头对一遍，对不上退 1，可以直接挂在发版前。网盘那一段要本机有夸克 CLI（没有就跳过，
  不算失败）。
- 网盘链接不是 HTTP 静态站，**不能当 Tauri updater 的源**（那份 `latest.json` 要能直接取到
  且带签名）。网盘是给人手动下载的，自动更新仍走 `latest.json`。

### 更新源放在自己服务器上

只需要能放两个静态文件的地方，不需要任何后端。客户端读的地址写死在壳里：

```
tauri.conf.json → plugins.updater.endpoints[0]
        ↓ GET
https://updates.example.com/yunhai-canvas/latest.json
        ↓ version 比大小 → platforms.windows-x86_64.url
https://updates.example.com/yunhai-canvas/YunHaiCanvas_0.2.0_x64-setup.exe
        ↓ 下载后拿内置公钥验 signature
passive 静默安装
```

服务器侧：

1. 把 `desktop/deploy/nginx-updates.conf` 并进站点配置（改 `server_name` / `root` / 证书路径）
2. **必须 HTTPS**。Tauri 2 的更新器在发布版里拒绝 http endpoint，只在开发期放行；
   `release_check.py` 现在会因此直接判 fail
3. `latest.json` 要 `Cache-Control: no-store`，否则改完清单客户端还读旧版；
   安装包文件名带版本号，可以长缓存
4. 传上去之后 `publish_update.py` 会回读线上清单核对版本号，对不上就返回非 0

> 一个坑：`endpoints` 是**编译期**写进二进制的。地址定了就别再换；换托管商要走
> DNS / 反向代理把老地址转到新地址，否则已发出去的客户端永远只认旧地址。
> 当前设置页的「更新」已改成打开网盘下载页，`tauri.conf.json` 里的 updater 配置保留
> 但未启用；将来要启用静默自动更新，必须先定好地址再重打包，别再把占位地址发给用户。

`endpoints` 默认是占位地址，`release_check.py` 会 warn 提醒；
客户端在这种情况下点「检查更新」会如实报「检查失败」，不会假装已是最新。

## 数据根

`src/home.rs` 按顺序取第一个命中项：

1. 环境变量 `LIBTVS_HOME`（测试 / 临时指到某处跑一次）；
2. **指针文件** `%APPDATA%\com.yunhai.canvas\data-dir.txt` —— 安装向导里选的、
   或设置页改的就是它；
3. `backend.homeOverride`（编译期配置，调试用）；
4. 应用数据目录里**已经有画布** → 继续用它（`%LOCALAPPDATA%\com.yunhai.canvas`，≤0.2.4 的老位置）；
5. 默认根里**已经有画布** → 继续用它（0.2.6 起默认根是**安装目录下的一层**）：
   - release：`<主程序所在目录>\YunHaiCanvasData`，即 `%LOCALAPPDATA%\YunHaiCanvas\YunHaiCanvasData`
     这类「装在哪就在哪」的位置；
   - 该目录写不进去（装到 Program Files、或 exe 放在只读介质）→ `%USERPROFILE%\YunHaiCanvasData`；
   - debug：直接 `%USERPROFILE%\YunHaiCanvasData`（exe 在 `target\debug`，往那儿写数据纯属噪音）；
6. `home.reuseLegacy=true` 且找到旧数据根 → **直接复用旧数据根，零拷贝**；
7. 否则用默认根（同上）。

指针文件是纯文本、**UTF-16LE 带 BOM**，安装器（NSIS `FileWriteUTF16LE`）与壳
（`home.rs::write_pointer`）写同一种编码。两边混用 UTF-8 的后果很具体：重装时安装器会把
壳写的路径读成乱码，于是把用户的选择当成「没设置过」，静默回到默认位置。

### 安装时选数据目录（向导里一页，两个目录）

0.2.7 起第 5 页是自定义页「选择安装位置」，**安装目录和数据目录并排**，各自带「浏览」：

| 情况 | 页面上的初值 |
|---|---|
| 已有指针文件（0.2.4+ 装过 / 设置页改过） | 数据目录预填指针里的路径，副标题写「已沿用上次的数据位置」——直接下一步就是沿用原配置 |
| 无指针，但老位置已有画布（≤0.2.3 升上来） | 预填检测到的位置（先 `%USERPROFILE%\YunHaiCanvasData`，再 `%LOCALAPPDATA%\com.yunhai.canvas`） |
| 全新安装 | **`<安装目录>\YunHaiCanvasData`**；改安装目录时数据目录自动跟着走 |

静默安装不显示页面，`NSIS_HOOK_PREINSTALL` 用同一份解析逻辑（`TauriResolveDataDir`）
算出同样的值 —— 两条路径共用一个函数，才不会各走一套默认值。

> **为什么不弹窗**：0.2.5/0.2.6 是在点「安装」之后用 `nsDialogs::SelectFolderDialog`
> 问一次。用户把那一下读成错误提示（按了安装却冒出一个文件夹框），而且看不到安装目录。
> 现在两个路径在同一页，改哪个都看得见。

实现上有一处必须知道的事：**这一页是靠自定义模板做的**。
`desktop/src-tauri/nsis/installer.nsi` 是从 Tauri CLI 里提出来的原始 NSIS 模板
（handlebars 占位符原样保留），只把上游的 `!insertmacro MUI_PAGE_DIRECTORY` 换成
`Page custom TauriLocPageCreate TauriLocPageLeave`，并通过 `tauri.conf.json` 的
`bundle.windows.nsis.template` 接上。**升级 Tauri 时要重新提取模板并把这一块补回去**，
否则新模板的特性拿不到（提取方法：`cli.win32-x64-msvc.node` 里搜
`!insertmacro MUI_PAGE_DIRECTORY`，把前后连续的可打印文本整段取出来）。

页面本身（控件、联动、校验）都在 `installer-hooks.nsh` 里，模板里只有那一行。

为什么默认放进安装目录：安装器已经问过「装哪儿」，数据跟着放在同一棵树里，
移动、备份、找素材都只有一个答案；卸载器对 `$INSTDIR` 只做非递归 `RMDir`，所以
数据默认会被留下来，重装直接接上。只有用户勾了卸载器里的「删除应用数据」，
`NSIS_HOOK_PREUNINSTALL` 才会清掉 `$INSTDIR\YunHaiCanvasData`（用户把数据改到别处的，
卸载器不碰 —— 那份不在它的判断范围里）。

### 运行中改数据目录

设置 → 关于 → 「数据目录」行右边的**更改**（只有桌面版有；网页版由 `SIMPLE_HOME`
启动参数决定）。点了之后三步，顺序不能换：

1. 后端 `POST /api/home/relocate` **复制** `data/ assets/ workflows/`（跳过 `data/tmp`、
   `logs/`、`runtime/`；`library.db` 用 SQLite 在线备份，不拷主文件）；
2. 壳 `desktop_set_home` 写指针 — 只有复制成功才会走到这里；
3. 壳 `desktop_restart` 重启，新进程按新指针注入 `SIMPLE_HOME`。

**旧目录不删**，反悔就把指针改回去。反过来（先切指针后复制）一旦中途失败，用户下次打开
就是空目录，那种事故没法用日志补救。

为什么不复制：画布 JSON 只存相对路径，素材在 `assets/` 下，拷贝 JSON 必然裂图；全量复制
又可能几个 GB 且两份数据会各自演化。`reuseLegacy` 复用旧根的代价是桌面版与 `python run.py`
共用一份数据 —— 对「从旧用法迁过来」恰恰是想要的；不想要就把 `reuseLegacy` 关掉，或把
`homeOverride` 指向别处。

## 窗口尺寸记忆与「应用窗口大小」

壳里有两份窗口相关的记录，**优先级不同**，别混：

| 文件 | 谁写 | 内容 | 何时生效 |
|---|---|---|---|
| `window-prefs.json` | 设置 → 外观 → 应用窗口大小（`desktop_window_size`） | 用户显式选的档位 `{width, height, ratio}` | **开窗时优先**；有它就忽略上次拖出来的尺寸 |
| `window-state.json` | 关窗前自动（`window_state::save`） | `outer_size / outer_position / maximized` | 没有 prefs 时才还原 |

开窗顺序：`window-prefs.json` → `window-state.json` → `fit_to_monitor()`。
没选过档位时首窗是 1280×800（12×7.5 逻辑英寸）；1440×900 在 1080p 上占掉 94% 高，
一打开就贴边，用户第一反应是「太大了」，所以压到 1280×800。

选过的档位压过上次拖拽，是因为反过来会被当成「设置没保存」：用户点了「紧凑
1280×720」，下次打开却还是上次拖大的窗口。手动拖只影响本次。

两者都做屏幕收敛（`window_size::clamp`，留 6% 宽 / 10% 高），口径只有一处：
设置里选 1280×720 与默认开窗走同一套余量，不会出现「设置写了 1280×720、
实际开出来是别的数」这种对不上。大于屏幕时收缩并居中，`target*` 仍记原始档位，
设置页据此回显选中态，同时把「实际尺寸」写进提示。

还原 `window-state.json` 时校验矩形与某个显示器至少重叠 120×120，不满足就居中——
防止拔掉副屏后窗口跑到看不见的地方。

## 配置与环境变量

端口/地址/超时只写在 `desktop.config.json`（编译期嵌入），**禁止**写进 `app/*.py` 或 `static/js/*`。

| 键 / 变量 | 作用 |
|---|---|
| `backend.port` | 期望端口，默认 3200 |
| `backend.autoStart` | 关掉后只等现成后端，不自己拉（调试用） |
| `backend.homeOverride` | 填绝对路径就用它当数据根 |
| `home.reuseLegacy` | 首次启动是否复用旧数据根，默认 `true` |
| `home.legacyCandidates` | 额外旧数据根候选，支持 `~` 与 `%VAR%` |
| `LIBTVS_BACKEND_PORT` / `_HOST` | 运行时覆盖探测地址 |
| `LIBTVS_BACKEND_URL` | 覆盖整条地址（含 scheme） |
| `LIBTVS_BACKEND_EXE` | 指定后端可执行文件，跳过自动解析 |
| `LIBTVS_LEGACY_HOME` | 直接指定旧数据根 |
| `LIBTVS_DESKTOP_SELFTEST=1` | debug 构建：画布页加载完自动跑一次 `revealPath`，验证整条 IPC 链路 |

## 页面怎么用原生能力

壳通过 `initialization_script` 把 `bridge/desktop-bridge.js` 注入**每个页面**（含导航后的画布页），
所以 `static/` 里不需要加任何 `<script>`；浏览器里没有 `__TAURI_INTERNALS__`，脚本直接 return，
`window.__TINGYIN_CANVAS_DESKTOP__` 保持 undefined，页面走原有分支。

```js
if (window.__TINGYIN_CANVAS_DESKTOP__) {
  const info = await window.__TINGYIN_CANVAS_DESKTOP__.info();   // { backendUrl, dataRoot, ... }
  await window.__TINGYIN_CANVAS_DESKTOP__.revealPath(info.dataRoot);
} else {
  // 浏览器：退回下载 / <input type=file> / window.open
}
```

| 方法 | 说明 | 浏览器降级 |
|---|---|---|
| `info()` | 版本、后端地址、数据根、数据根来源 | 不调用 |
| `ping(phase)` | 自检，壳日志会打一行 | 不调用 |
| `revealPath(path)` | 资源管理器定位，**路径必须在白名单根内** | 无，展示路径文本 |
| `pickFiles(opts)` | 原生选文件/选目录，返回绝对路径数组 | `<input type=file>` |
| `saveTextAs(opts)` | 原生另存为，返回写入路径或 null | Blob + `<a download>` |
| `openExternal(url)` | 系统浏览器打开 http/https | `window.open` |
| `checkUpdate()` | 查有没有新版本，返回 `{available,current,version,notes}` | 不调用（设置里「更新」整块隐藏） |
| `installUpdate(cb)` | 下载并安装，`cb` 收 `desktop://update-progress` | 不调用 |

完整参数、scopes、降级策略见 `capabilities.json`（能力契约表）。

**远程源必须显式授权**：窗口加载的是 `http://127.0.0.1:<port>`，Tauri 2 判为 remote 来源，
不在 `capabilities/canvas-remote.json` 的 `remote.urls` 里登记，连 `desktop_info` 都会被拒。
壳的命令因此做成内联插件 `desktop`（见 `build.rs`），用标准 `desktop:default` 权限授权。

## 开发

```powershell
cd desktop
npx tauri dev                                   # 前端改动 + 壳一起跑
# 或只要壳（更快）：
cargo run --manifest-path src-tauri\Cargo.toml
# 编译检查：
cargo check --manifest-path src-tauri\Cargo.toml
```

现在**不需要**先手动 `python run.py` —— 壳会自己拉。只有想复用自己的后端实例时才先起它。
改代码前先关掉窗口：exe 被占用时 cargo 无法覆盖。

开发版首次启动会自动复用工程根的 `data/`，所以画布列表里就是你现在那几张。
如果看到「全部画布 0」，说明 `data/canvases` 里没有 JSON（或 `reuseLegacy` 被关）——
用 `homeOverride` 指到具体目录，或界面里的「从旧工作导入」。

## 新增一个原生能力：三件套

按规划 §5.2，任何新能力只允许这样加：

| 步骤 | 文件 | 说明 |
|---|---|---|
| 1 | `src-tauri/src/commands.rs` | `#[tauri::command]` 实现；涉及路径的先过 `path_policy` |
| 2 | `src-tauri/build.rs` 的 `commands([...])` | 登记命令名，否则 ACL 里没有对应权限 |
| 3 | `src-tauri/capabilities/canvas-remote.json` | 远程源要用就得在这里授权（`desktop:default` 已覆盖全部命令） |
| 4 | `bridge/desktop-bridge.js` | 前端封装 + **无壳时降级** |
| 5 | `capabilities.json` | 登记 `tauriCommand / scopes / webFallback` |

判定标准：新增能力**只加文件、改一处注册**，不碰 `app/` 与画布逻辑。

## 图标

```powershell
.venv\Scripts\python.exe desktop\scripts\make_icons.py
```

## 打安装包（M3）

一键（推荐）：

```powershell
python desktop/scripts/build_winexe.py                    # 常规 NSIS 安装包 + 门禁
python desktop/scripts/build_winexe.py --updater --notes "这一版改了什么"
python desktop/scripts/build_winexe.py --skip-backend     # 后端没改时省 1-2 分钟
python desktop/scripts/build_winexe.py --check-only       # 只跑发布门禁
```

它把下面的手工链路串起来：第三方声明 → 冻结后端（带自检）→ `tauri build` →
`release_check`。`--updater` 需要 minisign 私钥（默认 `%USERPROFILE%\.tauri\libtvs.key`，
可用 `TAURI_SIGNING_PRIVATE_KEY` 覆盖），缺了在编译前就报错，不产假更新包。

手工分步（等价于一键脚本内部做的事，排障时用）：

```powershell
# 0-A. 第三方组件声明（依赖变了就重跑；缺了发布门禁会 fail）
.venv\Scripts\python.exe scripts\third_party_notices.py

# 0-B. 运行库安装包（一次性；已在仓库里就别重复下，24.4 MB）
#      必须用官方的，签名是 Microsoft Corporation / 14.44.x
curl -L -o desktop\src-tauri\resources\redist\vc_redist.x64.exe https://aka.ms/vs/17/release/vc_redist.x64.exe

# 1. 冻结后端（PyInstaller onedir → src-tauri/resources/backend，约 50 MB）
.venv\Scripts\python.exe desktop\scripts\build_backend.py

# 2. 自检：冻结后端能不能独立起服务（会用临时 SIMPLE_HOME，跑完删除）
.venv\Scripts\python.exe desktop\scripts\build_backend.py --skip-build --check

# 3. 打 NSIS 安装包（Release 编译 + 打包，首次约 15-25 分钟）
cd desktop
npx tauri build
```

要发**自动更新**的话，第 3 步换成带 updater 配置的构建（多出 `-setup.exe.sig`）：

```powershell
$env:TAURI_SIGNING_PRIVATE_KEY = "$env:USERPROFILE\.tauri\libtvs.key"
npx tauri build --config src-tauri\tauri.updater.conf.json
```

`createUpdaterArtifacts` 单独放在 `tauri.updater.conf.json` 里，是因为它强制要求签名私钥：
写进主配置会让每个没配密钥的人都编不出来。日常构建、内部测试包用上面不带 `--config` 的版本。

产物：`desktop/src-tauri/target/release/bundle/nsis/YunHaiCanvas_<版本>_x64-setup.exe`（约 46 MiB）；
带 updater 时另有 `YunHaiCanvas_<版本>_x64-setup.exe.sig`。Tauri 2 的 NSIS 更新包就是
`-setup.exe` 本身（安装器支持 `/S` 静默），只有 `createUpdaterArtifacts: "v1Compatible"`
才会另出 `.nsis.zip`。

| 项 | 值 |
|---|---|
| 后端体积 | 51 MB（onedir，含 static 3.1 MB + `workflows/{_spec,canvas}` + Python 运行时） |
| 安装包 | 46.5 MiB（后端 51 MB + `vc_redist` 24.4 MB + WebView2 bootstrapper） |
| 打包方式 | onedir：冷启 1 秒级；onefile 每次启动解压几十 MB，还会提高杀软误报率 |
| 安装位置 | `%LOCALAPPDATA%\YunHaiCanvas`（NSIS `currentUser`，不需要管理员） |
| 数据位置 | `<安装目录>\YunHaiCanvasData`（全新安装的默认值，安装时可改；升级沿用 `data-dir.txt` 里的原路径） |
| 资源落地 | `<安装目录>\resources\backend\yunhai-canvas-backend.exe` + `_internal\`、`<安装目录>\resources\redist\`、`<安装目录>\resources\legal\` |
| 目标机前置 | 有 WebView2（Win11 自带；缺了由安装器联网装）、有 VC++ 2015-2022（缺了由安装器静默装） |

### `workflows/` 里哪些随包、哪些不随包

| 目录 | 性质 | 随包 | 入库 |
|---|---|---|---|
| `_spec/` | 契约数据：变量表、节点表、能力画像、`builtin_apps.json` 清单 | 是 | 是 |
| `canvas/` | **产品内置模板**（14 个工作流 + 同名契约），应用库就是它们 | 是 | 是 |
| `imported/` | 用户导入的模板（也是 e2e 夹具落点） | 否 | 否 |
| `custom/` `ui/` `comfyui/` `_backup/` | 本机私有模板、原始导出、抓包 | 否 | 否 |

这条界线踩过一次坑：曾把打包清单收窄成「只带 `_spec`」，`canvas/` 被一起砍掉，
而 `workflow_builtin` 对缺席模板的处理是「跳过并记 diag」——**装完不报错，只是
应用库空了**。现在 `scripts/release_check.py` 有一项「内置应用」，把
「清单条目 → 模板文件 → 契约文件 → 冻结包里也在」四层串起来查，缺一条就是 fail。
14 条内置应用约占 328 KB，后端 50 → 51 MB。

反方向也踩过：早先整目录 `--add-data`，安装包里混进了测试夹具（`apps-e2e`、
`c100-guide`）和社区来源的模板（`Krea2-高清生图`），既泄露内部用例，又替来路
不明的 JSON 承担分发责任。所以 `imported/` 无论什么时候都不该进包。

`scripts/` 同理，只收 `listening_bridge.py`：它是 `app/mcp_server.py` 运行时要
`import` 的工具表（`bridge()` 里把 `ROOT/scripts` 塞进 `sys.path`），剩下二十来个
是构建与审计脚本，发给用户既没用，也等于把内部检查规则一起公开。改完实测冻结版
`POST /api/mcp` 的 `tools/list` 返回 7 个工具，桥正常。

### 第三方许可清单

`<安装目录>\resources\legal\THIRD-PARTY-LICENSES.txt`（约 394 KB）由
`scripts/third_party_notices.py` 从构建环境生成：246 个 Rust crate、38 个 Python 包、
5 个随包可执行文件（WebView2 引导器 / VC++ 运行库 / NSIS / PyInstaller bootloader / CPython），
许可全文按条款去重后 55 组，版权行随组列出。依赖变了要重跑，`release_check.py` 会比对内容，
过期或缺失都算 fail。Rust 侧只列本机 registry 已解包的 crate —— `Cargo.lock` 里其余条目
属于 android / wasm / macOS 目标，没进 Windows 产物。

### 安装前置：两个运行库

| 缺什么 | 谁装 | 机制 |
|---|---|---|
| WebView2 Runtime | 安装器 | `tauri.conf.json` 的 `webviewInstallMode: embedBootstrapper` —— 打包时把 ~1.8 MB 引导器嵌进安装包，目标机缺了才静默下载安装。默认的 `downloadBootstrapper` 是**安装时**才去下引导器，断网机器直接失败，所以换掉 |
| VC++ 2015-2022 | 安装器 | `src-tauri/installer-hooks.nsh`：`$SYSDIR\vcruntime140.dll` 不存在才跑 `resources\redist\vc_redist.x64.exe /install /quiet /norestart`，已装的一律跳过 |

`installer-hooks.nsh` 存成 **UTF-8 with BOM**，`DetailPrint` 的内容仍保持 ASCII：
NSIS 靠 BOM 判定脚本是 Unicode，没有 BOM 时非 ASCII 字节按 ACP（本机 GBK）解码 ——
中文快捷方式名会变成乱码；日志文字保持 ASCII 则任何编码下都不会出现乱码。
两条都用探针安装器实测过（2026-11-22）。

### 桌面与开始菜单快捷方式（2026-11-22）

Tauri 的 NSIS 模板**默认不建桌面快捷方式**：

- 桌面图标被做成完成页上一个**默认不勾选**的复选框（`MUI_FINISHPAGE_SHOWREADME` →
  `CreateOrUpdateDesktopShortcut`）；
- 安装段里只在 passive / silent 模式才自动调用它；
- 该函数开头 `$UpdateMode = 1` 就 `Return` —— **覆盖安装必然没有桌面图标**。

所以在 `NSIS_HOOK_POSTINSTALL` 里幂等补一次：`$DESKTOP` 与 `$SMPROGRAMS` 下的
`云海画布.lnk`，只在缺失时创建（模板已建的 `YunHaiCanvas.lnk` 也算存在，避免两个图标；
用户主动删掉的不复活），主程序 exe 不在时不建指向空气的图标。

### 打不出去时的两个已知坑

**① 剥离 `VCRUNTIME140*.dll`**（`build_backend.py` 里的 `STRIP_BINARIES`）

某些机器上的安全策略会拒绝把这两个名字的文件写进 `target/release/resources`
（`CopyFileW` 返回 `ERROR_ACCESS_DENIED`），直接卡死 tauri-build 的资源复制。
实测同一文件写 `%TEMP%` 正常、写目标目录被拒。剥离后冻结 exe 从 System32 加载同名 DLL，
自检通过；代价是目标机需要 VC++ 2015-2022 运行时（M3.5 用 NSIS 附带 `vc_redist` 解决）。

**② 预置 NSIS 工具集**（网络受限时）

`npx tauri build` 会去 GitHub 下 `nsis-3.13.zip` 和 `nsis_tauri_utils.dll`，
国内经常 TLS 中断（`peer closed connection without sending TLS close_notify`）。
两个文件都能用镜像下到，**必须放到 bundler 认的位置**（源码 `tauri-bundler/src/bundle/windows/nsis/mod.rs` 为准）：

```
%LOCALAPPDATA%\tauri\NSIS\                    ← 注意是 NSIS 大写目录，不是 nsis-3.13
    makensis.exe  Bin\  Stubs\  Include\  Plugins\ ...
    Plugins\x86-unicode\additional\nsis_tauri_utils.dll
```

校验条件（任一不满足就会重新下载）：
- 存在 `makensis.exe`、`Stubs\lzma-x86-unicode`、`Include\MUI2.nsh` 等 13 个必需文件；
- `NSIS.exe` 的 SHA1 = `6D45D4E8CCF18FE1FDAC9164058F356102A2ECF2`；
- 插件在 `Plugins\x86-unicode\additional\`（**不是** `Plugins\x86-unicode\`）。

下载（镜像可用 `https://gh-proxy.com/` 前缀）：
- `.../binary-releases/releases/download/nsis-3.13/nsis-3.13.zip`（zip 内含一层 `nsis-3.13/`，解压时要剥掉）
- `.../nsis-tauri-utils/releases/download/nsis_tauri_utils-v0.5.3/nsis_tauri_utils.dll`

### 装完没有主程序 exe：360 隔离（2026-11-22 实测）

0.2.2 安装完成后 `C:\YunHaiCanvas` 里只剩 `resources\` 与 `uninstall.exe`，主程序 exe 不见了。
`C:\$360Section` 里躺着四份**恰好 15,705,088 字节**的 `.q3q`（12:16 / 12:17 / 12:27 / 12:29），
与该 exe 的字节数完全一致 —— 360 安全卫士把它当木马隔离了。换到
`%LOCALAPPDATA%\Programs\YunHaiCanvas` 同样被隔离，**不是安装路径的问题**，是这份未签名的
新二进制还没进 360 的云白名单（上一版 0.2.1 的 exe 活得好好的，因为已在白名单里）。

处理：360 → 木马查杀 → 恢复区 → 勾选 `yunhai-canvas-desktop.exe` → 恢复并添加信任；
或 360 → 设置 → 安全防护中心 → 信任列表 → 添加目录 `C:\YunHaiCanvas`。改完再装一次。
对外正式包必须签名（M3.5 §11.1），否则每个新版本都会被拦一遍。

### 装完桌面上没有图标：360 的「桌面图标保护」（2026-11-22 实测）

安装器的 `NSIS_HOOK_POSTINSTALL` 会建 `云海画布.lnk`，逻辑本身没问题（0.2.3 起就在），但这台装了
360 的机器上**静默安装完两个位置都没有**。分开验过：

| 检查 | 结果 |
|---|---|
| 安装目录下的探针 `tyc-probe.lnk`（同一次安装、同一个 `CreateShortcut`） | 建成了 |
| `$INSTDIR` / `$DESKTOP` / `$SMPROGRAMS` 解析 | 全部正确（写进 `tyc-install-debug.txt`） |
| 桌面 / 开始菜单的 `云海画布.lnk` | 都没有 |

`CreateShortcut` 失败不返回错误，所以安装器 rc 仍是 0。结论是 360 在拦「程序往桌面放图标」，
不是脚本或路径问题。

兜底在壳里：`src/shortcut.rs` 在启动时（独立线程）用 `IShellLink` + `IPersistFile` 补建一次。
**实测有效** —— 用户主动双击启动的进程，360 会放行：装完桌面仍无图标，启动一次程序后桌面与
开始菜单都出现了 `云海画布.lnk`。同一个 exe 只试一次（标记
`%APPDATA%\com.yunhai.canvas\shortcut-tried.txt`），用户手动删掉的图标不会被重新长出来；
失败也写标记，免得每次启动都去碰安全软件的确认框。

给用户的话术：**装完先双击一次程序，图标自己会出来**；在这台机器上还卡着，就去 360 的
「桌面图标保护 / 主界面防护」里放行本程序，或手动发送快捷方式到桌面。

**不打包 ffmpeg**：含 libx264 的构建是 GPL，会把整个分发拖进 GPL 约束。沿用现有的外部路径模式
（`SIMPLE_COMCO_*` 那一套），首次出片时由用户指定。

**冻结版的已知限制**：MCP 相关路由会用 `<ROOT>\scripts\listening_bridge.py` 起**子进程**，
冻结环境里没有独立 python 解释器，所以 MCP 桥在安装版里暂时不可用。修法是让同一个 exe 带
`--mcp-bridge` 参数自调用（M3.5 或 M4 再做）。

### 装完怎么验

```powershell
# 静默装到独立目录（/D= 必须是最后一个参数且不加引号）
& "…\bundle\nsis\YunHaiCanvas_0.2.0_x64-setup.exe" /S /D=C:\Temp\libtvs-test
# 起起来，确认窗口里是画布列表而不是白屏；日志在 %LOCALAPPDATA%\com.yunhai.canvas-lite\logs
```

装完（或在任何一台用户机器上）第一件事是体检，别猜：

```powershell
& "C:\Temp\libtvs-test\resources\backend\yunhai-canvas-backend.exe" --check
```

它一次说清：内置解释器、依赖是否完整、数据根在哪、端口谁占着、ComfyUI 通不通
（通的话顺带报 GPU 与显存）、工作流缺哪些节点、云端渠道有没有配。
`--json` 给机器读，`--quick` 跳过节点表核对。

验收过的三条：窗口标题「云海 · 画布」、后端日志显示静态资源来自
`<安装目录>\resources\backend\_internal\static`、关窗后 `yunhai-canvas-desktop.exe` 与
`yunhai-canvas-backend.exe` 同时消失（Job Object）。

⚠️ **不要对着「本来就有别的文件」的安装目录跑自带卸载器**：Tauri 的 NSIS 卸载会
`RMDir /r $INSTDIR`，会把同一目录下不属于本应用的文件一起删掉。

## 排错

| 现象 | 原因 / 处理 |
|---|---|
| 窗口停在「正在启动本机服务」 | 后端没起来；看 `<数据根>\logs\desktop-backend.log` |
| 画布列表是空的 | `data/canvases` 没有 JSON；看日志里「数据根: …（来源 …）」是哪一种 |
| 页面 421 | 加载地址被改成非回环来源，改回 `127.0.0.1` |
| 页面能开但 `__TINGYIN_CANVAS_DESKTOP__` 是 undefined | bridge 没注入（窗口不是代码创建的）或远程源未在 `canvas-remote.json` 授权 |
| `reveal_path` 报「路径不在允许范围内」 | 路径不在数据根/配置目录/工程根下面；这是设计行为 |
| 双击图标没反应 | 已有实例在跑（单实例），到任务栏找窗口 |
| 关窗后还有 python 在跑 | 那是你自己另起的后端（壳只杀自己拉起的），用 `--kill` 或任务管理器结束 |
| 窗口位置跑到屏幕外 | 删掉 `%APPDATA%\com.yunhai.canvas-lite\window-state.json`，下次会居中 |
| 编译报找不到 tauri.conf.json | 必须在 `desktop/src-tauri/` 下执行 cargo |
