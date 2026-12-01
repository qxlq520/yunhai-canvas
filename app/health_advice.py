# -*- coding: utf-8 -*-
"""体检结论的文案层：每类问题 → 用户能照着做的步骤 + 能直接粘给 AI 的说明。

单独一份的理由：判定（`workflow_health.py`）是逻辑，措辞是产品。
两者混在一起时，改一句提示要通读检查代码，加一个检查项又要重排文案。

**路径要么给得出、要么不写**：`.env`、工作流文件、`models` 子目录都是真实位置；
ComfyUI 的 `custom_nodes` 绝对路径程序拿不到（它不告诉客户端装在哪），所以只写
「<ComfyUI 安装目录>/custom_nodes」并让 AI 按用户实际安装位置补全。
"""
from __future__ import annotations

from . import config

LEVELS = {"ok": 0, "warn": 1, "error": 2}

# 模型文件输入 → ComfyUI 的 models 子目录。只用于「该放哪」这句提示；
# 猜不到就不写，不编一个目录让用户去放。
MODEL_DIRS = {
    "ckpt_name": "models/checkpoints",
    "unet_name": "models/diffusion_models（旧版是 models/unet）",
    "clip_name": "models/text_encoders（旧版是 models/clip）",
    "clip_name1": "models/text_encoders（旧版是 models/clip）",
    "clip_name2": "models/text_encoders（旧版是 models/clip）",
    "clip_name3": "models/text_encoders（旧版是 models/clip）",
    "vae_name": "models/vae",
    "lora_name": "models/loras",
    "control_net_name": "models/controlnet",
    "upscale_model": "models/upscale_models",
    "model_name": "models/clip_vision",
    "style_model_name": "models/style_models",
    "gligen_name": "models/gligen",
}

# 占位符 → `.env` 键。没配映射时导入能过、提交才报，用户看到的是
# 「placeholder 没有映射」这种不知道去哪改的话。这里把落点直接写出来。
PLACEHOLDER_ENV = {
    "h3-base-model.safetensors": "SIMPLE_MODEL_H3_UNET",
    "h3-single-unit-model.safetensors": "SIMPLE_MODEL_H3_UNET_SINGLE",
    "h3-text-encoder.safetensors": "SIMPLE_MODEL_H3_TEXT_ENCODER",
}


def item(code: str, level: str, title: str, detail: str, *, fixable: bool = False,
         fix_kind: str = "guide", steps: list[str] | None = None,
         paths: list[str] | None = None, ai_prompt: str = "",
         action: dict | None = None) -> dict:
    return {"code": code, "level": level, "title": title, "detail": detail,
            "fixable": bool(fixable), "fix_kind": fix_kind if fixable else "none",
            "steps": [str(s) for s in (steps or [])],
            "paths": [str(p) for p in (paths or [])],
            "ai_prompt": ai_prompt, "action": action or {}}


def all_ok() -> dict:
    return item("all_ok", "ok", "可以跑", "节点齐、模型齐，最近一次执行也没有卡住。")


def unknown_model(mid: str) -> dict:
    return item("unknown_model", "error", "没有这个应用",
                "目录里找不到 %s，可能已撤下。" % mid)


def external_ok() -> dict:
    return item("external_app", "ok", "云端 / 外部接口应用",
                "这条应用走厂商接口，不依赖本地节点与权重，无需体检。")


def no_workflow() -> dict:
    return item("workflow_missing", "error", "这条应用没有工作流",
                "目录条目里没有 workflow 字段，跑不了。",
                steps=["撤下这条应用后重新导入一次工作流"])


def workflow_missing(name: str, wf_path: str) -> dict:
    return item("workflow_missing", "error", "工作流文件不见了",
                "目录里登记的是 %s，磁盘上找不到。" % name,
                steps=["从备份恢复该文件，或撤下这条应用后重新导入"],
                paths=[wf_path])


def workflow_broken(name: str, wf_path: str, error: str) -> dict:
    return item("workflow_broken", "error", "工作流文件读不出来",
                "%s：%s" % (name, error),
                steps=["在 ComfyUI 里用「导出（API 格式）」重新导出一份，再导入替换"],
                paths=[wf_path])


def executor_ok(executor: dict) -> dict:
    return item("executor_ok", "ok", "执行端可用",
                "ComfyUI 在线（%s），读到 %d 个节点。" % (
                    executor.get("base") or "地址未知", int(executor.get("nodes") or 0)))


def executor_down(executor: dict) -> dict:
    base = executor.get("base") or ""
    return item(
        "executor_down", "warn", "连不上 ComfyUI 执行端",
        "体检需要执行端返回节点表与模型清单，现在没连上：%s" % (
            executor.get("error") or "没有配置执行端"),
        steps=[
            "确认 ComfyUI 已启动（浏览器打开 %s 能进界面）" % (base or "执行端地址"),
            "如果地址不对：设置 → 执行端 / 渠道，换成实际端口（默认 8188）",
            "改完点「重新检查」；这一条不影响画布编辑，只影响能不能出片",
        ],
        paths=[base],
        ai_prompt=("我的云海画布连不上 ComfyUI 执行端：%s。"
                   "请告诉我怎么排查：1) 端口是否被占用或改过；2) 服务是否只监听 127.0.0.1；"
                   "3) Windows 上用哪些命令确认（给具体命令）；"
                   "4) 如果 ComfyUI 在另一台机器上，云海的渠道地址该怎么填。"
                   % (base or "（未配置）")))


def node_missing(missing: list[str], executor: dict, wf_path: str) -> dict:
    shown = "、".join(missing[:10]) + ("（共 %d 个）" % len(missing) if len(missing) > 10 else "")
    base = executor.get("base") or "执行端地址"
    return item(
        "node_missing", "error", "缺 %d 个节点包" % len(missing),
        "执行端不认这些节点：%s" % shown,
        steps=[
            "点下面「复制给 AI」，把这段发给任意 AI，它会按你的节点逐个给安装步骤",
            "或手动：进 ComfyUI 安装目录 → custom_nodes，用 git clone 装上面对应的仓库",
            "装完重启 ComfyUI，回到这里点「重新检查」",
            "验证：浏览器打开 %s/object_info，搜上面任意一个节点名，能搜到就装好了" % base,
        ],
        paths=["<ComfyUI 安装目录>/custom_nodes", wf_path],
        ai_prompt=(
            "我在用「云海画布」跑一份 ComfyUI 工作流，执行端报缺节点。请帮我装齐。\n\n"
            "执行端：%s（读到 %d 个节点）\n工作流文件：%s\n缺的节点 class_type：\n%s\n\n"
            "请按这个格式回答：\n"
            "1. 每个 class_type 属于哪个自定义节点包（给仓库地址）；\n"
            "2. Windows 下逐步安装：进 custom_nodes → git clone 或下载解压 → 装 requirements → 重启；\n"
            "3. 装完怎么验证（/object_info 里搜 class_type）；\n"
            "4. 如果某个节点根本找不到来源，告诉我可以用哪个已装节点替代。"
            % (executor.get("base") or "（地址未知）", int(executor.get("nodes") or 0),
               wf_path, "\n".join("- " + name for name in missing[:30]))))


def model_missing(missing: list[dict], executor: dict, wf_path: str) -> dict:
    lines = ["%s.%s = %s" % (row["node"], row["input"], row["value"]) for row in missing[:10]]
    dirs = sorted({row["dir"] for row in missing if row.get("dir")})
    near = ["%s 上相近的文件：%s" % (row["value"], "、".join(row["near"])) for row in missing
            if row.get("near")]
    return item(
        "model_missing", "error", "缺 %d 个模型文件" % len(missing),
        "执行端找不到这些权重：\n" + "\n".join(lines) + ("\n" + "\n".join(near) if near else ""),
        steps=[
            "点「复制给 AI」：这段带上节点号、文件名、该放哪个目录，AI 能直接给下载与放置步骤",
            "手动：把文件放到 ComfyUI 安装目录下的 %s" % ("、".join(dirs) or "models 对应子目录"),
            "文件名要与工作流里写的一字不差（含子目录层级；反斜杠要改成斜杠）",
            "放好不用重启 ComfyUI，回来点「重新检查」",
        ],
        paths=list(dirs) + [wf_path],
        ai_prompt=(
            "我在用「云海画布」跑一份 ComfyUI 工作流，执行端报缺模型文件。\n\n"
            "执行端：%s\n工作流文件：%s\n缺的文件（节点.输入 = 值）：\n%s\n%s\n"
            "请告诉我：\n"
            "1. 每个文件的标准名称与获取途径（官方仓库 / HuggingFace / 网盘，给具体链接）；\n"
            "2. 放到 ComfyUI 安装目录下哪个子目录（按工作流里写的路径推出相对位置）；\n"
            "3. 如果只是写法不同（反斜杠 vs 斜杠、多了子目录），应该改成什么值；\n"
            "4. 找不到同名文件时，哪些替代权重能用、需要改哪些节点参数。"
            % (executor.get("base") or "（地址未知）", wf_path,
               "\n".join("- " + line for line in lines),
               ("\n" + "\n".join("- " + line for line in near)) if near else "")))


def required_missing(rows: list[dict], wf_path: str, writable: bool) -> dict:
    lines = ["%s（%s）.%s" % (row["node"], row["class_type"], row["input"]) for row in rows[:10]]
    return item(
        "required_missing", "error", "缺 %d 个必填输入" % len(rows),
        "节点类要求填写、图里没有、也没有默认值可补：\n" + "\n".join(lines),
        fixable=writable, fix_kind="auto" if writable else "guide",
        steps=(["点下面「一键修复」：给这些输入补上默认值并写回工作流文件（原文件先进回收目录）"]
               if writable else
               ["这条工作流是随程序发布的内置模板，不改文件：提交时会自动补默认值",
                "如果提交仍报缺，说明该输入在节点声明里没有默认值——在 ComfyUI 里给这个节点填一个值再重新导出"]),
        paths=[wf_path],
        ai_prompt=(
            "我的 ComfyUI 工作流提交时报「Required input is missing」，这些输入在节点声明里"
            "没有默认值：\n%s\n工作流文件：%s\n\n请告诉我：1) 这些输入分别是什么用途、"
            "安全的填法是什么；2) 在 ComfyUI 界面里怎么给它们赋值并重新导出（API 格式）；"
            "3) 如果它们应该连到别的节点，正确的连线是什么。"
            % ("\n".join("- " + line for line in lines), wf_path)),
        action={"type": "fill_defaults"} if writable else {})


def placeholder_unmapped(rows: list[dict], wf_path: str) -> dict:
    lines = ["%s.%s = %s → .env 的 %s" % (r["node"], r["input"], r["value"], r["env"])
             for r in rows[:10]]
    names = sorted({r["value"] for r in rows})
    env_path = config.HOME_ROOT / ".env"
    return item(
        "placeholder_unmapped", "error", "模型名还是占位符（没配映射）",
        "这些值是模板占位符，本机 .env 里没配对应的真实文件名：\n" + "\n".join(lines),
        steps=[
            "打开程序数据目录下的 .env（下面给了路径），在 SIMPLE_MODEL_MAP 里加一行："
            "{\"占位符\":\"真实文件名.safetensors\"}",
            "h3-base-model / h3-text-encoder 这几个有专用键，见 .env 里的注释",
            "保存后不用重启，回这里点「重新检查」",
        ],
        paths=[str(env_path), wf_path],
        ai_prompt=(
            "我在用「云海画布」，工作流里的模型名是占位符，.env 里没配映射，所以提交会报错。\n\n"
            "占位符：%s\n工作流文件：%s\n.env 路径：%s\n\n"
            "请告诉我：1) SIMPLE_MODEL_MAP 的正确写法（给完整一行，注意 Windows 路径转义）；"
            "2) 我本机 ComfyUI 里这些模型实际叫什么、怎么查（/object_info 里对应输入）；"
            "3) 改完怎么验证映射生效。" % ("、".join(names), wf_path, env_path)))
