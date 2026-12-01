# -*- coding: utf-8 -*-
"""云海 配置：路径、端口、媒体类型、ComfyUI / 外部厂商。

范围：画布 + 画布管理 + 手动维护的资产库 + 统一生成通道（本地 ComfyUI 与
「模型接入」登记的厂商）。资产库仍然只有一张本地 SQLite 索引，只有用户显式
「保存到我的资产」时才写一行；生成产物**不会**自动入库，见 AGENTS 第 5 节。

所有配置都有默认值，可用 .env 或环境变量覆盖（前缀统一 SIMPLE_）：

  SIMPLE_HOME=<目录>            数据根：data/assets/logs 都在它下面（建议放仓库外）
  SIMPLE_PORT=3200
  SIMPLE_HOST=127.0.0.1
  SIMPLE_COMFY_URL=http://127.0.0.1:8188
  SIMPLE_LEGACY_ASSET_ROOTS=<路径>  只读历史素材根，多个用系统路径分隔符
  SIMPLE_COMFY_INPUT_DIR / _OUTPUT_DIR / SIMPLE_COMFY_ROOT   离线读盘目录
  SIMPLE_DB_PATH=<文件>         资产库索引（默认 data/library.db）

路径分隔符不写死 `;`：Windows 是 `;`，Linux/macOS 是 `:`，两种写法都接受
（见 ``app/sysenv.split_paths``）。
"""
from __future__ import annotations

import os
from pathlib import Path

from . import sysenv, workflow_seed

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "static"


def _load_dotenv(env_file: Path) -> None:
    """把一份 .env 灌进 os.environ：已经有值的键不覆盖。

    「不覆盖」是有意的：同一台机器上可能既有仓库根的 .env、又有数据根的 .env，
    还有真的环境变量。先读到的赢，命令行/系统环境变量永远赢。
    """
    if not env_file.is_file():
        return
    try:
        text = env_file.read_text(encoding="utf-8-sig")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


# 必须在下面所有路径常量**之前**加载：.env 里写的就是 SIMPLE_* 路径，
# 晚于读取就等于没配。
_load_dotenv(ROOT / ".env")


def env(name: str, default: str = "") -> str:
    """读 SIMPLE_<name>；空字符串按未设置处理。"""
    return (os.getenv(f"SIMPLE_{name}") or default).strip()


# ---------------------------------------------------------------------------
# 数据根与源码分离
# ---------------------------------------------------------------------------
# SIMPLE_HOME 是「一个变量搬走全部运行数据」的开关：
#   Windows:     setx SIMPLE_HOME "%LOCALAPPDATA%\yunhai-canvas"
#   macOS/Linux: export SIMPLE_HOME="$HOME/.local/share/yunhai-canvas"
# 未设置时保持老行为（仓库内 data/、assets/、logs/），保证 clone 即用。
_HOME_ENV = env("HOME")
HOME_ROOT = Path(_HOME_ENV).expanduser().resolve() if _HOME_ENV else ROOT

# 数据根的第二份 .env：安装版里 ROOT 是 `_internal`（可能装在 Program Files，
# 只读、而且升级会被整个换掉），用户没有地方放自己的模型映射与端口配置。
# 这里再读一份 `<SIMPLE_HOME>/.env`：后读、不覆盖，所以仓库根那份仍然优先；
# 桌面版把 SIMPLE_HOME 指到用户数据目录，这份就是「升级冲不掉」的配置文件。
_home_env = HOME_ROOT / ".env"
if _home_env != ROOT / ".env":
    _load_dotenv(_home_env)


def env_file() -> Path:
    """用户该改哪份 .env：数据根那份（不存在时给它的预期路径，便于报错里直说）。"""
    return _home_env

DATA_DIR = Path(env("DATA_DIR") or (HOME_ROOT / "data"))
CANVAS_DIR = Path(env("CANVAS_DIR") or (DATA_DIR / "canvases"))
BACKUP_DIR = CANVAS_DIR / "_backups"
VERSION_DIR = CANVAS_DIR / "_versions"
IMPORT_DIR = DATA_DIR / "imports"
IMPORT_UPLOAD_DIR = IMPORT_DIR / "_uploads"
# 生成任务与跑片快照：任务文件要能重启后收尾，快照是「吃进 ComfyUI 的那一份」
TASK_DIR = DATA_DIR / "tasks"
SNAPSHOT_DIR = Path(env("SNAPSHOT_DIR") or (DATA_DIR / "snapshots"))
# 工作流模板与契约（随仓库分发：workflows/canvas/*.json + *.config.json）
# 打包后 ROOT 是安装目录里的 _internal，用户导入的模板写在那儿会被覆盖安装清掉，
# 所以冻结版改落到数据根；内置部分由 workflow_seed 从包内逐文件补齐。
WORKFLOW_DIR = Path(env("WORKFLOW_DIR")
                    or workflow_seed.resolve(ROOT, HOME_ROOT, workflow_seed.frozen()))
ASSET_DIR = Path(env("ASSET_DIR") or (HOME_ROOT / "assets"))
INPUT_DIR = ASSET_DIR / "input"
OUTPUT_DIR = ASSET_DIR / "output"
# 运行日志（后台启动器/重启脚本写这里；不属于源码）
LOG_DIR = Path(env("LOG_DIR") or (HOME_ROOT / "logs"))
# 预览图默认跟 data 走；迁库时用 SIMPLE_PREVIEW_DIR 指过去
PREVIEW_DIR = Path(env("PREVIEW_DIR") or (DATA_DIR / "previews"))
# 资产库索引（SQLite）：只是索引，文件仍是唯一真相；删库不会删文件
DB_PATH = Path(env("DB_PATH") or (DATA_DIR / "library.db"))
# 「保存到我的资产」时，库外文件复制到这里：ComfyUI 输出目录随时会被清理，
# 只存指针等于没存。放在 output/ 下面，才能按 /assets/output/... 正常访问。
LIBRARY_DIR = OUTPUT_DIR / "_library"
# 只读历史素材根：老画布引用的文件可能不在 assets/ 里（多个用平台路径分隔符）
LEGACY_ASSET_ROOTS = sysenv.split_paths(env("LEGACY_ASSET_ROOTS"))

PORT = int(env("PORT", "3200"))
HOST = env("HOST", "127.0.0.1")

# 默认只接受回环访问：请求的 Host 头必须是本机名，否则 421（防 DNS rebinding）。
# 真要给局域网/公网提供服务，先自己加鉴权，再设 SIMPLE_ALLOW_REMOTE=1 关掉这道闸。
ALLOW_REMOTE = env("ALLOW_REMOTE", "0").strip().lower() in {"1", "true", "yes", "on"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}

# 浏览器只在「页面与接口不同源」时才需要 CORS；本地默认只放行本机两个回环地址，
# 不要用 *（任意网页都能跨域读写画布与素材）。
ALLOW_ORIGINS = [item.strip() for item in env(
    "ALLOW_ORIGINS",
    f"http://127.0.0.1:{PORT},http://localhost:{PORT}",
).split(",") if item.strip()]

# 生成通道默认开启；SIMPLE_GENERATION_ENABLED=0 可退回「只看画布」的只读形态
EDITION = "simple"
GENERATION_ENABLED = env("GENERATION_ENABLED", "1").lower() not in {"0", "false", "off", "no"}

# 本地 ComfyUI：生成任务的执行端（不可达时任务直接失败，不阻塞其他接口）
COMFY_URL = env("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
# 依赖检查用的模型搜索根：多个用系统路径分隔符（见 sysenv.split_paths）。
# 留空时只自动探测 COMFY_ROOT/models；跨盘符/外接硬盘的模型目录在这里列全，
# 导入时同名文件才算「别处已有」，不会误报缺失、也不会重复下载。
COMFY_MODEL_DIRS = sysenv.split_paths(env("COMFY_MODEL_DIRS"))
# 模型下载：来源域名 / 扩展名白名单在 workflows/_spec/dependency_layout.json，
# 这里只做「本机追加」——内网自建镜像、公司网盘之类的额外来源，不在代码里写死公网地址。
COMFY_MODEL_HOSTS = [item.strip().lower().lstrip(".")
                     for item in (env("COMFY_MODEL_HOSTS", "") or "").split(",")
                     if item.strip()]
# 拉不动时换的镜像根地址（如 https://hf-mirror.com）；留空只用声明里的镜像表。
COMFY_MODEL_MIRROR = (env("COMFY_MODEL_MIRROR", "") or "").strip().rstrip("/")
COMFY_TIMEOUT = int(env("COMFY_TIMEOUT", "20") or 20)
COMFY_HISTORY_TIMEOUT = int(env("COMFY_HISTORY_TIMEOUT", "3600") or 3600)
COMFY_HISTORY_LIMIT = int(env("COMFY_HISTORY_LIMIT", "200") or 200)

# 并发闸门与失败重试。16G 卡上 H3 模型基线就要 14G，两条同跑必 OOM，
# 所以本地执行端一次只放一条进 ComfyUI，后来的在自家队列里等（不占显存）。
COMFY_CONCURRENCY = max(1, int(env("COMFY_CONCURRENCY", "1") or 1))
COMFY_QUEUE_TIMEOUT = int(env("COMFY_QUEUE_TIMEOUT", "1800") or 1800)
# 只对「显存不足 / 连接被拒」这类瞬时错误重试，超时不重试（重跑一小时比失败更糟）
COMFY_RETRY = max(0, int(env("COMFY_RETRY", "1") or 1))

# 提交前「按本机节点表给模型名做预检 + 对齐改名」。默认**关**（2026-11-29 拍板）：
# 以用户工作流里写的原值为准 —— 不改名、不预判对错。缓存里的节点表可能来自别的机器，
# 拿它给用户的工作流改名等于替用户换模型；预检还会在生成前就抛错，把用户赶去改
# `.env`，比 ComfyUI 自己的报错更难处理。
# 真需要改名时只认 ComfyUI **当场返回**的候选清单（`_submit_workflow` 里那一次，
# 只认同名文件，绝不换权重）。排查对齐逻辑才用 SIMPLE_MODEL_GUARD=1 临时打开；
# 接假 ComfyUI 的测试也靠它关掉，否则测的是替身而不是被测逻辑。
MODEL_GUARD = env("MODEL_GUARD", "0") not in ("0", "false", "False", "off")
# 提交前校验「工作流用到的节点在执行端装没装」。默认开：同一条工作流在本机跑得通、
# 云端官方镜像可能缺节点包，提交前不说，ComfyUI 只会静默跳过或报一句含糊的 400。
# 与 MODEL_GUARD 分开：假 ComfyUI 只广告假文件名时，节点表也是假的，两个一起关。
NODE_GUARD = env("NODE_GUARD", "1") not in ("0", "false", "False", "off")

# 版本更新检查：只查「有没有新版本」，不下载、不安装、不替换任何文件。
# 默认开；离线部署或不想让本机发外部请求时 SIMPLE_UPDATE_CHECK=off 整块关掉。
# 默认指向自建的清单服务（`<域名>/hub/v1/latest`，形状见 app/update_check.py），
# 它同时提供公告。自己另建发布渠道的，用 UPDATE_URL 覆盖这一个变量即可。
UPDATE_CHECK = env("UPDATE_CHECK", "1").lower() not in {"0", "false", "off", "no"}
UPDATE_URL = env(
    "UPDATE_URL",
    "https://oneops.top/hub/v1/latest",
).strip()
# 公告与更新同源：把 UPDATE_URL 的 `/v1/latest` 换成 `/v1/notices` 即公告地址。
# 单独一个变量而非从 UPDATE_URL 推导：自建发布渠道的人可能只想要更新不要公告
# （置空即关），推导会把「换更新源」和「公告跟着走」两件事悄悄绑死。
HUB_NOTICES_URL = env(
    "HUB_NOTICES_URL",
    "https://oneops.top/hub/v1/notices",
).strip()
# 检查是短请求，超时给短一点：宁可这次没查成，也不要在设置页上转五秒以上。
UPDATE_TIMEOUT = float(env("UPDATE_TIMEOUT", "5") or 5)
# 查成功缓存 6 小时，查失败缓存 5 分钟（失败不缓存的话每点一次都要再等一次超时）
UPDATE_TTL = int(env("UPDATE_TTL", "21600") or 21600)

# provider 清单 / 模型目录的覆盖文件：存在即整份覆盖内置清单（加接口不改代码）
GEN_PROVIDERS_FILE = Path(env("GEN_PROVIDERS_FILE") or (DATA_DIR / "gen_providers.json"))
GEN_CATALOG_FILE = Path(env("GEN_CATALOG_FILE") or (DATA_DIR / "gen_catalog.json"))
EXTERNAL_MODELS_FILE = Path(env("EXTERNAL_MODELS_FILE") or (DATA_DIR / "external_models.json"))
# 画布工具联动：<数据目录>/tool_links.json 只存「用户改过的那几条」，
# 出厂清单在 workflows/_spec/tool_links.json（见 app/tool_links.py）。
TOOL_LINKS_FILE = Path(env("TOOL_LINKS_FILE") or (DATA_DIR / "tool_links.json"))
# 本服务的公网基址：外部渠道要把参考素材「发给对方」时，对方得能下载到这个地址。
# 不配也能跑——素材改为 base64 内联进请求体（多数外部 API 接受，代价是报文变大）。
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "").rstrip("/")
# 渠道插件：包文件、注册表与插件级设置全落在运行数据目录（不入库）。
# 内置三条执行端与 zip 导入的插件共用同一张注册表，见 app/channel_plugins.py。
PLUGIN_DIR = Path(env("PLUGIN_DIR") or (DATA_DIR / "plugins"))
PLUGIN_REGISTRY_FILE = Path(env("PLUGIN_REGISTRY_FILE") or (DATA_DIR / "channel_plugins.json"))
PLUGIN_MAX_ZIP_MB = int(env("PLUGIN_MAX_ZIP_MB", "8") or 8)

CANVAS_KINDS = {"classic", "smart", "h3"}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".avi", ".mkv"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
TEXT_EXTS = {".txt", ".json", ".csv", ".srt", ".vtt", ".md"}
# 聊天框的「传文件」不只有素材：说明书、台账、方案也常常要一起丢给助手。
# 这些格式不参与生成，只落盘 + 给一个可下载的链接。
DOC_EXTS = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"}

MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | TEXT_EXTS | DOC_EXTS

MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".m4v": "video/mp4",
    ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

UPLOAD_MAX_BYTES = int(env("UPLOAD_MAX_MB", "200") or 200) * 1024 * 1024


def comfy_media_dirs(file_type: str = "input") -> list[Path]:
    """ComfyUI 的 input/output 目录（ComfyUI 未启动时也能直接读盘）。

    老画布里的素材常常只存在于 ComfyUI 的 input/ 里，不在 assets/。本版本不跑生成，
    但仍要能显示这些旧素材，所以保留目录探测（只读，不写）。

    优先读显式配置：
      SIMPLE_COMFY_INPUT_DIR / SIMPLE_COMFY_OUTPUT_DIR
      SIMPLE_COMFY_ROOT（其下 input/output）
    否则探测常见安装位置。
    """
    file_type = "output" if file_type == "output" else "input"
    explicit = env(f"COMFY_{file_type.upper()}_DIR")
    roots: list[Path] = []
    if explicit:
        roots.append(Path(explicit))
    root_env = env("COMFY_ROOT")
    if root_env:
        roots.append(Path(root_env) / file_type)

    home = Path.home()
    local = os.getenv("LOCALAPPDATA", "")
    roaming = os.getenv("APPDATA", "")
    candidates: list[Path] = []
    # Windows：ComfyUI Desktop 的三种目录布局
    if local:
        base = Path(local)
        candidates.append(base / "Comfy-Desktop" / "ComfyUI-Shared" / file_type)
        candidates.append(base / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI" / file_type)
        candidates.append(base / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI" / "ComfyUI" / file_type)
    if roaming:
        candidates.append(Path(roaming) / "ComfyUI" / file_type)
    # 三平台通用：便携版、源码版、XDG 目录、macOS Application Support
    for root in (
        home / "Documents" / "ComfyUI",
        home / "ComfyUI",
        home / "comfyui",
        home / "Library" / "Application Support" / "ComfyUI",   # macOS
        home / ".config" / "ComfyUI",                          # Linux XDG
        home / ".local" / "share" / "ComfyUI",                 # Linux XDG
        Path("/opt/ComfyUI"),
        Path("/usr/local/ComfyUI"),
    ):
        candidates.append(root / file_type)
    for candidate in candidates:
        if candidate.is_dir():
            roots.append(candidate)
    seen: set[str] = set()
    unique: list[Path] = []
    for path in roots:
        key = sysenv.norm_key(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def ensure_dirs() -> None:
    for path in (DATA_DIR, CANVAS_DIR, BACKUP_DIR, VERSION_DIR,
                 IMPORT_DIR, IMPORT_UPLOAD_DIR, PREVIEW_DIR, TASK_DIR, SNAPSHOT_DIR,
                 INPUT_DIR, OUTPUT_DIR, LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)


def kind_of(name: str) -> str:
    ext = os.path.splitext(str(name or ""))[1].lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in TEXT_EXTS:
        return "text"
    if ext in DOC_EXTS:
        # 文档单独一类：它不是纯文本（要解 XML / PDF），但也不是「读不到的其它
        # 文件」。助手那边要靠这个分类决定去解正文还是只报文件名。
        return "doc"
    return "file"
