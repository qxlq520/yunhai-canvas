# -*- coding: utf-8 -*-
"""AI 流程配置（app/agent_pipelines.py）+ 确认卡解析（app/agent_protocol.ui.ask）。

这一层最容易出的两类错，都是「配置看起来生效了，其实没有」：

* 步骤里没填厂商，界面上显示成「未配置」，跑起来却用了某一家——来源说不清，
  出了问题没法追。所以 `resolve_engine` 必须同时给出 `source`；
* 删了技能但流程还引用它——下次打开就报错，用户不知道要改哪一步。
  所以删除时要顺手解绑。

确认卡则是另一个方向：模型给的 groups 是不可信输入，组数/项数不剪枝，
一张卡能比聊天记录还长。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if not os.environ.get("SIMPLE_HOME"):
    os.environ["SIMPLE_HOME"] = tempfile.mkdtemp(prefix="libtvs-pipelines-")

from app import agent_pipelines as ap  # noqa: E402
from app import agent_protocol as proto  # noqa: E402


class PipelineConfigTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(os.environ["SIMPLE_HOME"])
        self.home.mkdir(parents=True, exist_ok=True)
        # 修隔离：本模块的模块级 SIMPLE_HOME 只在「app 还没被导入」时起作用。
        # 若本模块在别的测试之后运行（同一个进程），config 已经按真实数据目录算好了，
        # 这里再 unlink+reset 就会**清空用户的技能库**（违反 R2 只增不毁）。
        # 所以路径不在临时 HOME 下时，临时把 ap.path 指到临时目录，tearDown 还原。
        self._real_path = ap.path
        if str(ap.path()).lower().startswith(str(self.home).lower()) is False:
            temp_file = self.home / "agent_pipelines.json"

            def _temp_path():
                return temp_file

            ap.path = _temp_path  # type: ignore[assignment]
        if ap.path().is_file():
            ap.path().unlink()
        ap.reset()

    def tearDown(self):
        if ap.path().is_file():
            ap.path().unlink()
        if getattr(self, "_real_path", None) is not None:
            ap.path = self._real_path  # type: ignore[assignment]

    def test_builtin_flow_is_runnable(self):
        data = ap.public()
        ids = [row["id"] for row in data["pipelines"]]
        self.assertIn("script-film", ids)
        pipe = [row for row in data["pipelines"] if row["id"] == "script-film"][0]
        self.assertGreaterEqual(len(pipe["steps"]), 4)
        for step in pipe["steps"]:
            self.assertIn("resolved", step)
            self.assertIn(step["resolved"]["source"], ("step", "global", "auto", "none"))

    def test_step_engine_wins_over_global(self):
        ap.set_defaults({"provider": "", "model": ""})
        eng = ap.resolve_engine({"provider": "rh", "model": "qwen-image-2.1",
                                 "capability": "image"}, ap.load()["defaults"])
        self.assertEqual(eng["provider"], "rh")
        self.assertEqual(eng["model"], "qwen-image-2.1")
        self.assertEqual(eng["source"], "step")

    def test_global_default_is_labelled(self):
        eng = ap.resolve_engine({"capability": "image"},
                                {"provider": "rh", "model": "moonshape"})
        self.assertEqual(eng["source"], "global")
        self.assertEqual(eng["source_label"], "全局默认")

    def test_nothing_configured_reports_none_or_auto(self):
        eng = ap.resolve_engine({"capability": "image"}, {"provider": "", "model": ""})
        self.assertIn(eng["source"], ("auto", "none"))
        # 没配就是没配：不能凭空编一个 model 出来
        if eng["source"] == "none":
            self.assertEqual(eng["model"], "")

    def test_unknown_skill_is_rejected(self):
        with self.assertRaises(ap.ConfigError):
            ap.upsert_pipeline({"id": "p1", "name": "P", "steps": [
                {"id": "s1", "name": "S", "skill": "no-such-skill"}]})

    def test_unknown_provider_is_rejected(self):
        with self.assertRaises(ap.ConfigError):
            ap.upsert_pipeline({"id": "p2", "name": "P", "steps": [
                {"id": "s1", "name": "S", "provider": "ghost-provider"}]})

    def test_model_without_provider_is_rejected(self):
        with self.assertRaises(ap.ConfigError):
            ap.upsert_pipeline({"id": "p3", "name": "P", "steps": [
                {"id": "s1", "name": "S", "model": "some-model"}]})

    def test_duplicate_step_id_is_rejected(self):
        with self.assertRaises(ap.ConfigError):
            ap.upsert_pipeline({"id": "p4", "name": "P", "steps": [
                {"id": "s1", "name": "A"}, {"id": "s1", "name": "B"}]})

    def test_empty_steps_rejected(self):
        with self.assertRaises(ap.ConfigError):
            ap.upsert_pipeline({"id": "p5", "name": "P", "steps": []})

    def test_removing_skill_unbinds_steps(self):
        ap.upsert_pipeline({"id": "p6", "name": "P", "steps": [
            {"id": "s1", "name": "S", "skill": "concept-art"}]})
        self.assertEqual(ap.remove_skill("concept-art"), 1)
        saved = [row for row in ap.load()["pipelines"] if row["id"] == "p6"][0]
        self.assertEqual(saved["steps"][0]["skill"], "")
        self.assertEqual(ap.remove_skill("concept-art"), 0)

    def test_context_doc_lists_steps_and_engines(self):
        doc = ap.context_doc()
        self.assertIn("【AI 助手 · 流程配置", doc)
        self.assertIn("提取资产", doc)
        self.assertIn("引擎=", doc)

    def test_config_survives_reload(self):
        ap.upsert_skill({"id": "my-skill", "name": "我的技能", "prompt": "按我的风格写"})
        ap.upsert_pipeline({"id": "mine", "name": "我的流程", "steps": [
            {"id": "s1", "name": "一步", "skill": "my-skill"}]})
        again = ap.load()
        self.assertIn("mine", [row["id"] for row in again["pipelines"]])
        self.assertIn("my-skill", [row["id"] for row in again["skills"]])

    def test_editing_skill_keeps_its_position(self):
        """改技能不能把它挪到末尾。

        早先是「删掉旧的再 append」：用户改第一张卡保存，再打开页面第一张已经是
        别的技能，看起来像自己写的字被覆盖了。
        """
        before = [row["id"] for row in ap.load()["skills"]]
        first = before[0]
        ap.upsert_skill({"id": first, "name": "改过的名字", "prompt": "改过的配方"})
        after = ap.load()["skills"]
        self.assertEqual([row["id"] for row in after], before)
        row = [r for r in after if r["id"] == first][0]
        self.assertEqual(row["name"], "改过的名字")
        self.assertEqual(row["prompt"], "改过的配方")

    def test_new_skill_appends_to_the_end(self):
        before = [row["id"] for row in ap.load()["skills"]]
        ap.upsert_skill({"id": "zz-new", "name": "新技能", "prompt": "正文"})
        after = [row["id"] for row in ap.load()["skills"]]
        self.assertEqual(after, before + ["zz-new"])

    def test_editing_pipeline_keeps_its_position(self):
        for pid in ("p-a", "p-b"):
            ap.upsert_pipeline({"id": pid, "name": pid, "steps": [{"id": "s1", "name": "S"}]})
        ap.upsert_pipeline({"id": "p-a", "name": "改过的名字", "steps": [{"id": "s1", "name": "S"}]})
        rows = ap.load()["pipelines"]
        ids = [row["id"] for row in rows]
        self.assertLess(ids.index("p-a"), ids.index("p-b"), "改流程把它的位置挪了")
        self.assertEqual([r for r in rows if r["id"] == "p-a"][0]["name"], "改过的名字")

    def test_context_doc_lists_unattached_skills_by_name_only(self):
        """没挂到步骤的技能也要让助手知道存在，但不整段塞正文。"""
        ap.upsert_skill({"id": "spare-one", "name": "备用技能",
                         "prompt": "只在用户点名时照这个写"})
        doc = ap.context_doc()
        self.assertIn("还没挂到步骤", doc)
        self.assertIn("备用技能", doc)
        self.assertNotIn("只在用户点名时照这个写", doc,
                         "未挂载技能的正文不该进系统提示，否则上下文越滚越大")

    def test_public_exposes_text_limits(self):
        """页面要提示「助手只读前 N 字」，N 只有后端一份，不能前端另写。"""
        limits = ap.public()["limits"]
        self.assertEqual(limits["prompt"], ap.MAX_PROMPT)
        self.assertEqual(limits["context"], ap.SKILL_IN_CONTEXT)


class AskCardTests(unittest.TestCase):
    def _parse(self, block: str):
        parser = proto.ToolStreamParser()
        out = parser.feed("```agent-tool\n" + block + "\n```")
        out += parser.close()
        return [e for e in out if e.get("type") == "ask"]

    def test_ask_becomes_event_not_step(self):
        events = self._parse('{"tool": "ui.ask", "args": {"title": "确认", "groups": '
                             '[{"key": "assets", "label": "资产", "multi": true, "options": '
                             '[{"value": "a", "label": "A", "checked": true}]}]}}')
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "ask")
        self.assertEqual(events[0]["title"], "确认")
        self.assertEqual(events[0]["groups"][0]["options"][0]["label"], "A")
        self.assertTrue(events[0]["groups"][0]["multi"])

    def test_ask_is_pruned(self):
        groups = ",".join(
            '{"key": "g%d", "label": "G%d", "options": [%s]}' % (
                i, i, ",".join('{"value": "v%d", "label": "V%d"}' % (j, j) for j in range(20)))
            for i in range(8))
        events = self._parse('{"tool": "ui.ask", "args": {"title": "T", "groups": [%s]}}' % groups)
        self.assertEqual(len(events), 1)
        self.assertLessEqual(len(events[0]["groups"]), proto.MAX_ASK_GROUPS)
        self.assertLessEqual(len(events[0]["groups"][0]["options"]), proto.MAX_ASK_OPTIONS)

    def test_ask_without_options_is_dropped(self):
        events = self._parse('{"tool": "ui.ask", "args": {"title": "T", "groups": '
                             '[{"key": "x", "label": "X", "options": []}]}}')
        self.assertEqual(events[0]["groups"], [])

    def test_regular_tool_still_becomes_step(self):
        parser = proto.ToolStreamParser()
        out = parser.feed('```agent-tool\n{"tool": "node.list", "args": {"limit": 3}}\n```')
        out += parser.close()
        steps = [e for e in out if e.get("type") == "step"]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["tool"], "node.list")


if __name__ == "__main__":
    unittest.main()
