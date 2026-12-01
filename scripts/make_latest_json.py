# -*- coding: utf-8 -*-
"""生成自动更新用的 `latest.json`。

Tauri 的 updater 只认这份清单：它把「当前版本」和清单里的 `version` 一比，
有更新就按 `platforms.<target>.url` 下载、用 `signature` 对着壳里写死的公钥验签，
验过才交给 NSIS 静默安装。少一样都装不上 —— 所以清单不是「顺便生成」的文件，
而是发布链路的一环。

前置：安装包必须用 `--config tauri.updater.conf.json` 构建（`createUpdaterArtifacts`），
否则不会有 `.sig`，这个脚本会直接报错而不是产出一份假清单。

用法：
  python scripts/make_latest_json.py --base-url https://cdn.example.com/yunhai-canvas
  python scripts/make_latest_json.py --base-url ... --notes "修了导入应用包时的封面丢失"

产物：`desktop/src-tauri/target/release/bundle/nsis/latest.json`
把 latest.json 与 `-setup.exe` 一起传到 `--base-url` 指向的目录即可。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONF = ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
DEFAULT_DIR = ROOT / "desktop" / "src-tauri" / "target" / "release" / "bundle" / "nsis"

# Tauri updater 的平台键：Windows x64 走 NSIS 包。
TARGET = "windows-x86_64"

PLACEHOLDER_HOSTS = ("REPLACE-WITH-YOUR-HOST", "example.com", "example.org")


def version() -> str:
    return str(json.loads(CONF.read_text(encoding="utf-8")).get("version") or "")


def find_bundle(folder: Path) -> Path:
    """找到客户端要下载的那个文件。

    Tauri 2 的 NSIS 更新包就是 `-setup.exe` 本体（安装器带 `/S` 静默模式），v1 时代的
    `.nsis.zip` 只在 `createUpdaterArtifacts: "v1Compatible"` 下才出现。两种都认，
    但优先 exe —— 那才是当前构建实际产出的东西。
    """
    for pattern in ("*.nsis.zip", "*-setup.exe"):
        found = sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime)
        if found:
            return found[-1]
    raise SystemExit(
        f"没找到更新包（{folder}）。\n"
        "  发布构建要带 createUpdaterArtifacts：\n"
        "    npx tauri build --config src-tauri/tauri.updater.conf.json\n"
        "  并且环境里要有 TAURI_SIGNING_PRIVATE_KEY，否则连签名都出不来。"
    )


def signature_of(bundle: Path) -> str:
    sig = bundle.with_name(bundle.name + ".sig")
    if not sig.is_file():
        raise SystemExit(f"缺签名文件：{sig.name}。构建时没有签名私钥，或私钥密码不对。")
    text = sig.read_text(encoding="utf-8").strip()
    if not text:
        raise SystemExit(f"签名文件是空的：{sig}")
    return text


def endpoint_host() -> str:
    """配置里还是占位地址就直接拦下 —— 发出去的包永远查不到更新。"""
    conf = json.loads(CONF.read_text(encoding="utf-8"))
    urls = ((conf.get("plugins") or {}).get("updater") or {}).get("endpoints") or []
    return str(urls[0] if urls else "")


def resolve_base(override: str = "") -> str:
    """定下「安装包放在哪个公网目录」。

    显式 --base-url 优先；没给就取 tauri.conf.json 里的 endpoint 去掉末段文件名。
    之所以两条路都要留：前者给「地址还没写进配置就想先算一份清单」的场合用，
    后者保证清单里的 url 与实际 endpoint 永远同源 —— 两处各写一遍迟早漂。
    """
    base = override.strip().rstrip("/")
    if base:
        return base
    configured = endpoint_host()
    if not configured:
        raise SystemExit("没有 --base-url，tauri.conf.json 里也没配 endpoints")
    if any(mark in configured for mark in PLACEHOLDER_HOSTS):
        raise SystemExit(
            f"tauri.conf.json 的更新地址还是占位符：{configured}\n"
            "  先把 endpoints 改成真实地址（pubkey 一换就得重发一版），再传 --base-url 或用同一个域名。"
        )
    return configured.rsplit("/", 1)[0]


def build_payload(folder: Path, base: str, notes: str = "",
                  out: Path | None = None) -> tuple[dict, Path, Path]:
    """算出清单并落盘。返回 (清单, 安装包路径, 清单路径)。

    `publish_update.py` 直接复用这里 —— 上传脚本自己再拼一遍清单字段，
    迟早出现「本地清单对、服务器清单少个 signature」这种只有用户才会遇到的故障。
    """
    ver = version()
    if not ver:
        raise SystemExit("读不到版本号：desktop/src-tauri/tauri.conf.json 的 version 为空")

    bundle = find_bundle(folder)
    payload = {
        "version": ver,
        "notes": notes.strip(),
        "pub_date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": {
            TARGET: {
                "signature": signature_of(bundle),
                "url": f"{base}/{bundle.name}",
            }
        },
    }
    target = out or (folder / "latest.json")
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload, bundle, target


def main() -> int:
    # 先切 UTF-8 再 print：Windows 英文区域（CI runner）控制台默认 cp1252，
    # 输出里带中文会 UnicodeEncodeError 直接退出 1。
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.sysenv import setup_console

    setup_console()

    parser = argparse.ArgumentParser(description="生成 updater 用的 latest.json")
    parser.add_argument("--dir", default=str(DEFAULT_DIR), help="安装包目录（含 -setup.exe 与 .sig）")
    parser.add_argument("--base-url", default="", help="更新包的公网目录，例如 https://updates.example.com/yunhai-canvas")
    parser.add_argument("--notes", default="", help="版本说明，显示在客户端的更新提示里")
    parser.add_argument("--out", default="", help="输出路径，默认与安装包同目录")
    args = parser.parse_args()

    base = resolve_base(args.base_url)
    payload, bundle, out = build_payload(
        Path(args.dir), base, args.notes, Path(args.out) if args.out else None)

    print(f"[latest] 版本 {payload['version']}")
    print(f"[latest] 包   {bundle.name}（{bundle.stat().st_size / 1048576:.1f} MB）")
    print(f"[latest] 地址 {payload['platforms'][TARGET]['url']}")
    print(f"[latest] 写出 {out}")
    print(f"         上传时把 latest.json 和 {bundle.name} 放在同一目录。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
