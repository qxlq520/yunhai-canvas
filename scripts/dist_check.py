# -*- coding: utf-8 -*-
"""核对「配置里写的安装包」和「实际存在的东西」是不是同一个。

三处对不上都会出问题，而且都属于「发完版才发现」的类型，所以做成一条命令：

  1. 配置里的 `latest.version` ≠ 本机 `app.__version__` —— 版本号升了没传包，
     或者传了包没改这一行。
  2. 配置里的文件名在本机产物目录里不存在 / 大小或 sha256 不一致 —— 传上云的是
     另一个包（改过又重打、或者从别处拷来的）。
  3. 网盘共享目录里的实际内容与配置不符 —— 需要 `--share`，会调夸克网盘 CLI 列目录
     （本机没装 CLI 就跳过，不算失败）。

用法::

    python scripts/dist_check.py              # 只查配置与本机
    python scripts/dist_check.py --share      # 顺带查网盘目录里的真实文件
    python scripts/dist_check.py --write --share-dir <本地发布目录> \
        --folder-fid <网盘目录 fid>           # 发版：写配置 + 复制到发布目录
    python scripts/dist_check.py --write --upload   # 同上并上传夸克（参数已记住）

`--share-dir` 与 `--folder-fid` 只给一次，之后记在 `<数据目录>/publish.json`；
仓库里不出现盘符路径和 fid（R14）。

退出码：全部对得上 0；有一处对不上 1（可以直接挂在发布前）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import __version__, config, distribution  # noqa: E402

CLI_REL = Path(".workbuddy") / "skills" / "quarkclouddrive" / "scripts" / "quark-drive.cjs"
MAX_DEPTH = 4


def _mb(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n else "—"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_local(cfg: dict) -> list[str]:
    """配置 vs 本机：版本号、产物文件、大小、sha256。返回问题清单（空 = 全对）。"""
    problems: list[str] = []
    win = cfg.get("windows") or {}
    latest = win.get("latest") or {}
    version = str(latest.get("version") or "")
    name = str(latest.get("file") or "")

    print(f"  配置里的最新版本   v{version or '（空）'}")
    print(f"  本机代码版本       v{__version__}")
    if not version:
        problems.append("配置里没有 latest.version")
    elif version != __version__:
        hint = "包比代码旧：先传包再改配置" if version < __version__ else "代码没跟上包：该升版本号了"
        problems.append(f"版本不一致（配置 v{version} / 本机 v{__version__}）—— {hint}")

    bundle = distribution.BUNDLE_DIR / name if name else None
    if not name:
        problems.append("配置里没有 latest.file")
    elif not bundle or not bundle.exists():
        print(f"  本机产物           {bundle}（没有；只打包的机器上才有，可忽略）")
    else:
        size = bundle.stat().st_size
        print(f"  本机产物           {bundle.name} {_mb(size)}")
        if latest.get("size") and int(latest["size"]) != size:
            problems.append(f"大小不一致（配置 {latest['size']} / 实际 {size}）")
        if latest.get("sha256"):
            actual = _sha256(bundle)
            if actual != str(latest["sha256"]).lower():
                problems.append(f"sha256 不一致（配置 {str(latest['sha256'])[:12]}… / 实际 {actual[:12]}…）")
            else:
                print("  sha256             一致")
    return problems


def _cli_path() -> Path | None:
    """夸克 CLI 的位置：先看环境变量，再看默认安装位置。"""
    env = os.environ.get("QUARK_CLI", "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.exists() else None
    p = Path.home() / CLI_REL
    return p if p.exists() else None


def _share_list(url: str, passcode: str, cli: Path) -> list[dict]:
    """把共享目录里的文件全部列出来（递归两层足够：分享/子目录/包）。

    只认 stdout 里最后一行 JSON —— CLI 会夹带一些与本次无关的杂项输出。
    """
    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        raise RuntimeError("找不到 node，无法调用夸克 CLI")
    out: list[dict] = []
    base = [node, str(cli), "share-detail", "--url", url, "--passcode", passcode]

    def walk(pdir: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        proc = subprocess.run(base + ["--pdir-fid", pdir], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)
        line = next((l for l in reversed(proc.stdout.splitlines()) if l.strip().startswith("{")), "")
        if not line:
            raise RuntimeError(f"读取共享目录失败（pdir={pdir}）")
        data = json.loads(line)
        if data.get("code") != 0:
            raise RuntimeError(f"读取共享目录失败：{data.get('msg')}")
        payload = data.get("data") or {}
        for item in payload.get("files") or []:
            if str(item.get("file_type")) == "0" or item.get("dir"):
                walk(item["fid"], depth + 1)
            else:
                out.append(item)

    walk("0", 0)
    return out


def _cli_json(args: list[str], timeout: int = 180, cwd: Path | None = None) -> dict:
    """跑一句夸克 CLI，取 stdout 里最后一行 JSON。找不齐 node/CLI 就返回空 dict。

    CLI 会在结果行前后夹带无关输出（授权提示、升级提示、乱码），所以只认最后一行
    `{` 开头的；调用方一律按「空 = 拿不到」处理，不许把空当成功。
    """
    node = shutil.which("node") or shutil.which("node.exe")
    cli = _cli_path()
    if not (node and cli):
        return {}
    work = cwd or (Path(config.DATA_DIR) / "tmp")
    work.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run([node, str(cli)] + args, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              cwd=str(work))
    except (OSError, subprocess.SubprocessError):
        return {}
    for line in reversed(proc.stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return {}


def _browse_files(fid: str, cli: Path) -> list[dict]:
    """直接列网盘某个目录（--parent-fid 是**网盘 fid**，不是分享内的 fid）。

    为什么不只靠分享遍历：分享链接里的目录 fid 是分享自己的一套编号，
    同一个 `--pdir-fid` 落在两个体系里指的不是同一个目录。0.2.16 发版实测：
    包明明躺在「云海画布-分享版/windows安装包」里（size 一致），分享遍历却列
    出另一批历史文件并报「网盘里没有」。核对以网盘真实目录为准，分享遍历降级
    成「用户能不能点到」的二次确认。
    """
    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        return []
    # CLI 默认把查询结果写成 cwd/browse/*.jsonl，在仓库根跑就会多出一个目录
    # （open_source_check 的根目录白名单直接 P0）。把 cwd 指到数据目录下的 tmp。
    task_dir = Path(config.DATA_DIR) / "tmp"
    task_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([node, str(cli), "browse", "--parent-fid", fid, "--all"],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180, cwd=str(task_dir))
    out: list[dict] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        payload = data.get("data") or {}
        for item in payload.get("file_list") or payload.get("files") or []:
            if isinstance(item, dict) and item.get("filename"):
                out.append(item)
    return out


def check_share(cfg: dict) -> list[str]:
    win = cfg.get("windows") or {}
    url = distribution.build_link(win)
    if not url:
        return ["配置里没有可用的 share_url"]
    cli = _cli_path()
    if not cli:
        print("  （本机没有夸克 CLI，跳过网盘核对；装好 skill 或设 QUARK_CLI 后再跑）")
        return []

    latest = win.get("latest") or {}
    name = str(latest.get("file") or "")
    problems: list[str] = []

    # 1) 网盘目录直读：folder_fid 就是上传落点，先看这里最准
    fid = str(_load_publish().get("folder_fid") or "").strip()
    if fid:
        try:
            direct = _browse_files(fid, cli)
        except Exception as exc:  # noqa: BLE001
            print(f"  （网盘目录直读跳过：{exc}）")
            direct = []
        if direct:
            print(f"  网盘目录里共 {len(direct)} 个文件")
            for item in sorted(direct, key=lambda f: str(f.get("filename") or "")):
                mark = "  ← 配置指的" if item.get("filename") == name else ""
                print(f"    {item.get('filename')}  {_mb(int(item.get('size') or 0))}{mark}")
            hit = next((f for f in direct if f.get("filename") == name), None)
            if hit:
                if latest.get("size") and int(hit.get("size") or 0) != int(latest["size"]):
                    problems.append(f"网盘里 {name} 大小 {hit.get('size')}，配置写 {latest['size']}")
                else:
                    print("  网盘目录          一致")
                return problems
            problems.append(f"网盘目录里没有 {name}")
        else:
            problems.append("网盘目录读不到内容（folder_fid 可能失效，重给一次 --folder-fid）")

    # 2) 分享遍历：目录直读没确认时才走，且只作补充（fid 体系不同，可能看错目录）
    try:
        files = _share_list(url, str(win.get("passcode") or ""), cli)
    except Exception as exc:  # noqa: BLE001 - 网络/登录/CLI 问题都只报告，不当失败
        print(f"  （分享遍历跳过：{exc}）")
        return problems

    print(f"  分享遍历看到 {len(files)} 个文件（口径可能与网盘目录不同，仅作参考）")
    hit = next((f for f in files if f.get("filename") == name), None)
    if hit:
        if latest.get("size") and int(hit.get("size") or 0) != int(latest["size"]):
            problems.append(f"分享里 {name} 大小 {hit.get('size')}，配置写 {latest['size']}")
        else:
            print("  分享遍历          见到同一个包")
            problems = [p for p in problems if "没有" not in p]
    return problems


PUBLISH_FILE = "publish.json"


def _publish_path() -> Path:
    """本机发布参数（发布目录、网盘目录 fid）。放数据目录，**不进仓库** ——
    盘符路径和 fid 都属于 R14 禁止入库的东西，这里只做「记住上次用的值」。"""
    return Path(config.DATA_DIR) / PUBLISH_FILE


def _load_publish() -> dict:
    try:
        data = json.loads(_publish_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_publish(conf: dict) -> None:
    target = _publish_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(conf, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def resolve_share_dir(explicit: str = "") -> Path | None:
    """本地发布目录：命令行 > TYC_SHARE_DIR > publish.json 里记下的。

    第一次用 `--share-dir` 指定后就记住了，之后 `--write` 不必再传。
    """
    raw = explicit.strip() or os.environ.get("TYC_SHARE_DIR", "").strip()
    if not raw:
        raw = str(_load_publish().get("share_dir") or "")
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_dir():
        raise SystemExit(f"发布目录不存在：{path}")
    conf = _load_publish()
    if str(path) != str(conf.get("share_dir") or ""):
        conf["share_dir"] = str(path)
        _save_publish(conf)
        print(f"  已记住发布目录       {path}")
    return path


def write_config(cfg: dict, share_dir: Path | None) -> int:
    """把当前版本的真实 size / sha256 / 时间写进配置，并把包复制到发布目录。

    顺序是「先有包再改配置」：产物不存在就直接失败，不允许配置指向一个没打出来的版本。
    """
    win = cfg.setdefault("windows", {})
    latest = win.setdefault("latest", {})
    old_version = str(latest.get("version") or "")
    old_file, old_size = str(latest.get("file") or ""), latest.get("size") or 0

    version = __version__
    name = f"YunHaiCanvas_{version}_x64-setup.exe"
    bundle = distribution.BUNDLE_DIR / name
    if not bundle.is_file():
        print(f"  本机没有产物         {bundle}")
        print("\n先跑 desktop/scripts/build_winexe.py，再写配置。")
        return 1
    size, digest = bundle.stat().st_size, _sha256(bundle)

    latest.update({
        "version": version, "file": name, "size": size,
        "sha256": digest, "released_at": time.strftime("%Y-%m-%d %H:%M"),
    })
    archive = [a for a in (win.get("archive") or []) if isinstance(a, dict)]
    if old_version and old_version != version and not any(str(a.get("version")) == old_version for a in archive):
        archive.insert(0, {"version": old_version, "file": old_file, "size": old_size})
    win["archive"] = archive

    target = distribution.path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"  配置已写入           {target}")
    print(f"  v{version}            {_mb(size)}  {digest[:12]}…")

    if share_dir:
        dst = share_dir / name
        if dst.is_file() and dst.stat().st_size == size and _sha256(dst) == digest:
            print(f"  发布目录已是最新     {dst}")
        else:
            shutil.copy2(bundle, dst)
            print(f"  已复制到发布目录     {dst}")
    return 0


ARCHIVE_DIR = "旧版本"


def _dir_fid(parent: str, name: str = ARCHIVE_DIR) -> str:
    """目标目录下某个子目录的 fid，没有就建一个。拿不到返回空串。"""
    cli = _cli_path()
    if cli:
        for item in _browse_files(parent, cli):
            if (str(item.get("filename") or "") == name
                    and str(item.get("file_type") or "") == "0"):
                return str(item.get("fid") or "")
    data = _cli_json(["create-folder", "--dir-path", name, "--parent-fid", parent])
    if data.get("code") == 0:
        return str((data.get("data") or {}).get("fid") or "")
    return ""


def _archive_cloud_file(parent: str, item: dict) -> bool:
    """把网盘上的一份旧包挪进「旧版本/」，为同名新包腾出正式名。

    为什么必须挪：夸克上传**不覆盖同名文件**，会把新包存成 `xxx(1).exe`
    （2026-11-28 发 0.2.38 实测）。CLI 又没有删文件的命令，只能先把旧的移走。
    """
    fid = str(item.get("fid") or "")
    if not fid:
        return False
    target = _dir_fid(parent)
    if not target:
        return False
    data = _cli_json(["move", fid, "--target-fid", target])
    return data.get("code") == 0


def _is_dupe_name(name: str, other: str) -> bool:
    """`xxx(1).exe` / `xxx(2).exe` 是不是 `name` 的同名残留（夸克上传不覆盖的产物）。

    只认「同一主名 + 纯数字括号后缀」：0.2.37 的 (1) 不该算作 0.2.38 的重名。
    """
    stem, _, tail = name.rpartition(".")
    stem = stem or name
    tail = "." + tail if tail else ""
    if not other.startswith(stem + "(") or not other.endswith(")" + tail):
        return False
    return other[len(stem) + 1:len(other) - 1 - len(tail)].isdigit()


def _same_name_dupes(fid: str, name: str) -> list[dict]:
    """同名但带 `(1)` `(2)` 后缀的残留。"""
    return [item for item in _browse_files(fid, _cli_path())
            if _is_dupe_name(name, str(item.get("filename") or ""))]


def upload_to_cloud(bundle: Path) -> int:
    """把包推到夸克网盘的分享源目录。fid 由 `--folder-fid` 首次给，之后记住。

    上传前先看目标目录：同名且尺寸一致就跳过（重复跑不产生第二份）；同名但尺寸
    不同就先把旧的挪进 `旧版本/`，再传 —— 否则夸克会存成 `名字(1).exe`，配置指的
    正式名还是旧包，`--share` 立刻报大小对不上。
    """
    conf = _load_publish()
    fid = str(conf.get("folder_fid") or "").strip()
    node = shutil.which("node") or shutil.which("node.exe")
    cli = _cli_path()
    if not fid:
        print("  （没有网盘目录 fid，跳过上传：首次加 --folder-fid 指定）")
        return 1
    if not (node and cli):
        print("  （找不到 node 或夸克 CLI，跳过上传）")
        return 1

    size = bundle.stat().st_size
    existing = _browse_files(fid, cli)
    same = next((f for f in existing if str(f.get("filename") or "") == bundle.name), None)
    if same and int(same.get("size") or 0) == size:
        print(f"  上传                跳过：网盘已有同名同尺寸的包  {bundle.name}")
        return 0
    if same:
        if _archive_cloud_file(fid, same):
            print(f"  旧包已挪到 {ARCHIVE_DIR}/    {bundle.name}"
                  f"（{_mb(int(same.get('size') or 0))}）")
        else:
            print(f"  同名旧包没挪走，上传会变成 {bundle.name[:-4]}(1).exe —— "
                  f"建议手动清一下网盘再传")

    proc = subprocess.run([node, str(cli), "upload", str(bundle), "--parent-fid", fid],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=1800)
    for line in reversed(proc.stdout.splitlines()):
        if not line.strip().startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        # 成功行长这样：{"code":0,"msg":"成功","action":"upload","type":"result"}
        # 注意 action 是 "upload" 不是 "result" —— 第一版按 action 判断，把成功的上传
        # 误报成「没返回结果行」（0.2.12 踩过：包已经传上去了，脚本却 return 1）。
        if "code" in data and "result" in (data.get("type"), data.get("action")):
            print(f"  上传                 {data.get('msg')}  {bundle.name}")
            if data.get("code") == 0:
                dupes = _same_name_dupes(fid, bundle.name)
                if dupes:
                    print(f"  注意：网盘里还有 {len(dupes)} 份重名包"
                          f"（{dupes[0].get('filename')} 等），正式名不一定指向新包；"
                          f"把它们挪进 {ARCHIVE_DIR}/ 或删掉")
            return 0 if data.get("code") == 0 else 1
    print("  （上传没有返回结果行，加 --verbose 看细节）")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="核对安装包分发配置")
    parser.add_argument("--share", action="store_true", help="顺带查网盘共享目录（需要夸克 CLI）")
    parser.add_argument("--ensure", action="store_true", help="把默认配置落成文件再核对")
    parser.add_argument("--write", action="store_true", help="把当前版本的大小/sha256 写进配置")
    parser.add_argument("--share-dir", default="", help="本地发布目录（首次给出后会被记住）")
    parser.add_argument("--upload", action="store_true", help="顺带把安装包传到夸克网盘")
    parser.add_argument("--folder-fid", default="", help="网盘分享源目录的 fid（首次给出后会被记住）")
    args = parser.parse_args()

    if args.ensure:
        path = distribution.ensure_file()
        print(f"配置文件：{path}")

    if args.folder_fid.strip():
        conf = _load_publish()
        conf["folder_fid"] = args.folder_fid.strip()
        _save_publish(conf)
        print(f"已记住网盘目录 fid     {args.folder_fid.strip()}")

    cfg = distribution.load()
    if args.write:
        print("写入发布配置")
        share_dir = resolve_share_dir(args.share_dir)
        code = write_config(cfg, share_dir)
        if code:
            return code
        if args.upload:
            code = upload_to_cloud(distribution.BUNDLE_DIR / f"YunHaiCanvas_{__version__}_x64-setup.exe")
            if code:
                return code
        print()
        cfg = distribution.load()  # 写完重新读，核对针对刚落盘的值

    print("配置 vs 本机")
    problems = check_local(cfg)

    if args.share:
        print("配置 vs 网盘")
        problems += check_share(cfg)

    if problems:
        print("\n没对上：")
        for item in problems:
            print(f"  ✗ {item}")
        return 1
    print("\n全部对得上。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
