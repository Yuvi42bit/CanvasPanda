"""Keys, models and commands, with a scripted user."""

import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console
from textual import events

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import api, brain, chat, cli, config, keys, models, ui, updater
from canvaspanda.brain import DEFAULT_MODEL, BrainError

LOG = {"added": [], "updated": [], "removed": [], "unchanged_count": 1, "errors": [],
       "pdfs": {"parsed": [], "errors": []}}


class AppTest(unittest.TestCase):
    """Runs with a scripted user. `asked` records each question's label."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.typed, self.asked = [], []

        def ask(title, text, label, error="", secret=False):
            self.asked.append(label.split(",")[0].split(" (")[0])
            answer = self.typed.pop(0)
            if isinstance(answer, type):
                raise answer
            return answer

        def get(client, path):
            if client.origin != "https://x.edu":
                raise api.CanvasError("no such site")
            if client._token != "good":
                raise api.CanvasError("no", 401)
            return {"short_name": "Sam Demo"}

        self.key_check = mock.Mock(side_effect=lambda key: key == "good-key")
        self.balance = mock.Mock(return_value=5.0)
        self.browser = mock.Mock()
        screen = Console(file=io.StringIO())
        for target, name, new in (
            (config, "DATA_DIR", Path(folder.name)), (keys, "ask", ask), (models, "ask", ask),
            (keys, "check_api_key", self.key_check), (keys, "get_balance", self.balance),
            (api.CanvasClient, "get", get), (keys.webbrowser, "open", self.browser),
            (ui, "console", screen),
        ):
            patcher = mock.patch.object(target, name, new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.screen = screen.file

    def link(self, token="good", key="good-key"):
        config.save(CANVAS_BASE_URL="https://x.edu", CANVAS_API_TOKEN=token)
        config.save_api_key(key)

    def saved(self):
        return config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN"), config.get_api_key()


class KeysTest(AppTest):
    def test_first_run_asks_for_everything_and_saves_it(self):
        self.typed = ["typo.edu", "good", "x.edu/courses", "", "bad", "good", "bad-key", "good-key"]
        keys.ensure_linked()
        self.assertEqual(self.typed, [])
        self.browser.assert_called_once_with("https://x.edu/profile/settings")
        self.assertEqual(self.saved(), ("https://x.edu", "good", "good-key"))
        self.asked.clear()
        keys.ensure_linked()  # the next run
        self.assertEqual(self.asked, [])

    def test_canvas_stays_saved_if_you_quit_before_the_other_key(self):
        self.typed = ["x.edu", "good", KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            keys.ensure_linked()
        self.assertEqual(self.saved(), ("https://x.edu", "good", ""))

    def test_bad_key_is_asked_for_but_not_when_offline(self):
        self.link(key="expired")
        self.typed = ["good-key"]
        keys.ensure_linked()
        self.assertEqual(self.asked, ["Paste your key"])
        self.key_check.side_effect = BrainError("offline")
        keys.ensure_linked()
        self.assertEqual(len(self.asked), 1)
        self.typed = ["unchecked"]  # a key pasted while offline is still saved
        keys.link_openrouter("why")
        self.assertEqual(config.get_api_key(), "unchecked")

    def test_low_balance_waits_for_credits(self):
        self.link()
        self.balance.side_effect = [0.0, 0.1, 5.0]
        self.typed = ["", ""]
        keys.ensure_linked()
        self.assertEqual(self.balance.call_count, 3)
        self.balance.side_effect = [0.0]
        self.typed = ["skip"]
        keys.ensure_linked()

    def test_key_command_changes_both(self):
        self.link(token="old-token-that-is-long", key="old-key-that-is-long")
        self.typed = ["", "good", "good-key"]
        self.assertTrue(keys.key_command())
        self.assertEqual(self.saved(), ("https://x.edu", "good", "good-key"))
        self.assertNotIn("old-token-that-is-long", self.screen.getvalue())

    def test_key_command_keeps_what_you_skip(self):
        self.link()
        self.typed = ["", "", ""]
        self.assertFalse(keys.key_command())
        self.assertEqual(self.saved(), ("https://x.edu", "good", "good-key"))


class ConsoleTest(AppTest):
    def setUp(self):
        super().setUp()
        self.console = cli.Console()
        self.console.agent = self.agent = mock.Mock()
        self.console._read_last_synced = lambda: None

    def drawn(self):
        events = []
        while not self.console.events.empty():
            events.append(self.console.events.get())
        return events

    def test_expired_token_is_replaced_and_sync_retried(self):
        self.link(token="expired")
        self.typed = ["good"]
        with mock.patch.object(cli, "sync_all", side_effect=[api.CanvasError("no", 401), LOG]):
            self.console.sync()
        self.assertEqual(self.asked, ["Paste your token"])
        self.assertEqual(config.get("CANVAS_API_TOKEN"), "good")
        self.assertIs(self.agent.sync_log, LOG)

    def test_other_sync_failures_ask_nothing(self):
        for failure in (api.CanvasError("down", 503), api.CanvasError("offline")):
            with mock.patch.object(cli, "sync_all", side_effect=failure):
                self.console.sync()
        self.assertEqual(self.asked, [])

    def test_giving_up_on_a_new_token_keeps_the_app_open(self):
        self.link(token="expired")
        self.typed = [KeyboardInterrupt]
        with mock.patch.object(cli, "sync_all", side_effect=api.CanvasError("no", 401)):
            self.console.sync()
        self.assertEqual(config.get("CANVAS_API_TOKEN"), "expired")

    def test_key_dying_mid_chat_is_replaced_and_question_retried(self):
        self.link(key="expired")
        self.typed = ["good-key"]
        self.agent.chat.side_effect = [BrainError("no", 401), {"reply": "hi"}]
        self.console.answer("hello")
        self.assertEqual(self.agent.use_brain.call_args.args[0].api_key, "good-key")
        self.assertEqual(self.agent.chat.call_args.args[0], "hello")

    def test_thinking_and_tools_are_shown_in_order(self):
        def chat(text, on_tool, on_message):
            on_message({"reasoning": "Hm.", "content": "Let me look.", "tool_calls": [1]})
            on_tool("search_items", {"total_matches": 2})
            on_message({"reasoning": None, "content": "Essay."})
            return {"reply": "Essay."}

        self.agent.chat = chat
        self.console.message("due?")
        self.assertEqual([(what, args[0]) for what, args in self.drawn()], [
            ("user", "due?"), ("thought", "Hm."), ("thought", "Let me look."),
            ("tool", "Search: 2 found"), ("reply", "Essay.")])

    def test_stop_ends_the_job_and_the_next_one_runs(self):
        def chat(text, on_tool, on_message):
            if text == "slow":
                self.assertTrue(self.console.stop())
            on_message({"content": "x"})
            return {"reply": "ok"}

        self.agent.chat = chat
        with ui.shown_by(self.console):
            self.console.do(lambda: self.console.answer("slow"))
            self.assertEqual(self.drawn()[-1], ("note", ("Stopped", [])))
            self.console.do(lambda: self.console.answer("fast"))
        self.assertEqual(self.drawn()[-1][1][0], "ok")
        self.assertFalse(self.console.stop())


class WindowTest(unittest.IsolatedAsyncioTestCase):
    """The real window, without a terminal."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = mock.patch.object(config, "DATA_DIR", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.console = cli.Console()
        self.app = chat.ChatApp(self.console)

    async def wait(self, pilot, done):
        for _ in range(100):
            await pilot.pause(0.02)
            if done():
                return
        self.fail("timed out")

    async def test_click_shows_and_hides_the_thinking(self):
        async with self.app.run_test(size=(90, 30)) as pilot:
            self.console.show("user", "due?")
            self.console.show("thought", "Hm [bold]")
            self.console.show("tool", "Search: 1 found")
            await self.wait(pilot, lambda: self.app.answer and self.app.answer.count == 1)
            answer = self.app.answer
            self.assertTrue(answer.steps.display)  # while it works
            self.console.show("reply", "**Essay**", "1 s")
            await self.wait(pilot, lambda: self.app.answer is None)
            self.assertFalse(answer.steps.display)
            await pilot.click(answer.name_line)
            self.assertTrue(answer.steps.display)
            await pilot.click(answer.name_line)
            self.assertFalse(answer.steps.display)

    async def test_opened_long_thinking_keeps_its_title_in_view(self):
        async with self.app.run_test(size=(90, 30)) as pilot:
            self.console.show("thought", "line\n" * 200)
            self.console.show("reply", "Hi", "1 s")
            await self.wait(pilot, lambda: self.app.query(chat.Answer)
                            and self.app.answer is None)
            await pilot.pause()
            name = self.app.query_one(chat.Name)
            await pilot.click(name)
            await pilot.pause(0.2)
            self.assertTrue(self.app.chat.region.contains_region(name.region))

    async def test_secret_question_then_draft_comes_back(self):
        async with self.app.run_test(size=(90, 30)) as pilot:
            await pilot.press("h", "i")
            answers = []
            asking = threading.Thread(target=lambda: answers.append(
                self.console.ask("Key", "Why", "Paste", "", True)), daemon=True)
            asking.start()
            await self.wait(pilot, lambda: self.app.question)
            self.assertTrue(self.app.box.password)
            self.app.post_message(events.Paste("sk-or\n"))
            await self.wait(pilot, lambda: self.app.box.value)
            await pilot.press("enter")
            await self.wait(pilot, lambda: answers)
            asking.join()
            self.assertEqual(answers, ["sk-or"])
            self.assertEqual((self.app.box.value, self.app.box.password), ("hi", False))
            self.assertEqual(self.app.sent, [])  # Up must not bring a key back
            self.assertEqual(len(self.app.query(chat.Entry)), 0)

    async def test_command_menu(self):
        sent = self.console.submit = mock.Mock()
        async with self.app.run_test(size=(90, 30)) as pilot:
            menu = self.app.menu

            async def types(text):
                self.app.box.value = text
                await pilot.pause()
                return [name for name, _ in menu.matches] if menu.display else None

            self.assertEqual(len(await types("/")), len(cli.COMMANDS))
            self.assertLess(menu.region.y, self.app.box.region.y)
            self.assertEqual(await types("/cl"), ["/classes", "/classes forget ", "/clear"])
            for text in ("/clear it", "/zzz", "hello /cl", ""):
                self.assertIsNone(await types(text))

            await types("/MO")
            await pilot.press("down", "enter")
            sent.assert_called_once_with("/model default")
            self.assertEqual((self.app.box.value, menu.display), ("", False))

            await types("/cl")
            await pilot.press("up", "tab")  # wraps to the last one, and only fills it in
            await pilot.pause()
            self.assertEqual(self.app.box.value, "/clear")
            await types("/classes f")
            await pilot.press("enter", "3", "enter")
            self.assertEqual(sent.call_args.args, ("/classes forget 3",))

            await types("/no")
            await pilot.click(menu, offset=(6, 0))
            self.assertEqual(sent.call_args.args, ("/notes",))
            await types("not a command")
            await pilot.press("enter")

            await pilot.press("up", "up", "up")  # past old commands, without the menu
            await pilot.pause()
            self.assertEqual((self.app.box.value, menu.display), ("/classes forget 3", False))

    async def test_command_menu_scrolls_in_a_small_window(self):
        async with self.app.run_test(size=(60, 16)) as pilot:
            await pilot.press("/", "up")
            await pilot.pause()
            self.assertEqual(self.app.menu.region.height, 3)
            self.assertIn("› /exit", self.app.menu.render().plain)
            self.assertGreater(self.app.chat.region.height, 0)

    async def test_escape_cancels_a_question(self):
        async with self.app.run_test() as pilot:
            answers = []

            def ask():
                try:
                    self.console.ask("Key", "Why", "Paste", "", True)
                except KeyboardInterrupt:
                    answers.append("cancelled")

            asking = threading.Thread(target=ask, daemon=True)
            asking.start()
            await self.wait(pilot, lambda: self.app.question)
            await pilot.press("escape")
            await self.wait(pilot, lambda: answers)
            asking.join()


def model(model_id, tools=True, context=200_000):
    return {"id": model_id, "name": model_id, "context_length": context,
            "architecture": {"output_modalities": ["text"]},
            "supported_parameters": ["tools"] if tools else [],
            "pricing": {"prompt": "0.000001", "completion": "0.000002"}}


class ModelTest(AppTest):
    def setUp(self):
        super().setUp()
        self.link()
        listing = mock.Mock()
        listing.json.return_value = {"data": [
            model(DEFAULT_MODEL), model("acme/smart-2"), model("acme/toolless", tools=False)]}
        patcher = mock.patch.object(models.requests, "get", return_value=listing)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_choose_in_chat_and_go_back(self):
        console = cli.Console()
        console.agent = agent = mock.Mock()
        self.typed = ["acme/toolless", "smart 2", "y"]
        console.command("/model")
        self.assertEqual(agent.use_brain.call_args.args[0].model, "acme/smart-2")
        self.assertEqual(brain.current_model(), "acme/smart-2")
        console.command("/model default")
        self.assertEqual(agent.use_brain.call_args.args[0].model, DEFAULT_MODEL)

    def test_enter_keeps_it(self):
        self.typed = [""]
        self.assertFalse(models.model_command())
        self.assertEqual(brain.current_model(), DEFAULT_MODEL)


class LauncherTest(unittest.TestCase):
    def test_text(self):
        text = updater.launcher_text(r"C:\Users\Zoë\AppData\Roaming\uv\python.exe",
                                     r"C:\Users\Zoë\AppData\Roaming")
        self.assertIn(r'"%APPDATA%\uv\python.exe" -I -m canvaspanda %*', text)
        self.assertIn(r'"D:\100%%\python.exe"', updater.launcher_text(r"D:\100%\python.exe", ""))


if __name__ == "__main__":
    unittest.main()
