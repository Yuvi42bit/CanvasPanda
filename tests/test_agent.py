"""Agent and brief tests with a scripted model instead of OpenRouter."""

import json
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import agent, db
from canvaspanda.brain import BrainError
from canvaspanda.brief import brief_text, build_brief


def day(offset):
    return (datetime.now(timezone.utc) + timedelta(days=offset)).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed(conn):
    """A small made-up parsed.db."""
    with conn:
        db.save_course(conn, {"course_id": 1, "official_name": "Biology", "course_code": "B"}, ["bio"], day(0))
        db.save_course(conn, {"course_id": 2, "official_name": "AP US History", "course_code": "H"}, ["apush"], day(0))
        db.set_last_synced(conn, 1, day(0))

        def add(kind, n, course, name, text, posted, **extra):
            db.save_item(conn, kind, {
                "id": f"{kind}_{n}", "canvas_id": n, "course_id": course, "name": name,
                "body_text": text, "body_html": "", "content_hash": "x",
                "posted_at": day(posted), "updated_at": day(posted), **extra})
            db.add_bot_entry(conn, kind, f"{kind}_{n}", "class", name)

        add("assignment", 1, 1, "Cell Lab", "Write up the osmosis lab.", -3, due_at=day(2))
        add("assignment", 2, 1, "Reading Log", "Log your reading.", -40)
        add("assignment", 3, 2, "DBQ Draft", "Draft the essay.", -9, due_at=day(-2))
        add("assignment", 4, 2, "Old Quiz", "", -50, due_at=day(-40))
        add("assignment", 5, 2, "Finished", "", -5, due_at=day(3))
        add("assignment", 6, 2, "Gone", "", -5, due_at=day(3), removed_at=day(0))
        db.update_flags(conn, "assignment_5", {"done": True})
        add("announcement", 1, 2, "Week 12", "See the attached packet.", -1)
        add("announcement", 2, 2, "Welcome", "Hello class.", -30)
        db.save_attachments(conn, "announcement_1", [{
            "canvas_file_id": 9, "filename": "packet.pdf", "sha256": "s", "status": "parsed",
            "extracted_text": "Homework: answer questions 1-5 on Reconstruction, due Friday."}])


class ScriptedBrain:
    context_chars = None
    local = False

    def __init__(self, *answers):
        self.answers, self.seen, self.tools = list(answers), [], []

    def complete(self, messages, tools=None, tool_choice="auto"):
        self.seen.append((list(messages), tool_choice))
        self.tools.append(tools)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def call(name, **args):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def say(text):
    return {"role": "assistant", "content": text}


class AgentTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = mock.patch.object(db, "DATA_DIR", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.conn = db.connect_parsed()
        self.addCleanup(self.conn.close)
        seed(self.conn)
        build_brief()

    def tool(self, name, **args):
        return agent.run_tool(self.conn, name, json.dumps(args))

    def test_brief(self):
        with closing(db.connect_brief()) as brief:
            text = brief_text(brief)
        self.assertIn("[assignment_1] Cell Lab | due ", text)
        self.assertIn("Reading Log | due date not set", text)
        self.assertNotIn("Gone", text)
        self.assertNotIn("osmosis", text)

    def test_upcoming(self):
        work = self.tool("get_upcoming_work")
        self.assertEqual([i["name"] for i in work["due"]], ["Cell Lab"])
        self.assertEqual([i["name"] for i in work["no_due_date"]], ["Reading Log"])
        self.assertEqual([i["name"] for i in work["overdue_last_14_days"]], ["DBQ Draft"])
        self.assertEqual(work["older_overdue_count"], 1)
        news = work["announcements_last_7_days"]
        self.assertEqual([i["name"] for i in news], ["Week 12"])
        self.assertIn("questions 1-5", news[0]["files"][0]["text"])
        self.assertEqual(self.tool("get_upcoming_work", course="bio")["announcements_last_7_days"], [])

    def test_search(self):
        found = self.tool("search_items", query="reconstruction homework")
        self.assertEqual([r["id"] for r in found["results"]], ["announcement_1"])
        self.assertIn("Reconstruction", found["results"][0]["snippet"])
        self.tool("update_bot_flags", id="assignment_1", add_tags=["partner"])
        self.assertEqual(self.tool("search_items", query="partner")["results"][0]["name"], "Cell Lab")

    def test_flags(self):
        self.tool("update_bot_flags", id="assignment_1", add_tags=["a", "b"], add_note="one")
        out = self.tool("update_bot_flags", id="assignment_1", done=True, remove_tags=["a"],
                        add_note="two", priority="high")
        self.assertEqual(out["bot_flags"],
                         {"done": True, "priority": "high", "tags": ["b"], "note": "one\ntwo"})
        out = self.tool("update_bot_flags", id="assignment_1", replace_note="")
        self.assertEqual(out["bot_flags"]["note"], "")
        for bad in ({"id": "assignment_99", "done": True}, {"id": "assignment_1", "done": "yes"},
                    {"id": "assignment_1"}, {"nope": 1}):
            self.assertIn("error", self.tool("update_bot_flags", **bad))
        self.assertIn("error", self.tool("rm_rf"))

    def test_loop(self):
        brain = ScriptedBrain(call("read_items", ids=["assignment_1"]), say("Osmosis lab."))
        bot = agent.Agent(brain)
        self.assertEqual(bot.chat("cell lab?"), {"reply": "Osmosis lab.", "tools_used": ["read_items"]})
        system = brain.seen[0][0][0]["content"]
        self.assertIn("You are CanvasPanda", system)
        self.assertIn("DBQ Draft", system)
        self.assertIn("osmosis", brain.seen[1][0][-1]["content"])

        before = list(bot.history)
        brain.answers = [BrainError("down")]
        with self.assertRaises(BrainError):
            bot.chat("hi")
        self.assertEqual(bot.history, before)

    def test_loop_ends(self):
        brain = ScriptedBrain(call("get_upcoming_work"))
        agent.Agent(brain).chat("loop")
        self.assertEqual(len(brain.seen), agent.MAX_TOOL_ROUNDS + 1)
        self.assertEqual(brain.seen[-1][1], "none")

    def test_web_search_is_only_for_openrouter_and_one_round(self):
        found = {**call("get_upcoming_work"), "annotations": [
            {"type": "url_citation", "url_citation": {"url": "https://a.org/x", "content": "long"}}]}
        brain, heard = ScriptedBrain(found, say("ok")), []
        bot = agent.Agent(brain)
        bot.chat("hi", on_message=lambda m: heard.append("annotations" in m))
        self.assertEqual([agent.WEB_SEARCH in t for t in brain.tools], [True, False])
        self.assertEqual(heard, [True, False])
        self.assertNotIn("annotations", json.dumps(bot.history))
        self.assertIn("Web search:", brain.seen[0][0][0]["content"])

        brain = ScriptedBrain(say("ok"))
        brain.local = True
        agent.Agent(brain).chat("hi")
        self.assertNotIn(agent.WEB_SEARCH, brain.tools[0])
        self.assertNotIn("Web search:", brain.seen[0][0][0]["content"])


if __name__ == "__main__":
    unittest.main()
