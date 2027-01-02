"""The calendar, and fitting a conversation into a small model."""

import json
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import agent, cli, db, planner
from canvaspanda.brief import brief_text, build_brief, now_local
from tests.test_agent import seed


class PlannerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = mock.patch.object(db, "DATA_DIR", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.conn = db.connect_parsed()
        self.addCleanup(self.conn.close)
        seed(self.conn)
        self.today = now_local().date()

    def tool(self, name, **arguments):
        return agent.run_tool(self.conn, name, json.dumps(arguments))

    def day(self, n=0):
        return (self.today + timedelta(days=n)).isoformat()

    def test_add_change_delete(self):
        entry = {"title": "Essay  outline", "date": self.day(), "time": "4 PM", "kind": "todo"}
        added = self.tool("update_calendar", add=[entry])["added"][0]
        self.assertEqual((added["title"], added["time"], added["done"]), ("Essay outline", "4:00 PM", False))
        self.assertEqual(self.tool("update_calendar", add=[entry])["added"][0]["id"], added["id"])
        changed = self.tool("update_calendar", change={"id": added["id"], "done": True, "time": ""})
        self.assertEqual((changed["changed"]["done"], changed["changed"]["time"]), (True, None))
        self.tool("update_calendar", delete_id=added["id"])
        self.assertIn("error", self.tool("update_calendar", delete_id=added["id"]))

    def test_mistakes_add_nothing(self):
        good = {"title": "A", "date": self.day(), "kind": "todo"}
        for bad in ({"date": "Friday"}, {"time": "noonish"}, {"title": " "}, {"kind": "party"}):
            self.assertIn("error", self.tool("update_calendar", add=[good, {**good, **bad}]))
        self.assertIn("error", self.tool("update_calendar"))
        self.assertIn("error", self.tool("update_calendar", change={"id": 1, "day; --": "x"}))
        self.assertIn("error", self.tool("update_calendar", change={"id": 1, "done": "false"}))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM bot.calendar").fetchone()[0], 0)

    def test_view_has_canvas_work_and_left_overs(self):
        self.tool("update_calendar", add=[
            {"title": "Yesterday", "date": self.day(-1), "kind": "todo"},
            {"title": "Old game", "date": self.day(-1), "kind": "event"},
            {"title": "Later", "date": self.day(1), "kind": "todo"}])
        week = self.tool("get_calendar")
        self.assertEqual(len(week["days"]), 7)
        self.assertEqual([e["title"] for e in week["left_over"]], ["Yesterday"])
        due = [d["name"] for day in week["days"] for d in day["due_on_canvas"]]
        self.assertEqual(sorted(due), ["Cell Lab", "Finished"])

    def test_reminders_come_once_and_on_time(self):
        now = datetime.now().astimezone().replace(hour=15, minute=0)
        with mock.patch.object(planner, "now_local", lambda: now):
            planner.add(self.conn, [
                {"kind": "reminder", "title": t, "date": (now.date() + timedelta(days=d)).isoformat(), "time": at}
                for t, d, at in (("now", 0, "15:00"), ("later", 0, "15:01"), ("all day", 0, None),
                                 ("missed", -1, "23:00"), ("tomorrow", 1, "08:00"))])
            due = {e["title"] for e in planner.take_due_reminders(self.conn)}
            self.assertEqual(due, {"now", "all day", "missed"})
            self.assertEqual(planner.take_due_reminders(self.conn), [])

    def test_todo_command(self):
        self.tool("update_calendar", add=[
            {"title": "Print lab", "date": self.day(), "time": "17:00", "kind": "reminder"}])
        console = cli.Console()
        console.command("/todo")
        title, lines, _ = console.events.get()[1]
        self.assertIn("Today", title)
        self.assertEqual(lines[0][0], "[ ] Print lab · 5:00 PM · reminder")

    def test_small_model_gets_less(self):
        build_brief(self.conn)
        with closing(db.connect_brief()) as brief:
            short = brief_text(brief, days=7)
        self.assertIn("Cell Lab", short)
        self.assertNotIn("Old Quiz", short)
        self.assertIn("older ones are left out", short)

        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "old" * 2000},
                    {"role": "assistant", "content": "a"}, {"role": "user", "content": "new"},
                    {"role": "tool", "content": "x" * 50_000}]
        room = 20_000
        fitted = agent._fit(messages, 2, room)
        self.assertEqual([m["role"] for m in fitted], ["system", "user", "tool"])
        self.assertLess(len(json.dumps(fitted)) + len(json.dumps(agent.TOOL_SPECS)), room + 200)
        self.assertIn("not read", fitted[-1]["content"])
        self.assertEqual(len(messages[-1]["content"]), 50_000)
        self.assertIs(agent._fit(messages, 2, None), messages)


if __name__ == "__main__":
    unittest.main()
