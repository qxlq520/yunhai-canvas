# -*- coding: utf-8 -*-
"""技能执行器（skill_executor）的纯函数用例。

覆盖「Agent 自动调用 skill」这条链路的关键契约：
  * 内置技能注册与 OpenAI function 形状（安全函数名 + 反向解析）；
  * prompt-only 技能执行返回 guidance（主模型按配方产出，不嵌套调模型）；
  * 生成类技能在缺参时明确报错；
  * 文本协议 tool_call_of 能接住 skill.* / skill_* 名字；
  * native_tools 把技能工具合并进下发清单。

不联网、不依赖 ComfyUI：生成类只验证参数校验路径。
"""
from __future__ import annotations

import asyncio
import unittest

from app import agent_protocol as proto
from app import skill_executor as se
from app.agent_providers import openai_http


def _agent(**caps) -> dict:
    return {"id": "t", "type": "openai-http",
            "capabilities": {"read": True, "write": True, **caps},
            "models": ["test-model"]}


class RegistryTests(unittest.TestCase):
    def test_builtin_skills_registered(self):
        table = se.register_table()
        for name in ("image-gen", "video-gen", "canvas-read", "prompt-expand"):
            self.assertIn(f"skill.{name}", table, f"内置技能 skill.{name} 未注册")
            self.assertTrue(table[f"skill.{name}"]["executable"])

    def test_describe_uses_safe_function_names(self):
        tools = se.describe()
        names = [t["function"]["name"] for t in tools]
        self.assertIn("skill_image_gen", names)
        self.assertIn("skill_canvas_read", names)
        for name in names:
            # OpenAI function.name 只允许字母数字下划线
            self.assertRegex(name, r"^[A-Za-z0-9_]+$", f"函数名含非法字符：{name}")

    def test_resolve_round_trip(self):
        for sid in ("skill.image-gen", "skill.canvas-read", "skill.prompt-expand"):
            fn = se._safe_fn_name(sid)
            self.assertEqual(se.resolve(fn), sid)
            self.assertEqual(se.resolve(sid), sid)

    def test_unknown_skill_resolves_to_itself(self):
        self.assertEqual(se.resolve("skill.does-not-exist"), "skill.does-not-exist")
        self.assertIsNone(se.get("skill.does-not-exist"))


class ExecuteTests(unittest.TestCase):
    def _prompt_skill(self, **over) -> dict:
        row = {"id": "skill.test-recipe", "name": "测试配方",
               "prompt": "按测试配方的纪律写作，先数节拍再动笔。",
               "handler": "prompt", "capability": "text", "auto": True,
               "executable": True}
        row.update(over)
        return row

    def test_prompt_skill_returns_guidance(self):
        # 直接用配方对象测 guidance 语义：不依赖用户技能库里有没有导入某条技能。
        result = asyncio.run(se._run_prompt_skill(
            self._prompt_skill(), {"text": "少年在雨夜奔跑。"}, _agent(), ""))
        self.assertTrue(result["ok"])
        self.assertEqual(result["kind"], "guidance")
        guidance = result["data"]["guidance"]
        self.assertIn("技能配方", guidance)
        self.assertIn("先数节拍再动笔", guidance)
        self.assertIn("少年在雨夜奔跑", guidance)

    def test_prompt_skill_requires_text(self):
        with self.assertRaises(se.SkillError):
            asyncio.run(se._run_prompt_skill(
                self._prompt_skill(), {}, _agent(), ""))

    def test_prompt_expand_builtin_returns_guidance(self):
        result = asyncio.run(se.execute(
            "skill.prompt-expand", {"text": "一只猫", "target": "image"},
            _agent(), ""))
        self.assertTrue(result["ok"])
        self.assertEqual(result["kind"], "guidance")
        self.assertIn("一只猫", result["data"]["guidance"])

    def test_image_gen_requires_prompt(self):
        with self.assertRaises(se.SkillError):
            asyncio.run(se.execute("skill.image-gen", {}, _agent(), ""))

    def test_canvas_read_requires_canvas(self):
        with self.assertRaises(se.SkillError):
            asyncio.run(se.execute("skill.canvas-read", {}, _agent(), "no-such-canvas"))

    def test_unknown_skill_raises(self):
        with self.assertRaises(se.SkillError):
            asyncio.run(se.execute("skill.nope", {}, _agent(), ""))


class ProtocolTests(unittest.TestCase):
    def test_tool_call_accepts_skill_names(self):
        got = proto.tool_call_of('{"tool": "skill.pipe-h3-storyboard", "args": {"text": "x"}}')
        self.assertIsNotNone(got, "文本协议没接住 skill.* 调用")
        self.assertEqual(got[0], "skill.pipe-h3-storyboard")

    def test_tool_call_accepts_safe_names(self):
        got = proto.tool_call_of('{"name": "skill_image_gen", "args": {"prompt": "cat"}}')
        self.assertIsNotNone(got, "文本协议没接住 skill_* 调用")

    def test_tool_call_still_rejects_unknown_names(self):
        self.assertIsNone(proto.tool_call_of('{"tool": "foo.bar", "args": {}}'))


class NativeToolsTests(unittest.TestCase):
    def test_skills_merged_into_native_tools(self):
        names = [t["function"]["name"] for t in openai_http.native_tools(_agent())]
        self.assertIn("skill_image_gen", names)
        self.assertIn("skill_canvas_read", names)

    def test_native_tools_off_by_flag(self):
        agent = _agent()
        agent["native_tools"] = False
        self.assertEqual(openai_http.native_tools(agent), [])


class SkillsRouteTests(unittest.TestCase):
    def test_list_skills_route_shape(self):
        from app import routes_agent
        box = routes_agent.list_skills()
        self.assertIn("skills", box)
        self.assertGreater(len(box["skills"]), 0)
        self.assertEqual(box["auto_count"],
                         sum(1 for r in box["skills"] if r["auto"]))
        # 至少要有内置可执行技能，且每行字段齐全
        ids = [row["id"] for row in box["skills"]]
        self.assertIn("skill.image-gen", ids)
        for row in box["skills"]:
            for key in ("id", "name", "desc", "capability", "auto", "builtin", "source"):
                self.assertIn(key, row)

    def test_list_skills_search_and_limit(self):
        from app import routes_agent
        hit = routes_agent.list_skills(q="image-gen")
        self.assertGreaterEqual(hit["total"], 1)
        for row in hit["skills"]:
            blob = f"{row['id']} {row['name']} {row['desc']}".lower()
            self.assertIn("image-gen", blob)
        capped = routes_agent.list_skills(limit=3)
        self.assertLessEqual(len(capped["skills"]), 3)
        self.assertGreaterEqual(capped["total"], len(capped["skills"]))


class NamedSkillContextTests(unittest.TestCase):
    """用户消息里点名技能时，完整配方要被补进上下文（系统提示只列名字）。"""

    def test_named_skill_injects_recipe(self):
        from app import routes_agent
        out = routes_agent._with_named_skills("", "请用 资产提取 技能处理这段剧本")
        self.assertIn("用户点名", out)
        self.assertIn("技能配方", out)

    def test_pinned_skill_injects_by_id(self):
        """前端技能选择器挂载的 id（skill.pipe-xxx / 裸 xxx）都认，标签是「用户挂载」。"""
        from app import routes_agent
        ctx = routes_agent._with_named_skills("", "帮我做分镜", ["skill.pipe-h3-storyboard"])
        self.assertIn("用户挂载", ctx)
        self.assertIn("技能配方", ctx)
        # 裸 id 同样命中；同一条技能不会既「挂载」又「点名」重复注入
        both = routes_agent._with_named_skills("", "用 h3-storyboard 做分镜", ["h3-storyboard"])
        self.assertIn("用户挂载", both)
        self.assertEqual(both.count("用户挂载"), 1)
        # 不存在的 id 不炸：没有正文可注入时原样返回
        ghost = routes_agent._with_named_skills("ctx", "你好", ["skill.pipe-nope"])
        self.assertEqual(ghost, "ctx")

    def test_unmentioned_keeps_context(self):
        from app import routes_agent
        ctx = "画布概览：3 个节点"
        self.assertEqual(routes_agent._with_named_skills(ctx, "你好"), ctx)

    def test_context_doc_does_not_dump_spare_bodies(self):
        """系统提示只列名字与说明：技能正文只在点名或调用技能工具时进入上下文。"""
        from app import agent_pipelines as ap
        ap.upsert_skill({"id": "zz-spare-recipe", "name": "备用配方",
                         "prompt": "只在点名时才该出现的正文"})
        try:
            doc = ap.context_doc()
            self.assertIn("备用配方", doc)
            self.assertNotIn("只在点名时才该出现的正文", doc)
        finally:
            ap.remove_skill("zz-spare-recipe")


if __name__ == "__main__":
    unittest.main()
