# -*- coding: utf-8 -*-
"""发布门禁：把「能放心让陌生人下载」拆成一条命令跑完。

M3.5 的验收条件原本散在四处：硬编码审计、开源合规检查、安装包产物、声明文件齐不齐。
人记不住，就写成脚本 —— 发布前跑一次，红灯不发布。

    python scripts/release_check.py           # 清单式输出
    python scripts/release_check.py --json    # 机器可读（CI 用）
    python scripts/release_check.py --full    # 额外跑冻结后端自检（起进程，慢 5~10 秒）

退出码：0 可以发；1 有阻断项（fail）；2 只有提醒（warn）。

**签名为「未签名」时只算 warn**：证书申购要 1~2 周，这条不该挡住内部测试包；
但它一定会出现在清单里，免得「忘了还没签」。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLE_DIR = ROOT / "desktop" / "src-tauri" / "target" / "release" / "bundle" / "nsis"
BACKEND_EXE = ROOT / "desktop" / "src-tauri" / "resources" / "backend" / "yunhai-canvas-backend.exe"
NOTICES = ROOT / "desktop" / "src-tauri" / "resources" / "legal" / "THIRD-PARTY-LICENSES.txt"

OK, WARN, FAIL, SKIP = "ok", "warn", "fail", "skip"
MARKS = {OK: "[ok]  ", WARN: "[warn]", FAIL: "[fail]", SKIP: "[--]  "}

# 发布集里必须有的声明文件（缺一个就别发）
_DECLARATIONS = {
    "LICENSE": "许可全文（Apache-2.0）",
    "NOTICE": "版权与第三方归属",
    "LICENSING.md": "分层授权与来源说明",
    "PRIVACY.md": "隐私说明",
}


def item(key: str, label: str, status: str, detail: str, hint: str = "") -> dict:
    return {"id": key, "label": label, "status": status, "detail": detail, "hint": hint}


# --------------------------------------------------------------------------
# 单项检查
# --------------------------------------------------------------------------
def check_version() -> dict:
    """三处版本号必须一致。

    tauri.conf 决定安装包与 `latest.json` 比对用的版本；`app/__init__` 是后端自报的版本，
    对不上时页面显示的版本和实际更新判断会打架；Cargo.toml 写进 exe 的版本资源，
    漂了不会让更新失败，但「属性 → 详细信息」会一直说旧版本。
    """
    py_version = ""
    for line in (ROOT / "app" / "__init__.py").read_text(encoding="utf-8").splitlines():
        hit = re.match(r'__version__\s*=\s*"([^"]+)"', line.strip())
        if hit:
            py_version = hit.group(1)
            break
    conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    conf_version = str(conf.get("version") or "")
    cargo_version = ""
    in_package = False
    for line in (ROOT / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text.startswith("["):
            in_package = text == "[package]"
            continue
        if in_package:
            hit = re.match(r'version\s*=\s*"([^"]+)"', text)
            if hit:
                cargo_version = hit.group(1)
                break
    if not py_version or not conf_version:
        return item("version", "版本号", FAIL, f"读不到版本（py={py_version!r} conf={conf_version!r}）")
    if py_version != conf_version or (cargo_version and cargo_version != conf_version):
        return item("version", "版本号", FAIL,
                    f"app={py_version} · tauri.conf={conf_version} · Cargo.toml={cargo_version or '?'} 不一致",
                    "发布前统一三处版本号，否则更新链会判成同版本")
    return item("version", "版本号", OK, f"{py_version}（app / tauri.conf / Cargo.toml 一致）")


def check_declarations() -> dict:
    missing = [f"{name}（{desc}）" for name, desc in _DECLARATIONS.items()
               if not (ROOT / name).is_file()]
    if missing:
        return item("decls", "声明文件", FAIL, "缺 " + "、".join(missing))
    return item("decls", "声明文件", OK, f"{len(_DECLARATIONS)} 份齐全（许可 / 归属 / 分层 / 隐私）")


def _run(script: str, *args: str) -> tuple[int, str]:
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / script), *args],
                          cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    tail = (proc.stdout or proc.stderr or "").strip().splitlines()
    return proc.returncode, (tail[-1] if tail else "")


def check_hardcode() -> dict:
    code, last = _run("hardcode_audit.py", "--check")
    if code != 0:
        return item("hardcode", "硬编码门禁", FAIL, last or "检查未通过",
                    "python scripts/hardcode_audit.py 看清单；确认是数据就写进基线或加 hardcode-ok")
    return item("hardcode", "硬编码门禁", OK, last or "无新增")


def check_open_source() -> dict:
    code, last = _run("open_source_check.py", "--tier", "release")
    if code != 0:
        return item("opensource", "开源合规", FAIL, last or "检查未通过",
                    "python scripts/open_source_check.py --tier release 看明细")
    return item("opensource", "开源合规", OK, last or "通过")


def check_workflow_matrix() -> dict:
    """全部内置工作流的素材落槽矩阵（19 个模板 × 每种素材组合 × 两条提交通道）。

    这条门禁存在的原因很直接：2026-11-21 一天里四个工作流「悄悄跑错」——
    多图编辑只送一张、数组顺序错位、提示词语法不对、没连的槽留着模板样图。
    每一个都能靠「组装一遍再看图」提前发现，而且只要 2 秒。
    """
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "wf_matrix_test.py")],
                          cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    lines = (proc.stdout or proc.stderr or "").strip().splitlines()
    if proc.returncode == 0:
        return item("workflow_matrix", "工作流素材矩阵", OK,
                    next((ln for ln in reversed(lines) if ln.strip()), "全部通过"))
    if "ConnectionError" in (proc.stderr or "") or "NewConnectionError" in (proc.stderr or ""):
        return item("workflow_matrix", "工作流素材矩阵", SKIP, "ComfyUI 离线，跳过",
                    "起 ComfyUI 后重跑：python scripts/wf_matrix_test.py")
    bad = [ln for ln in lines if ln.startswith("[")]
    return item("workflow_matrix", "工作流素材矩阵", FAIL,
                bad[0] if bad else "矩阵内测未通过",
                "python scripts/wf_matrix_test.py 看全部；素材落槽/顺序/样图泄漏都会列出来")


def _pe_has_signature(path: Path) -> bool:
    """PE 的 Certificate Table 非空 = 带签名。只判断「有没有」，不验证书链。"""
    try:
        data = path.read_bytes()
    except OSError:
        return False
    if len(data) < 0x100 or data[:2] != b"MZ":
        return False
    e_lfanew = int.from_bytes(data[0x3C:0x40], "little")
    if data[e_lfanew:e_lfanew + 4] != b"PE\0\0":
        return False
    optional = e_lfanew + 24
    magic = int.from_bytes(data[optional:optional + 2], "little")
    dirs_at = optional + (112 if magic == 0x20B else 96)     # PE32+ / PE32
    security = dirs_at + 8 * 4                                # 索引 4 = Certificate Table
    size = int.from_bytes(data[security + 4:security + 8], "little")
    return size > 0


def check_installer() -> dict:
    if not BUNDLE_DIR.is_dir():
        return item("installer", "安装包", FAIL, f"没有产物目录 {BUNDLE_DIR.relative_to(ROOT)}",
                    "cd desktop && npx tauri build")
    setups = sorted(BUNDLE_DIR.glob("*setup.exe"), key=lambda p: p.stat().st_mtime)
    if not setups:
        return item("installer", "安装包", FAIL, "没有 *setup.exe", "cd desktop && npx tauri build")
    newest = setups[-1]
    size_mb = newest.stat().st_size / 1024 / 1024
    signed = _pe_has_signature(newest)

    detail = f"{newest.name} · {size_mb:.1f} MiB · "
    if signed:
        return item("installer", "安装包", OK, detail + "已带签名")
    return item("installer", "安装包", WARN, detail + "未签名",
                "对外下载前必须签名（M3.5 §11.1）；内部测试包可以先发，但会触发 SmartScreen")


def _shipped_expected() -> Optional[int]:
    """清单里 `ship: true` 的条数；清单缺失/没这个字段 → None（不比对）。"""
    try:
        raw = json.loads((ROOT / "workflows" / "_spec" / "builtin_apps.json")
                         .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rows = [row for row in (raw.get("apps") or []) if isinstance(row, dict)]
    if not any("ship" in row for row in rows):
        return None
    return sum(1 for row in rows if row.get("ship"))


def check_backend(full: bool) -> dict:
    if not BACKEND_EXE.is_file():
        return item("backend", "冻结后端", FAIL, "resources/backend 里没有 exe",
                    "python desktop/scripts/build_backend.py")
    size_mb = sum(p.stat().st_size for p in BACKEND_EXE.parent.rglob("*") if p.is_file()) / 1024 / 1024
    if not full:
        return item("backend", "冻结后端", OK, f"{BACKEND_EXE.name} · {size_mb:.0f} MB（未跑自检）")

    # 数据根必须给临时目录：自检会顺手把内置模板铺到 SIMPLE_HOME 下（这正是设计），
    # 指向仓库根就会在根目录留下 `.workflow-seed.json` 和工作流副本，转头被
    # open_source_check 判成「根目录多了文件」—— 门禁自己把门禁打红。
    # 顺带这也把「空数据根能不能自举」变成每次发布都跑一遍的检查。
    with tempfile.TemporaryDirectory(prefix="relchk_home_") as home:
        env = dict(os.environ, SIMPLE_HOME=home)
        proc = subprocess.run([str(BACKEND_EXE), "--check", "--json", "--quick"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=env)
        seeded = sum(1 for p in (Path(home) / "workflows" / "canvas").glob("*.json")
                     if not p.name.endswith(".config.json"))
    if proc.returncode != 0:
        return item("backend", "冻结后端", FAIL, "exe --check 退出码非零",
                    "手动跑一次 exe --check 看哪项 fail")
    if seeded <= 0:
        return item("backend", "冻结后端", FAIL, "空数据根没铺出内置模板",
                    "workflow_seed 的 ship 过滤把默认模板也滤掉了？查 builtin_apps.json 的 ship")
    want = _shipped_expected()
    if want is not None and seeded != want:
        return item("backend", "冻结后端", FAIL,
                    f"空数据根铺出 {seeded} 个模板，清单 ship=true 是 {want} 个",
                    "两层过滤（打包 / 落盘）读到的是同一份清单吗？重跑 build_backend.py")
    tail = f" · 空数据根铺出 {seeded} 个模板"
    return item("backend", "冻结后端", OK, f"{BACKEND_EXE.name} · {size_mb:.0f} MB · 自检通过{tail}")


def check_builtin_apps() -> dict:
    """内置应用库：该发的每条都真能开出来；不该发的一条都不许混进安装包。

    这条检查被两次真实事故逼出来，方向相反：

      ① 打包清单从「整个 workflows/」收窄到「只带 _spec」时，`canvas/` 被一起
         砍掉，而 `workflow_builtin` 对缺席模板的处理是「跳过并记 diag」—— 装完
         不报错，只是应用库空了。静默降级没有门禁就永远发现不了。
      ② 反过来，整目录带会把作者的实验模板（私有节点、未公开模型）一起发出去，
         这些条目在用户机器上点开就是「缺模型 / 缺节点」。

    所以两个方向都查：`ship: true` 的四层串起来（清单 → 模板 → 契约 → 冻结包
    里也在），`ship: false` 的则要求冻结包里**不存在**。
    """
    spec_path = ROOT / "workflows" / "_spec" / "builtin_apps.json"
    if not spec_path.is_file():
        return item("builtin", "内置应用", FAIL, "缺 _spec/builtin_apps.json",
                    "内置模板清单是应用库的唯一来源，不能缺")
    try:
        apps = json.loads(spec_path.read_text(encoding="utf-8")).get("apps") or []
    except (OSError, json.JSONDecodeError) as exc:
        return item("builtin", "内置应用", FAIL, f"清单读不出来：{exc}", "")
    if not apps:
        return item("builtin", "内置应用", FAIL, "清单是空的", "恢复 canvas/ 与清单条目")

    shipped = [row for row in apps if row.get("ship")]
    private = [row for row in apps if not row.get("ship")]
    if not shipped:
        return item("builtin", "内置应用", FAIL, "没有一条标 ship: true",
                    "默认模板至少要留一条，否则装完应用库是空的")

    workdir = ROOT / "workflows"
    missing: list[str] = []
    for row in shipped:
        rel = str(row.get("workflow") or "")
        if not rel or not (workdir / rel).is_file():
            missing.append(f"{row.get('id') or '?'} → {rel or '(未声明)'}")
    if missing:
        return item("builtin", "内置应用", FAIL,
                    f"{len(missing)}/{len(shipped)} 条默认模板不在仓库里："
                    f"{'；'.join(missing[:3])}" + ("……" if len(missing) > 3 else ""),
                    "模板本体要跟清单一起入库，见 .gitignore 2.1")

    # 冻结包侧：打包清单漏了 canvas/ 时，仓库完好但装完是空的。
    packed = BACKEND_EXE.parent / "_internal" / "workflows"
    summary = f"{len(shipped)} 条默认 · {len(private)} 条不随包"
    if not BACKEND_EXE.is_file():
        return item("builtin", "内置应用", OK, f"{summary}（冻结包未构建，未查）")
    absent = [str(row.get("workflow")) for row in shipped
              if not (packed / str(row.get("workflow") or "")).is_file()]
    if absent:
        return item("builtin", "内置应用", FAIL,
                    f"冻结包里缺 {len(absent)}/{len(shipped)} 条默认模板（如 {absent[0]}）",
                    "desktop/scripts/build_backend.py 的 shipped_canvas() 必须收到这些文件")
    leaked = [str(row.get("workflow")) for row in private
              if row.get("workflow") and (packed / str(row["workflow"])).is_file()]
    if leaked:
        return item("builtin", "内置应用", FAIL,
                    f"有 {len(leaked)} 条不随包的模板混进了安装包（如 {leaked[0]}）",
                    "_internal 是用户能翻的目录：确认 build_backend 按 ship 收文件后重打包")
    return item("builtin", "内置应用", OK, f"{summary} · 仓库与冻结包一致")


def check_third_party() -> dict:
    """随包分发的别人代码要有清单：缺失或过期都是 fail。

    过期比缺失更危险——清单还在，但版本已经变了，读的人以为覆盖到位。
    """
    if not NOTICES.is_file():
        return item("thirdparty", "第三方声明", FAIL, "resources/legal 里没有清单",
                    "python scripts/third_party_notices.py")
    conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    resources = (conf.get("bundle") or {}).get("resources") or []
    if not any("legal" in str(r) for r in resources):
        return item("thirdparty", "第三方声明", FAIL, "清单没被 tauri.conf.resources 收录",
                    "bundle.resources 加 resources/legal/**/*，否则装完看不到")
    code, last = _run("third_party_notices.py", "--check")
    size_kb = NOTICES.stat().st_size // 1024
    if code != 0:
        return item("thirdparty", "第三方声明", FAIL, last or "清单已过期",
                    "python scripts/third_party_notices.py 重新生成后提交")
    return item("thirdparty", "第三方声明", OK, f"{size_kb} KB · 覆盖当前构建依赖 · 已随包")


def check_updater() -> dict:
    """自动更新三件套：公钥、查询地址、本次构建有没有签好名的更新包。

    公钥与地址缺一个，客户端就更新不了；地址还是占位符时安装包照样能用，
    只是「检查更新」永远报失败 —— 所以那种情况算 warn（能发测试包），
    但如果本次构建出了安装包却没出 `.nsis.zip`，说明发布时漏了 --config。
    """
    conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    updater = ((conf.get("plugins") or {}).get("updater") or {})
    pubkey = str(updater.get("pubkey") or "").strip()
    endpoints = [str(u).strip() for u in (updater.get("endpoints") or []) if str(u).strip()]
    if not pubkey:
        return item("updater", "自动更新", FAIL, "没配 plugins.updater.pubkey",
                    "npx tauri signer generate -w %USERPROFILE%\\.tauri\\libtvs.key，把 .pub 内容填进 pubkey")
    if not endpoints:
        return item("updater", "自动更新", FAIL, "没配 endpoints，客户端不知道去哪查新版本")

    placeholder = [u for u in endpoints if "REPLACE-WITH" in u or "example.com" in u]
    if placeholder:
        return item("updater", "自动更新", WARN, f"更新地址仍是占位符：{placeholder[0]}",
                    "设置页的「更新」已改为打开网盘下载页，不依赖这个地址；"
                    "将来要启用静默自动更新，需换成真实地址并配 latest.json")

    # 发布版客户端只认 https：tauri-plugin-updater 在非 dev 构建里会直接拒绝 http endpoint，
    # 这个错误只会出现在用户的「检查更新」对话框里，本地构建时不报 —— 必须在这里拦住。
    insecure = [u for u in endpoints if not u.startswith("https://")]
    if insecure:
        return item("updater", "自动更新", FAIL, f"更新地址不是 https：{insecure[0]}",
                    "给更新目录配证书（certbot 即可）；http 在发布版里会被更新器直接拒绝")

    # Tauri 2 的 NSIS 更新包就是 -setup.exe 本身（v1Compatible 才会有 .nsis.zip），
    # 所以「带没带 updater 构建」看的是同名的 .sig，而不是包体形态。
    packs = sorted(BUNDLE_DIR.glob("*-setup.exe"), key=lambda p: p.stat().st_mtime)
    if not packs:
        return item("updater", "自动更新", OK, "公钥与地址已配（本次未构建，未查签名包）")
    newest = packs[-1]
    sig = newest.with_name(newest.name + ".sig")
    if not sig.is_file():
        return item("updater", "自动更新", WARN, f"安装包没有签名（{newest.name}）",
                    "发布构建要加 --config src-tauri/tauri.updater.conf.json，并设 TAURI_SIGNING_PRIVATE_KEY")
    manifest = BUNDLE_DIR / "latest.json"
    if not manifest.is_file():
        return item("updater", "自动更新", WARN, f"更新包已签名，但还没生成 latest.json",
                    "python scripts/make_latest_json.py --base-url https://你的域名/libtvs")
    try:
        published = str(json.loads(manifest.read_text(encoding="utf-8")).get("version") or "")
    except ValueError:
        return item("updater", "自动更新", FAIL, "latest.json 不是合法 JSON")
    conf_version = str(conf.get("version") or "")
    if published != conf_version:
        return item("updater", "自动更新", FAIL,
                    f"latest.json 是 {published or '(空)'}，安装包是 {conf_version}",
                    "重新生成清单：版本号变了但清单没跟上，客户端会重复下载同一个包")
    return item("updater", "自动更新", OK,
                f"公钥 + 地址已配 · {newest.name} 已签名 · latest.json 对得上")


# --------------------------------------------------------------------------
# 汇总
# --------------------------------------------------------------------------
def run(full: bool = False) -> dict:
    items = [check_version(), check_declarations(), check_builtin_apps(), check_third_party(),
             check_updater(), check_hardcode(), check_open_source(),
             check_workflow_matrix(), check_backend(full), check_installer()]
    level = FAIL
    if not any(i["status"] == FAIL for i in items):
        level = WARN if any(i["status"] == WARN for i in items) else OK
    return {"level": level, "ok": level != FAIL, "items": items}


def _width(text: str) -> int:
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


def format_text(report: dict) -> str:
    label_width = max(_width(i["label"]) for i in report["items"])
    lines = []
    for it in report["items"]:
        mark = MARKS.get(it["status"], "[?]   ")
        pad = " " * max(0, label_width - _width(it["label"]))
        lines.append(f"  {mark} {it['label']}{pad}  {it['detail']}")
        if it["hint"] and it["status"] in (WARN, FAIL):
            lines.append(f"         {' ' * label_width}  → {it['hint']}")
    summary = {
        OK: "可以发布。",
        WARN: "可以发内部测试包；带 warn 的项在对外下载前必须清掉。",
        FAIL: "不能发布，先处理 fail 项。",
    }[report["level"]]
    lines.append("")
    lines.append(f"  结论：{summary}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    # 先切 UTF-8 再 print：Windows 英文区域（CI runner）控制台默认 cp1252，
    # 输出里带中文会 UnicodeEncodeError 直接退出 1。
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.sysenv import setup_console

    setup_console()

    parser = argparse.ArgumentParser(description="发布门禁")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--full", action="store_true", help="额外跑冻结后端自检")
    args = parser.parse_args(argv)

    report = run(full=args.full)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=" * 62)
        print("  云海 · 发布门禁")
        print("=" * 62)
        print(format_text(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
