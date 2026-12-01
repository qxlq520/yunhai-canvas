# -*- coding: utf-8 -*-
"""把一版更新推到自己的服务器：算清单 → 传包 → 换清单 → 回读验证。

自动更新的全部依赖就是两个文件：`latest.json` 和安装包本体。这个脚本负责把它们
放到用户客户端会去读的那个目录，并且**按安全顺序**放：

  1. 先传安装包（新版本号在文件名里，不会盖掉正在被下载的旧包）
  2. 再传 latest.json，且先落成 `.tmp` 再由 ssh `mv` 原子替换
  3. 最后回读一遍线上的 latest.json，核对版本号

顺序颠倒会出事：清单先上、包还没传完，这段窗口里点更新的用户会拿到一份指向
404 的清单 —— 看到的是「下载失败」，而不是「稍后再试」。

用法（先把 SSH 公钥配到服务器，否则每次都要输密码）：

  python scripts/publish_update.py --host root@updates.example.com --dest /var/www/yunhai-canvas

  # 只算清单不上传，看看会传什么
  python scripts/publish_update.py --host ... --dest ... --dry-run

  # 服务器走非 22 端口 / 指定私钥
  python scripts/publish_update.py --host ... --dest ... --port 2222 --key ~/.ssh/deploy

`--base-url` 不给就用 tauri.conf.json 里 endpoint 的目录部分，保证清单里的下载地址
和客户端实际查询的域名永远同源。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import make_latest_json as latest  # noqa: E402  同一目录的兄弟脚本，复用清单逻辑

ROOT = Path(__file__).resolve().parent.parent
CONF = ROOT / "desktop" / "src-tauri" / "tauri.conf.json"


def endpoint() -> str:
    conf = json.loads(CONF.read_text(encoding="utf-8"))
    urls = ((conf.get("plugins") or {}).get("updater") or {}).get("endpoints") or []
    return str(urls[0] if urls else "")


def require_tools() -> None:
    """scp/ssh 必须在本机 —— 不自己实现 SFTP，Windows 10 起这两个是系统自带。"""
    missing = [name for name in ("scp", "ssh") if not shutil.which(name)]
    if missing:
        raise SystemExit(
            f"找不到 {'/'.join(missing)}。Windows 可在「设置 → 系统 → 可选功能」里装 OpenSSH 客户端。"
        )


def tool_env() -> dict:
    """给 scp/ssh 一个「别动我的路径」的环境。

    Git Bash（MSYS2）会把命令行里以 `/` 开头的参数当成本机路径改写：`--dest /var/www/yunhai-canvas`
    会被悄悄变成 `C:/Program Files/Git/var/www/yunhai-canvas` 再发出去，服务器上就多出一棵
    `C:/...` 目录 —— 而且**只在 Git Bash 里错、PowerShell 里对**，最难查的那种。
    这两个变量让参数原样透传，在 cmd/PowerShell 下没有任何副作用。
    """
    env = dict(os.environ)
    env["MSYS_NO_PATHCONV"] = "1"
    env["MSYS2_ARG_CONV_EXCL"] = "*"
    return env


def run(cmd: list[str], dry: bool) -> None:
    print("  $ " + " ".join(cmd))
    if dry:
        return
    done = subprocess.run(cmd, text=True, env=tool_env())
    if done.returncode != 0:
        raise SystemExit(f"命令失败（退出码 {done.returncode}）")


def push(args: argparse.Namespace, bundle: Path, manifest: Path, dry: bool) -> None:
    """按「先包、后清单」的顺序上传，每一步都先落 `.part` 再 `mv`。

    直接 scp 到目标名会让「正在下载的人」读到半个文件：scp 是一边传一边写目标，
    不保证原子性。多一次 mv 就换来「要么完整旧版、要么完整新版」。
    """
    remote = args.dest.rstrip("/")
    scp = ["scp", "-P", args.port]
    if args.key:
        scp += ["-i", str(Path(args.key).expanduser())]
    ssh = ["ssh", "-p", args.port]
    if args.key:
        ssh += ["-i", str(Path(args.key).expanduser())]

    def put(local: Path, name: str) -> None:
        run(scp + [str(local), f"{args.host}:{remote}/{name}.part"], dry)
        run(ssh + [args.host, f"mv -f '{remote}/{name}.part' '{remote}/{name}'"], dry)

    run(ssh + [args.host, f"mkdir -p '{remote}'"], dry)
    # ① 安装包先上：文件名带版本号，同版本重传只是覆盖自己，不影响别人下载旧版
    put(bundle, bundle.name)
    # ② 清单最后上：它是「有新版本」的唯一信号，早一秒上就有一秒的 404 窗口
    put(manifest, "latest.json")


def verify(url: str, want: str) -> bool:
    """回读线上清单。

    HTTP 缓存是这里唯一的坑：服务器若给 latest.json 配了长缓存，客户端可能长期读到
    旧版本。所以除了核对内容，也顺便把 Cache-Control 打出来给人看。
    """
    if not url:
        print("[verify] 没有 endpoint，跳过")
        return True
    try:
        req = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=20) as res:
            body = json.loads(res.read().decode("utf-8"))
            cache = res.headers.get("Cache-Control") or "(未设置)"
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        print(f"[verify] 取不到 {url}：{exc}")
        return False

    got = str(body.get("version") or "")
    pkg = ((body.get("platforms") or {}).get(latest.TARGET) or {})
    print(f"[verify] 线上版本 {got or '(空)'}｜Cache-Control {cache}")
    if got != want:
        print(f"[verify] 版本对不上（期望 {want}）：可能还没生效，或传到了别的目录")
        return False
    if not pkg.get("signature") or not pkg.get("url"):
        print("[verify] 清单缺 signature 或 url，客户端会拒绝安装")
        return False

    try:
        head = urllib.request.Request(pkg["url"], method="HEAD")
        with urllib.request.urlopen(head, timeout=20) as res:
            size = res.headers.get("Content-Length")
            print(f"[verify] 包可下载 {pkg['url']}（{int(size) / 1048576:.1f} MB）" if size
                  else f"[verify] 包可下载 {pkg['url']}")
    except (urllib.error.URLError, OSError) as exc:
        print(f"[verify] 包取不到：{exc}（客户端会下载失败）")
        return False
    return True


def check_remote_dest(dest: str) -> str:
    """远程目录必须是 POSIX 绝对路径，否则一律拦下。

    这台机器上最容易发生的事故不是「传错服务器」，而是「路径在传到脚本之前就被改写了」：
    Git Bash 会把 `--dest /var/www/yunhai-canvas` 改写成 `C:/Program Files/Git/var/www/yunhai-canvas`
    再交给 python.exe，脚本里再怎么设 MSYS_NO_PATHCONV 都救不回来（信息已经没了）。
    不拦的话，ssh 会在服务器上老老实实建一棵 `C:/...` 目录，上传还显示成功。
    """
    dest = dest.strip().rstrip("/")
    if dest.startswith("/"):
        return dest
    raise SystemExit(
        f"远程目录不像 Linux 路径：{dest}\n"
        "  若你是在 Git Bash 里跑的，shell 已经把 /var/www 改写成 Windows 路径了。两种解法：\n"
        "    1) 换到 PowerShell 里执行（推荐，本机习惯就是 PowerShell）\n"
        "    2) 或在命令前加环境变量：MSYS_NO_PATHCONV=1 python scripts/publish_update.py ..."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="推送一版自动更新到自己的服务器")
    parser.add_argument("--host", required=True, help="SSH 目标，例如 root@updates.example.com")
    parser.add_argument("--dest", required=True, help="服务器上存放两个文件的目录，例如 /var/www/yunhai-canvas")
    parser.add_argument("--port", default="22", help="SSH 端口")
    parser.add_argument("--key", default="", help="SSH 私钥路径（默认用 ~/.ssh 里已配好的）")
    parser.add_argument("--dir", default=str(latest.DEFAULT_DIR), help="本地安装包目录")
    parser.add_argument("--base-url", default="", help="公网目录，默认由 tauri.conf.json 的 endpoint 推出")
    parser.add_argument("--notes", default="", help="版本说明，显示在客户端的更新提示里")
    parser.add_argument("--dry-run", action="store_true", help="只打印将执行的命令，不真传")
    parser.add_argument("--skip-verify", action="store_true", help="上传后不回读校验")
    args = parser.parse_args()

    if not args.dry_run:
        require_tools()
    args.dest = check_remote_dest(args.dest)

    base = latest.resolve_base(args.base_url)
    payload, bundle, manifest = latest.build_payload(
        Path(args.dir), base, args.notes)
    ver = str(payload["version"])

    print(f"[publish] 版本 {ver}｜包 {bundle.name}（{bundle.stat().st_size / 1048576:.1f} MB）")
    print(f"[publish] 目标 {args.host}:{args.dest}")
    print(f"[publish] 地址 {payload['platforms'][latest.TARGET]['url']}")

    push(args, bundle, manifest, args.dry_run)
    if args.dry_run:
        print("[publish] 演练结束，未上传")
        return 0

    print("[publish] 上传完成")
    if args.skip_verify:
        return 0
    url = endpoint()
    if not url.startswith("https://"):
        print(f"[publish] endpoint 不是 https：{url or '(空)'} —— 发布版客户端会拒绝检查更新")
        return 1
    return 0 if verify(url, ver) else 1


if __name__ == "__main__":
    sys.exit(main())
