"""Class profiles: what may be learned, what may not, and when the bot sees it."""

import unittest
from unittest import mock

from tests.test_agent import AgentTest, ScriptedBrain, call, say

from canvaspanda import cli, db, profiles
from canvaspanda.brain import BrainError
from canvaspanda.brief import local_time

BIO, HISTORY = 1, 2
POSTS = ["assignment_3", "assignment_4", "announcement_1"]


def propose(*changes):
    return call("save_changes", changes=list(changes))


def add(fact, posts=POSTS, basis="pattern"):
    return {"action": "add", "fact": fact, "basis": basis, "post_ids": posts}


class ProfileTest(AgentTest):
    def facts(self, course_id=HISTORY):
        return [f["fact"] for f in profiles.get_profile(self.conn, course_id)]

    def learn(self, *changes):
        """Study History with these proposals. Biology gets none."""
        with self.conn:
            self.conn.execute("DELETE FROM bot.studied_posts")
        return profiles.learn(ScriptedBrain(propose(*changes), propose()), self.conn)

    def test_habits_need_three_real_posts_and_rules_need_one(self):
        self.learn(add("two posts", POSTS[:2]), add("same post", ["announcement_1"] * 3),
                   add("other class", ["assignment_1", *POSTS[:2]]))
        self.assertEqual(self.facts(), [])
        self.learn(add("habit"), add("rule", POSTS[:1], "stated"))
        self.assertEqual(self.facts(), ["habit", "rule"])

    def test_grows_slowly_and_stays_short(self):
        for n in range(6):
            made = self.learn(*[add(f"fact {n}.{i}") for i in range(5)])
            self.assertLessEqual(len(made), profiles.MAX_CHANGES)
        self.assertEqual(len(self.facts()), profiles.MAX_LEARNED)

    def test_edits_its_own_facts_but_never_the_students(self):
        profiles.tell(self.conn, HISTORY, "No late work")
        self.learn(add("Homework is in PDFs"))
        told, learned = profiles.get_profile(self.conn, HISTORY)
        self.learn({"action": "remove", "fact_id": told["id"]},
                   {**add("Late work is fine"), "action": "reword", "fact_id": told["id"]},
                   {**add("Homework is usually in PDFs"), "action": "reword", "fact_id": learned["id"]})
        self.assertEqual(self.facts(), ["No late work", "Homework is usually in PDFs"])
        self.learn({"action": "remove", "fact_id": learned["id"]})
        self.assertEqual(self.facts(), ["No late work"])

    def test_malformed_proposals_are_skipped(self):
        self.learn("x", {}, {"action": "add"}, add(""), add("y" * 999), {"action": "add", "fact": "z", "post_ids": None})
        self.assertEqual(self.facts(), [])
        with self.conn:
            self.conn.execute("DELETE FROM bot.studied_posts")
        self.assertEqual(profiles.learn(ScriptedBrain(say("Nothing.")), self.conn), [])

    def test_posts_are_studied_once_until_edited(self):
        brain = ScriptedBrain(propose())
        profiles.learn(brain, self.conn)
        self.assertEqual(len(brain.seen), 2)  # one per class
        db.update_flags(self.conn, "assignment_1", {"done": True})
        profiles.learn(brain, self.conn)
        self.assertEqual(len(brain.seen), 2)
        with self.conn:
            self.conn.execute("UPDATE main.assignments SET body_text = 'new' WHERE id = 'assignment_1'")
        profiles.learn(brain, self.conn)
        self.assertEqual(len(brain.seen), 3)

    def test_failure_is_retried_next_time(self):
        brain = ScriptedBrain(BrainError("down"))
        with self.assertRaises(BrainError):
            profiles.learn(brain, self.conn)
        brain.answers = [propose()]
        profiles.learn(brain, self.conn)
        self.assertEqual(len(brain.seen), 3)

    def test_bot_gets_the_profile_with_anything_from_a_class(self):
        profiles.tell(self.conn, HISTORY, "Due Friday means before class")
        self.assertNotIn("class_profiles", self.tool("read_items", ids=["assignment_1"]))
        for result in (self.tool("read_items", ids=["announcement_1"]),
                       self.tool("search_items", query="reconstruction"),
                       self.tool("get_upcoming_work"),
                       self.tool("search_items", query="nothingmatches", course="apush")):
            facts = result["class_profiles"]["AP US History"]
            self.assertEqual(facts[0]["fact"], "Due Friday means before class")
            self.assertEqual(facts[0]["from"], "the student")

    def test_student_can_add_replace_and_delete_in_chat(self):
        out = self.tool("update_class_profile", course="bio", fact="No late work")
        fact_id = out["profile"][0]["fact_id"]
        self.assertIn("error", self.tool("update_class_profile", course="apush", fact="", fact_id=fact_id))
        self.tool("update_class_profile", course="bio", fact="Late work loses 10%", fact_id=fact_id)
        self.assertEqual(self.facts(BIO), ["Late work loses 10%"])
        self.assertEqual(self.tool("update_class_profile", course="bio", fact="", fact_id=fact_id)["profile"], [])

    def test_classes_command(self):
        self.learn(add("Homework is in PDFs"))
        console = cli.Console()
        console.command("/classes")
        shown = [args for _, args in list(console.events.queue)]
        self.assertEqual(shown[0][1], [
            ("1. Homework is in PDFs", "detail"), ("   from DBQ Draft, Old Quiz, Week 12", "dim")])
        self.assertEqual(shown[1][1], [("nothing yet", "dim")])
        with mock.patch.object(cli, "bullet") as bullet:
            console.command("/classes forget 1")
            bullet.assert_called_once_with("Forgotten", "Homework is in PDFs")
        self.assertEqual(self.facts(), [])

    def test_twelve_hour_clock(self):
        with mock.patch("canvaspanda.config.get", return_value="UTC"):
            self.assertEqual([local_time(f"2026-12-31T{t}:00Z") for t in ("00:05", "12:00", "23:59")],
                             ["Thu 2026-12-31 12:05 AM", "Thu 2026-12-31 12:00 PM", "Thu 2026-12-31 11:59 PM"])


del AgentTest  # imported for its set-up; its own tests run from test_agent

if __name__ == "__main__":
    unittest.main()
