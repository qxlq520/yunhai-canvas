# 发布

打包 Windows 安装包、CI 自动打包、发布门禁。

---

## 发布前

### Windows 安装包（一键）

```powershell
python desktop/scripts/build_winexe.py                 # 常规 NSIS 安装包
python desktop/scripts/build_winexe.py --updater --notes "这一版改了什么"
python desktop/scripts/build_winexe.py --check-only    # 只跑发布门禁不构建
```

它把发布链路串成一条命令：第三方声明 → 冻结后端（PyInstaller，带自检）→
`npx tauri build`（NSIS）→ `release_check` 门禁。`--updater` 额外产出
`.sig` 签名与 `latest.json` 更新清单（需要 minisign 私钥，见 `desktop/README.md`）。
依赖没变时加 `--skip-notices` 可以省时间。

> **`--skip-backend` 只给「一行 Rust 改动」用。** 它直接复用
> `desktop/src-tauri/resources/backend/` 里**上一份**冻结产物，`app/` 与 `static/`
> 的改动一条都不会进包 —— 装完还是旧界面、旧接口，而版本号已经是新的。
> 判断方法只有一个：`resources/backend/yunhai-canvas-backend.exe` 的 mtime
> **必须晚于**最后一次改 `app/` 或 `static/` 的提交时间。别用安装包时间戳判断，
> NSIS 每打一次都是新的。

### 版本号五处一起改

只升一处的话，`release_check` 会红，安装包的「关于」页还会显示旧号：

```
app/__init__.py                                     __version__ = "x.y.z"
desktop/src-tauri/tauri.conf.json                   "version": "x.y.z"
desktop/src-tauri/Cargo.toml                        version = "x.y.z"
desktop/src-tauri/Cargo.lock                        自身包（yunhai-canvas-desktop）的 version
desktop/src-tauri/resources/legal/THIRD-PARTY-LICENSES.txt   适用版本：x.y.z
```

### 发完包必须做的一步

`build_winexe.py` 只产出安装包，**不会**更新下载清单：

```powershell
python scripts/dist_check.py --write --upload
```

它写仓库里的 `data/distribution.json`（latest + 归档 + sha256 + 大小），把安装包复制到
发布目录（`--share-dir` 记忆在 `data/publish.json`），再上传网盘。

**桌面版读的是另一份**：`<桌面数据根>\data\distribution.json`。两套不是同一个文件，
改完要同步，否则设置页的「前往下载页」还指向旧版本：

```powershell
$dst = "$env:LOCALAPPDATA\YunHaiCanvas\YunHaiCanvasData\data\distribution.json"
Copy-Item data\distribution.json $dst -Force
```

---

### 自动打包（CI）

推 `v*` tag（或手动 workflow_dispatch）触发 `.github/workflows/build-winexe.yml`：
开源合规（release 档）→ 冻结后端 → Tauri 构建 → 发布门禁 → 上传 artifact /
GitHub Release。仓库 Secrets 配 `TAURI_SIGNING_PRIVATE_KEY`（+
`TAURI_SIGNING_PRIVATE_KEY_PASSWORD`）后自动更新包生效；Vars 配
`UPDATES_BASE_URL` 后 CI 顺带产出 `latest.json`。

### 发布门禁

一条命令替代四处翻：

```bash
python scripts/release_check.py          # 版本号 / 声明 / 内置应用 / 自动更新 / 硬编码 / 合规 / 后端 / 安装包
python scripts/release_check.py --full    # 额外起一次冻结后端自检
python scripts/release_check.py --json    # CI 用
```

退出码 0 可发，1 有阻断项，2 只有提醒（例如「安装包还没签名」—— 内部测试包可以先发，
对外下载前必须处理）。它内部串的就是 `hardcode_audit.py` 与 `open_source_check.py --tier release`，
不会另立一套标准。

发布集里的四份声明，缺一不可：

| 文件 | 说明 |
| --- | --- |
| `LICENSE` | Apache-2.0 全文（`examples/` 是 MIT，见 `LICENSING.md`） |
| `NOTICE` | 版权与第三方组件归属 |
| `LICENSING.md` | 哪一部分适用哪份许可、为什么这么分 |
| `PRIVACY.md` | 数据存在哪、什么时候联网、密钥怎么存、怎么彻底删除 |

---

## 发一个包：从改完代码到能下载

按顺序走，跳步就会出「装了新版还是旧行为」这类问题。

1. **`python -m unittest tests.test_core`、`python tests/test_e2e.py`** 全绿
2. **`python scripts/open_source_check.py`** P0 / P1 均为 0；
   改过 `static/` 再跑 **`cache_bust_check.py`**
3. **版本号五处同步**（见上）
4. **`python desktop/scripts/build_winexe.py`**（`app/` 或 `static/` 改过就**不许** `--skip-backend`）
5. **包内核对**：冻结前端在 `desktop/src-tauri/resources/backend/_internal/static/`，
   壳在 `desktop/src-tauri/target/release/*.exe`，各 `grep` 一个本版才有的字符串
6. **`python scripts/dist_check.py --write --upload`**：写 `data/distribution.json`、
   复制到发布目录、上传网盘
7. **同步桌面数据目录那份 `distribution.json`**（见上，两套不是同一个文件）
8. **确认 `tauri.conf.json` 的 diff 只有 version 一行** —— `identifier` / `productName`
   一改，升级就变成另装一套，用户的画布「消失」了
9. 提交到 `dev`，别直接推 `master`

