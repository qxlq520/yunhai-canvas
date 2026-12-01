# -*- coding: utf-8 -*-
"""开源发布检查：把 AGENTS.md 第 3 节的规则变成一条可执行的命令。

为什么要有它
------------
「开源前要清理」这种口头约定，第一次靠人记，第二次就会漏。所以规则写进契约的同时，
也写成脚本：发布前必须跑通，PR 里改了什么都能复现同一份结论。

两个档位
--------
  python scripts/open_source_check.py             # repo 档：日常开发，应当全绿
  python scripts/open_source_check.py --tier release  # release 档：发布前，额外查工作流与许可

repo 档查：密钥 / 个人绝对路径 / 品牌字样 / 依赖清单与 NOTICE 对齐 / 文档里的仓库路径 /
          .gitignore 是否盖住运行数据。
release 档额外查：发布集里的工作流是否只写模型占位符（不带私有模型文件名），
          以及示例插件包内 ui/ 脚本是否守住沙箱边界（不外联、不 eval、不放宽同源）。

退出码：0 通过，1 有 P0 违规，2 只有 P1 提醒。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 会随仓库发布的东西：只查这些，别去翻 data/ 和 .venv
PUBLISH_GLOBS = [
    "app/*.py",
    "static/*.html",
    "static/js/*.js",
    "static/css/*.css",
    "tests/*.py",
    "examples/*.json",
    "workflows/_spec/*.json",
    "workflows/_spec/*.md",
    "workflows/canvas/*.json",
    "workflows/canvas/*.md",
    # docs/share/ 与 docs/history/ 是本机私有草稿与工作日志，不进版本库、
    # 不随仓库发布；由 check_private_dirs 单独守，别把它们加回发布集。
    "scripts/*.py",
    "*.md",
    "*.txt",
    "*.bat",
    "*.sh",
    "run.py",
    "serve.py",
    ".env.example",
    "NOTICE",
    "LICENSE",
    "LICENSING.md",
    ".gitignore",
]

# 运行数据与本地环境：无论 .gitignore 写没写，都不该出现在发布集里
RUNTIME_DIRS = ("data", "assets", "logs", "runtime", "tmp", "previews", "outputs")

GITIGNORE_REQUIRED = [
    r"^/data/$",
    r"^/assets/$",
    r"^/logs/$",
    r"^\.env$",
    r"^/docs/share/$",
    r"^/docs/history/$",
]

# 本机私有文档：草稿与工作日志可能带用户原话、内网地址、网盘链接，不入版本库。
PRIVATE_DIRS = ("docs/share", "docs/history")

# 第三方模块名 -> 依赖清单里的包名（清单写的是发行名，代码写的是导入名）
IMPORT_TO_PACKAGE = {
    "fastapi": "fastapi",
    "starlette": "fastapi",          # starlette 随 fastapi 来，不当独立依赖声明
    "uvicorn": "uvicorn",
    "httpx": "httpx",
    "PIL": "pillow",
    "multipart": "python-multipart",
    "mcp": "mcp",
}

# 只在这些文件里查品牌：补丁层与基线是同源的，别让第三方产品名混回来
BRAND_FILES = ("static/js/h3-canvas.js", "static/js/h3-canvas.css", "static/*.html")
BRAND_RX = re.compile(r"LibTV|libtv", re.I)
# 两处豁免，都是「数据契约」而不是品牌：
#   `['libtv', '来源 外部']` —— 画布 JSON 的 sourceType 枚举值，改了旧画布会丢来源；
#   `n.libtv.sourceType` —— 节点上的同名字段（老画布已经在用）。
BRAND_ALLOW_RX = re.compile(r"\['libtv',|\.libtv\b|\blibtv\s*:")

# 代码注释与文档里的「出处表述」。发布集里的代码和 .md 一视同仁（README / AGENTS /
# docs/*.md 都会被下载，不能只查代码后缀）；私有的 docs/history/ 与 docs/share/
# 正常不进发布集，真被加回来时也按同一套标准查。
# 大小写敏感：小写的 `infinite-canvas` 是画布文档的 format 取值（R4 数据契约），
# 不能当成项目名拦掉；这里只认「拿外部项目当出处/卖点」的写法。
#
# 外部项目的名字不写进发布集（写进来本身就等于引用），放本机私有的
# .workbuddy/lineage_terms.json，运行时读。文件缺失时只跑通用句式，门禁仍能工作。
LINEAGE_TERMS_PATH = ROOT / ".workbuddy" / "lineage_terms.json"
LINEAGE_RX = re.compile(
    # 通用出处句式：发布集里保留，和具体项目无关。
    r"参考实现|参考项目|对照.{0,6}实现|借鉴|照搬|学自|参考了|机制来源"
    r"|同款无限画布|libtv\s*同款|学习\s*libtv|libtv\s*官方本地版"
    r"|设计来自.{0,10}(项目|工作台|产品)"
    r"|移植到云海|模仿\s*libtv"
)


def _lineage_rx() -> re.Pattern:
    """通用句式 + 私有词表；私有文件不存在或格式不对时退回通用句式。"""
    patterns = [LINEAGE_RX.pattern]
    try:
        data = json.loads(LINEAGE_TERMS_PATH.read_text(encoding="utf-8"))
        extra = data.get("patterns", [])
        if isinstance(extra, list):
            patterns += [p for p in extra if isinstance(p, str) and p]
    except (OSError, ValueError, AttributeError):
        pass
    return re.compile("|".join(patterns))


LINEAGE_RX = _lineage_rx()
# 契约正文自身在解释/列举违规措辞时不算引用，否则扩到 .md 会自咬。
LINEAGE_ALLOW_RX = re.compile(
    r"照搬既有的大模块"                   # R11：保留既有大模块原样，不是出处表述
    r"|「借鉴 X」「照搬 X」「学自 X」"     # §4.3 在列举禁止的写法
)
CODE_SUFFIX = {".py", ".js", ".css", ".rs", ".toml", ".json", ".html", ".nsh"}
# 对外文档同样会被下载，和代码一起查；口径里不许出现「某某同款 / 某某官方本地版」。
LINEAGE_SUFFIX = CODE_SUFFIX | {".md"}

SECRET_RX = re.compile(
    r"(?:sk-|gh[pousr]_|xox[baprs]-)[A-Za-z0-9_-]{16,}"
    r"|Bearer\s+[A-Za-z0-9._-]{24,}"
    r"|(?:api[_-]?key|api[_-]?secret|access[_-]?token|password)\s*[:=]\s*['\"][^'\"]{24,}['\"]"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----",
    re.I,
)

PERSONAL_PATH_RX = re.compile(
    r"[A-Za-z]:\\\\?Users\\\\?[A-Za-z0-9._-]+"
    r"|(?<![\w.-])/home/[A-Za-z0-9._-]+"
    r"|(?<![\w.-])/Users/[A-Za-z0-9._-]+"
)

MODEL_KEYS = {
    "unet_name", "ckpt_name", "lora_name", "clip_name", "vae_name", "model_name",
    "control_net_name", "style_model_name", "clip_name1", "clip_name2",
}
PLACEHOLDERS = {
    "h3-base-model.safetensors",
    "h3-single-unit-model.safetensors",
    "h3-text-encoder.safetensors",
}
MODEL_EXT_RX = re.compile(r"\.(?:safetensors|ckpt|pt|pth|bin|gguf|onnx)$", re.I)
# placeholderize_workflows.py 生成的通用占位符：只保留角色和序号，不带私有文件名。
GENERATED_PLACEHOLDER_RX = re.compile(
    r"^model-[A-Za-z0-9-]+\.(?:safetensors|ckpt|pt|pth|bin|gguf|onnx)$", re.I)


def is_model_placeholder(value: object) -> bool:
    value = str(value or "")
    return value in PLACEHOLDERS or bool(GENERATED_PLACEHOLDER_RX.fullmatch(value))


# 插件 ui/ 跑在 opaque origin 的 iframe 里：包内脚本只能经 postMessage 桥通信。
# 这些是「绕过桥」的典型写法，发布档逐行拦住（AGENTS 11.1 / R18）。
PLUGIN_UI_FORBIDDEN = re.compile(
    r"\bfetch\s*\(|XMLHttpRequest|\beval\s*\(|new\s+Function\s*\("
    r"|allow-same-origin|<script[^>]+src\s*=\s*['\"]https?://"
    r"|@import\s+url\(\s*['\"]?https?://|https?://(?:cdn|unpkg|jsdelivr)",
    re.I,
)
PLUGIN_PERMISSIONS = frozenset({
    "data.read", "data.write", "config.read", "config.write",
    "gen.models.read", "gen.tasks.submit", "gen.tasks.read", "apps.import",
    "apps.list", "apps.revoke",
})
PLUGIN_UI_EXT = frozenset({".html", ".js", ".css"})

# 根目录白名单：加东西之前先问「这是产品的一部分，还是我今天的草稿？」
ROOT_ALLOWED_DIRS = {
    "app", "assets", "data", "examples", "logs", "scripts", "static", "tests", "workflows",
    # 桌面板（Tauri 壳 + 打包脚本）与开发者文档：都是要随仓库发布的正式内容
    "desktop", "docs",
    # CI：tag 推送时自动打 Windows 安装包（.github/workflows/build-winexe.yml）
    ".github",
    # 外部 AI 客户端的接入包（WorkBuddy 连接器：元信息 / mcp.json / 图标 / Skill）
    "connectors",
    # 版本化的 git hook：master 分支保护（pre-commit / pre-push），
    # 放 .git/hooks 里不进仓库、换台机器就失效，所以单独成目录并入库
    ".githooks",
    ".git", ".venv", ".idea", ".vscode", ".codebuddy",
    # 编辑器/助手的工作区目录（已在 .gitignore 里，属本机元数据，不是仓库内容）
    ".workbuddy",
}
ROOT_ALLOWED_FILES = {
    ".env", ".env.example", ".gitignore", ".gitignore.local", ".gitattributes",
    "AGENTS.md", "LICENSE", "NOTICE",
    "LICENSING.md", "PRIVACY.md",
    "README.md", "requirements.txt", "requirements-dev.txt", "requirements-lock.txt",
    "run.py", "run.bat", "run.sh", "serve.py",
    # AI 抓取入口（llmstxt.org 约定）：必须放根目录，agent 才会按 /llms.txt 直接取到；
    # 内容是 docs/ 的索引与 MCP 接入摘要，不是草稿。
    "llms.txt",
    # 开机自启用的启动壳（与 run.bat 同级：给不想开终端的人双击，内容只有 cd + python run.py）
    "start-service.bat",
}

# 一次性的调试/校验脚本常见命名，出现在仓库任何位置都算脏
SCRATCH_RX = re.compile(r"^(?:tmp[_-]|temp[_-]|scratch|debug[_-]|untitled|new[_-]|copy of|新建)", re.I)

# 截图 / 录屏：产品资源只放 static/，验证用的截图请留在仓库外。
# 桌面壳的应用图标是构建输入（NSIS/任务栏要用），不是「随手截的图」，单独放行。
MEDIA_RX = re.compile(r"\.(?:png|jpe?g|webp|gif|mp4|mov|webm)$", re.I)
# `docs/images/` 是 README 与文档正文用的界面截图：属文档内容，不是「产品资源」。
# 判据是「它在正文里被引用」，所以只放行这一个目录，别处照样提示。
MEDIA_ALLOWED = ("static", "desktop/src-tauri/icons", "docs/images")

# 构建产物目录：生成物由 `npx tauri build` / PyInstaller 产出，不该进版本库也不该被检查。
# 这些目录里的 png/scratch 名字都是产物内部结构，不是人的手滑。
BUILD_PREFIXES = (
    "desktop/src-tauri/target/",
    "desktop/src-tauri/resources/backend/",
    # 生成的第三方许可清单：392 KB 的别人家文本，扫它只会误报
    "desktop/src-tauri/resources/legal/",
    "desktop/build/",
    "desktop/node_modules/",
)

# 文档里可以出现的「看起来像路径」的词（不是仓库路径）
DOC_PATH_ALLOW = {
    "app/main.py", "app/config.py", "app/sysenv.py", "app/procutil.py", "app/diag.py",
    "app/canvas_store.py", "app/media.py", "app/transfer.py", "app/imports.py",
    "app/clipboard_store.py", "app/assets.py", "app/asset_db.py", "app/asset_query.py",
    "app/asset_taxonomy.py", "app/routes_canvas.py", "app/routes_media.py",
    "app/routes_imports.py", "app/routes_assets.py", "app/routes_gen.py",
    "app/gen_api.py", "app/gen_catalog.py", "app/comfy.py", "app/tasks.py",
    "app/tasks_remote.py", "app/task_outputs.py", "app/snapshots.py", "app/runninghub.py",
    "app/runninghub_models.py", "app/workflows.py", "app/workflow_build.py",
    "app/workflow_spec.py", "app/workflow_slots.py", "app/workflow_vars.py",
    "app/workflow_custom.py", "app/workflow_models.py", "app/workflow_probe.py",
    "app/workflow_ui.py", "app/workflow_import.py",
    "static/h3.html", "static/canvas-list.html", "static/asset-manager.html",
    "static/workflow-exchange.html", "static/model-app.html",
    "static/js/h3-canvas.js", "static/js/canvas-list.js", "static/js/asset-manager.js",
    "static/js/edition-simple.js", "static/js/workflow-exchange.js",
    "static/js/workflow-models.js", "static/js/canvas-model-menu.js",
    "static/js/model-app.js",
    "static/css/h3-canvas.css", "static/css/shell.css",
    "static/css/workflow-exchange.css", "static/css/canvas-model-menu.css", "static/css/model-app.css",
    "tests/test_e2e.py", "tests/test_core.py", "tests/fake_comfy.py",
    "scripts/open_source_check.py", "examples/demo-canvas.json",
    "workflows/_spec/standard_vars.json", "workflows/_spec/custom_params.json",
    "workflows/canvas/README.md", "requirements.txt", "requirements-dev.txt",
    "requirements-lock.txt", "run.py", "serve.py", ".env.example", "AGENTS.md",
    "README.md", "NOTICE", "LICENSE", "LICENSING.md", ".gitignore",
    # 本机私有日志的路径会写进契约，但文件不随仓库分发，不算死链
    "docs/history/2026-11.md",
}


class Report:
    def __init__(self) -> None:
        self.p0: list[str] = []
        self.p1: list[str] = []

    def fail(self, msg: str) -> None:
        self.p0.append(msg)

    def warn(self, msg: str) -> None:
        self.p1.append(msg)

    def dump(self) -> int:
        for tag, items in (("P0", self.p0), ("P1", self.p1)):
            for line in items:
                print(f"[{tag}] {line}")
        print(f"--- P0 {len(self.p0)} 项 / P1 {len(self.p1)} 项")
        if self.p0:
            return 1
        return 2 if self.p1 else 0


def publish_files() -> list[Path]:
    seen: dict[Path, None] = {}
    for pattern in PUBLISH_GLOBS:
        for path in ROOT.glob(pattern):
            if path.is_file() and not any(part in RUNTIME_DIRS for part in path.parts):
                seen[path] = None
    return sorted(seen)


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def scan_lines(paths: list[Path], rx: re.Pattern, allow: re.Pattern | None) -> list[str]:
    hits = []
    for path in paths:
        for lineno, line in enumerate(read(path).splitlines(), 1):
            if not rx.search(line):
                continue
            if allow and allow.search(line):
                continue
            hits.append(f"{path.relative_to(ROOT)}:{lineno} {line.strip()[:110]}")
    return hits


def check_secrets(paths: list[Path], rep: Report) -> None:
    for hit in scan_lines(paths, SECRET_RX, None):
        rep.fail(f"疑似密钥/凭据：{hit}")


def check_personal_paths(paths: list[Path], rep: Report) -> None:
    for hit in scan_lines(paths, PERSONAL_PATH_RX, None):
        rep.fail(f"个人绝对路径（应写 SIMPLE_HOME/%LOCALAPPDATA%）：{hit}")


def check_brand(paths: list[Path], rep: Report) -> None:
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        if not any(path.match(pattern) for pattern in BRAND_FILES):
            continue
        for lineno, line in enumerate(read(path).splitlines(), 1):
            if BRAND_RX.search(line) and not BRAND_ALLOW_RX.search(line):
                rep.fail(f"品牌字样（前端应保持中性）：{rel}:{lineno} {line.strip()[:110]}")


def check_lineage(paths: list[Path], rep: Report) -> None:
    """代码注释里不许写「这处照谁的实现来的」。

    起因是一次授权评估：桌面壳的设计参考过另一个同类产品，对方是源码可用、
    不是开源，虽然明确允许「参考思想与架构」，但注释里留下「与 X 保持一致」
    这类句子，等于自己把出处写进了产品源码 —— 读代码的人无法判断到底是
    参考还是抄，举证成本全落在我们这边。
    规矩很简单：代码只讲「为什么这么做」，不写「这处照谁来的」。
    """
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        if path.suffix.lower() not in LINEAGE_SUFFIX or path.name == Path(__file__).name:
            continue
        for lineno, line in enumerate(read(path).splitlines(), 1):
            hit = LINEAGE_RX.search(line)
            if hit and not LINEAGE_ALLOW_RX.search(line):
                rep.fail(f"代码里写了外部实现的出处（改为说明自己的理由，出处留给 AGENTS.md）："
                         f"{path.relative_to(ROOT).as_posix()}:{lineno} {line.strip()[:100]}")


def check_runtime_dirs(paths: list[Path], rep: Report) -> None:
    for path in paths:
        rel = path.relative_to(ROOT)
        if rel.parts and rel.parts[0] in RUNTIME_DIRS:
            rep.fail(f"运行数据进了发布集：{rel}")


def check_gitignore(paths: list[Path], rep: Report) -> None:
    text = read(ROOT / ".gitignore")
    if not text:
        rep.fail(".gitignore 缺失：运行数据与 .env 会跟着进仓库")
        return
    for pattern in GITIGNORE_REQUIRED:
        if not re.search(pattern, text, re.M):
            rep.fail(f".gitignore 缺少规则：{pattern}")


def check_requirements(paths: list[Path], rep: Report) -> None:
    manifest = read(ROOT / "requirements.txt")
    # uvicorn[standard] 这类 extras 只影响安装内容，包名按 uvicorn 比对
    names = {line.split(">")[0].split("=")[0].split("[")[0].strip().lower()
             for line in manifest.splitlines()
             if line.strip() and not line.startswith("#")}
    imported: dict[str, str] = {}
    runtime_sources = [*sorted((ROOT / "app").glob("*.py")),
                       *sorted((ROOT / "scripts").glob("listening_*.py"))]
    for path in runtime_sources:
        for line in read(path).splitlines():
            match = re.match(r"\s*(?:from|import)\s+([A-Za-z_][\w.]*)", line)
            if not match:
                continue
            module = match.group(1).split(".")[0]
            if module in IMPORT_TO_PACKAGE:
                imported.setdefault(module, path.name)
    for module, filename in sorted(imported.items()):
        package = IMPORT_TO_PACKAGE[module]
        if package.lower() not in names:
            rep.fail(f"运行依赖未声明：{module}（{filename}）→ requirements.txt 缺 {package}")
    notice = read(ROOT / "NOTICE").lower()
    for package in sorted(names):
        if package and package not in notice:
            rep.warn(f"NOTICE 未列依赖归属：{package}")


def check_doc_paths(paths: list[Path], rep: Report) -> None:
    rx = re.compile(r"`([A-Za-z0-9_][\w./-]*\.(?:py|md|json|js|css|html|txt|bat|sh))`")
    # 运行期目录：文档里写了也不该存在（用户机器上才有），不算死链
    runtime_prefix = ("data/", "assets/", "logs/", "runtime/", "previews/", "outputs/")
    for path in paths:
        if path.suffix.lower() not in {".md", ".txt"}:
            continue
        for lineno, line in enumerate(read(path).splitlines(), 1):
            if "http://" in line or "https://" in line:
                continue
            for candidate in rx.findall(line):
                if candidate in DOC_PATH_ALLOW or (ROOT / candidate).exists():
                    continue
                if "/" not in candidate or candidate.startswith(runtime_prefix):
                    continue
                rep.warn(f"文档引用了不存在的路径：{path.name}:{lineno} {candidate}")


def check_workflows(paths: list[Path], rep: Report) -> None:
    publish = [p for p in ROOT.glob("workflows/canvas/*.json")]
    for path in publish:
        text = read(path)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            rep.fail(f"工作流不是合法 JSON：{path.relative_to(ROOT)} ({exc})")
            continue
        bad: list[str] = []

        def walk(node: object) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in MODEL_KEYS and isinstance(value, str) and not is_model_placeholder(value):
                        bad.append(f"{key}={value}")
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
            elif isinstance(node, str):
                if PERSONAL_PATH_RX.search(node):
                    bad.append(f"绝对路径={node[:60]}")
                elif MODEL_EXT_RX.search(node) and not is_model_placeholder(node):
                    bad.append(f"模型文件名={node[:60]}")

        walk(data)
        if bad:
            rep.fail(f"工作流带私有模型文件名：{path.relative_to(ROOT)} → "
                     + "；".join(dict.fromkeys(bad))[:150])


def _git_ignored(paths: list[Path]) -> set[str]:
    """批量问 `git check-ignore`：这些路径是否命中 `.gitignore`（返回 posix 相对路径）。

    `-z` 两个作用：输入输出都按 NUL 分隔，绕开 Windows 文本模式的 `\\r` 混入；
    顺带关掉 git 对特殊字符路径的引号转义。
    """
    if not paths:
        return set()
    rels = [str(path.relative_to(ROOT)).replace("\\", "/") for path in paths]
    payload = ("\0".join(rels) + "\0").encode("utf-8")
    try:
        proc = subprocess.run(["git", "check-ignore", "-z", "--stdin"], cwd=str(ROOT),
                              input=payload, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        return set()
    if proc.returncode not in (0, 1):  # 0=有命中的，1=一个都没有，其它=git 用不了
        return set()
    return {chunk.decode("utf-8", "replace").replace("\\", "/")
            for chunk in proc.stdout.split(b"\0") if chunk}


def _git_tracked(paths: list[Path]) -> set[str]:
    """这些目录里哪些有被 git 跟踪的文件（返回同样的 posix 相对路径）。

    `check-ignore` 默认会查索引、跳过已跟踪的路径，所以被 `git add -f` 塞进库的
    `.pyc` 本来就不会算「被忽略」。这里再单独问一次索引，是因为「会不会跟着发布包
    出去」的直接证据在索引里，不该依赖另一个命令的默认行为。
    """
    if not paths:
        return set()
    rels = [path.relative_to(ROOT).as_posix() for path in paths]
    try:
        proc = subprocess.run(["git", "ls-files", "-z", "--", *rels], cwd=str(ROOT),
                              capture_output=True)
    except (OSError, subprocess.SubprocessError):
        return set()
    if proc.returncode != 0:
        return set()
    hit: set[str] = set()
    for chunk in proc.stdout.split(b"\0"):
        if not chunk:
            continue
        name = chunk.decode("utf-8", "replace").replace("\\", "/")
        for rel in rels:
            if name == rel or name.startswith(rel + "/"):
                hit.add(rel)
                break
    return hit


def check_private_dirs(rep: Report) -> None:
    """本机私有目录必须被 .gitignore 盖住，且索引里没有它们的文件。

    `.gitignore` 只挡得住新的 `git add`，挡不住过去已提交或有人 `git add -f` 的内容；
    直接问索引才能确定这些原话 / 内网地址 / 网盘链接不会随仓库发布出去。
    """
    dirs = [ROOT / rel for rel in PRIVATE_DIRS]
    # `git check-ignore` 对不存在的目录本身返回「未命中」，干净 clone 里这两个目录
    # 正是被删掉的，所以拿一个不存在的子文件路径去探目录规则。
    probes = [ROOT / rel / "__probe__.md" for rel in PRIVATE_DIRS]
    ignored = _git_ignored(probes)   # helper 返回相对 ROOT 的 posix 路径
    tracked = _git_tracked(dirs)
    for rel in PRIVATE_DIRS:
        if rel in tracked:
            rep.fail(f"私有目录进了版本库：{rel}/（`git rm -r --cached` 摘掉）")
        elif f"{rel}/__probe__.md" not in ignored:
            rep.fail(f"私有目录没被 .gitignore 盖住：{rel}/")


def check_workspace_clean(rep: Report) -> None:
    """仓库根目录是「门面」，只许放白名单里的东西；临时脚本一律去仓库外。

    `.gitignore` 只能挡住「别提交」，挡不住「根目录变垃圾场」：
    `tmp_import_check.py` 这种文件就算不进版本库，也会被 IDE、搜索、`ls` 反复看见，
    下一个人以为它是入口脚本。所以这条是硬约束，不是风格建议。
    """
    for entry in sorted(ROOT.iterdir()):
        name = entry.name
        if entry.is_dir():
            if name not in ROOT_ALLOWED_DIRS:
                rep.fail(f"根目录多了目录：{name}/（临时产物请移到 <SIMPLE_HOME>/tmp，仓库外）")
            continue
        if name in ROOT_ALLOWED_FILES:
            continue
        rep.fail(f"根目录多了文件：{name}（一次性脚本请删掉；要留就放进 tests/ 或 scripts/）")

    # 除了根目录，源码目录里也不许出现 scratch 命名
    skip_dirs = {".git", ".venv", *RUNTIME_DIRS,
                 "workflows/ui", "workflows/comfyui", "workflows/custom", "workflows/imported",
                 # 作者实验模板与抓包原件：下划线开头，工作流列表与冻结落盘都不认它
                 "workflows/_local"}
    caches: list[Path] = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        posix = rel.as_posix()
        if posix.startswith(BUILD_PREFIXES):
            continue
        if any(part in skip_dirs for part in rel.parts) or posix.startswith(tuple(skip_dirs)):
            continue
        if path.is_dir():
            if path.name == "__pycache__" and len(rel.parts) > 1:
                caches.append(path)
            continue
        if SCRATCH_RX.match(path.name):
            rep.fail(f"临时/调试文件必须出仓库：{rel}")
        elif MEDIA_RX.search(path.name) and not posix.startswith(MEDIA_ALLOWED):
            rep.warn(f"截图/录屏不该进仓库（产品资源放 static/）：{rel}")

    # 缓存目录：本机跑一次测试就会有 `__pycache__`，只要 `.gitignore` 盖住、且没有
    # 文件被强塞进版本库，就不该让这道门禁每次变色（否则人会开始无视它）。
    ignored = _git_ignored(caches)
    tracked = _git_tracked(caches)
    for path in caches:
        rel = path.relative_to(ROOT)
        posix = rel.as_posix()
        if posix in tracked:
            rep.fail(f"缓存进了版本库：{rel}（`git rm -r --cached` 摘掉，别只靠 .gitignore）")
        elif posix in ignored:
            continue
        else:
            rep.warn(f"残留 __pycache__：{rel}（可删，或让 .gitignore 盖住）")



def check_plugin_ui(rep: Report) -> None:
    """release 档：示例插件包内的前端脚本不许绕开沙箱桥（AGENTS 11.1）。"""
    base = ROOT / "examples/plugins"
    folders = sorted(path for path in base.glob("*/") if path.is_dir())
    if not folders:
        rep.warn("examples/plugins 下没有示例包，包内脚本扫描无从验证")
        return
    for folder in folders:
        rel = folder.relative_to(ROOT).as_posix()
        mf_path = folder / "manifest.json"
        if not mf_path.is_file():
            rep.fail(f"{rel} 缺 manifest.json")
            continue
        try:
            mf = json.loads(read(mf_path))
        except ValueError:
            rep.fail(f"{rel}/manifest.json 不是合法 JSON")
            continue
        unknown = [str(p) for p in (mf.get("permissions") or [])
                   if str(p) not in PLUGIN_PERMISSIONS]
        if unknown:
            rep.fail(f"{rel}/manifest.json 有不认识的权限：{', '.join(unknown)}")
        if int(mf.get("version") or 1) < 2:
            continue  # v1 是纯声明式数据，不带前端界面
        entry = str(mf.get("entry") or "")
        if entry and not (folder / entry).is_file():
            rep.fail(f"{rel} 的 entry 指向的文件不存在：{entry}")
        ui = folder / "ui"
        if not ui.is_dir():
            rep.fail(f"{rel} 缺 ui/ 界面目录")
            continue
        for path in sorted(ui.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() not in PLUGIN_UI_EXT:
                rep.fail(f"{path.relative_to(ROOT)} 不是允许的前端资源")
            for lineno, line in enumerate(read(path).splitlines(), 1):
                if PLUGIN_UI_FORBIDDEN.search(line):
                    rep.fail(f"{path.relative_to(ROOT)}:{lineno} 包内脚本绕开沙箱桥："
                             f"{line.strip()[:90]}")


def main() -> int:
    # 先切 UTF-8 再 print：Windows 英文区域（CI runner）控制台默认 cp1252，
    # 这个脚本第一行输出就是中文，不切会 UnicodeEncodeError 直接退出 1。
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.sysenv import setup_console

    setup_console()

    parser = argparse.ArgumentParser(description="开源发布检查（AGENTS.md 第 3 节）")
    parser.add_argument("--tier", choices=["repo", "release"], default="repo")
    args = parser.parse_args()

    paths = publish_files()
    rep = Report()

    check_secrets(paths, rep)
    check_personal_paths(paths, rep)
    check_brand(paths, rep)
    check_lineage(paths, rep)
    check_runtime_dirs(paths, rep)
    check_gitignore(paths, rep)
    check_workspace_clean(rep)
    check_private_dirs(rep)
    check_requirements(paths, rep)
    check_doc_paths(paths, rep)
    if args.tier == "release":
        check_workflows(paths, rep)
        check_plugin_ui(rep)

    print(f"检查 {len(paths)} 个文件（tier={args.tier}）")
    return rep.dump()


if __name__ == "__main__":
    sys.exit(main())
