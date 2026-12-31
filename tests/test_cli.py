"""When the app asks for a Canvas token or OpenRouter key."""

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import api, cli, config, updater
from canvaspanda.brain import BrainError

LOG = {"added": [], "updated": [], "removed": [], "unchanged_count": 1, "errors": [],
       "pdfs": {"parsed": [], "errors": []}}


class LinkTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.typed, self.questions = [], []

        def ask(label, secret=False):
            self.questions.append(label.strip().split(" (")[0])
            answer = self.typed.pop(0)
            if isinstance(answer, type):
                raise answer
            return answer

        def get(client, path):
            if client._token != "good":
                raise api.CanvasError("no", 401)
            return {"short_name": "Sam Demo"}

        self.key_check = mock.Mock(side_effect=lambda key: key == "good-key")
        for target, name, new in (
            (config, "DATA_DIR", Path(folder.name)), (cli, "_ask", ask),
            (cli, "check_api_key", self.key_check), (api.CanvasClient, "get", get),
            (cli, "console", Console(file=io.StringIO())), (cli.webbrowser, "open", mock.Mock()),
        ):
            patcher = mock.patch.object(target, name, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def link(self, token="good", key="good-key"):
        config.save(CANVAS_BASE_URL="https://x.edu", CANVAS_API_TOKEN=token)
        config.save_api_key(key)

    def test_first_run_asks_for_both(self):
        self.typed = ["x.edu/courses", "", "bad", "good", "bad-key", "good-key"]
        cli.ensure_linked()
        self.assertEqual(self.questions, [
            "Canvas address:", "Press Enter to open that page in your browser",
            "Paste the token", "Paste the token", "Paste the key", "Paste the key"])
        self.assertEqual((config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN")),
                         ("https://x.edu", "good"))
        self.assertEqual(config.get_api_key(), "good-key")

    def test_valid_setup_asks_nothing(self):
        self.link()
        cli.ensure_linked()
        self.assertEqual(self.questions, [])

    def test_bad_key_is_asked_for_but_not_when_offline(self):
        self.link(key="expired")
        self.typed = ["good-key"]
        cli.ensure_linked()
        self.assertEqual(self.questions, ["Paste the key"])
        self.key_check.side_effect = BrainError("offline")
        cli.ensure_linked()
        self.assertEqual(len(self.questions), 1)

    def test_expired_token_is_replaced_and_sync_retried(self):
        self.link(token="expired")
        self.typed = ["", "good"]
        agent = mock.Mock()
        with mock.patch.object(cli, "sync_all", side_effect=[api.CanvasError("no", 401), LOG]):
            cli.sync(agent)
        self.assertNotIn("Canvas address:", self.questions)
        self.assertEqual(config.get("CANVAS_API_TOKEN"), "good")
        self.assertIs(agent.sync_log, LOG)

    def test_other_sync_failures_ask_nothing(self):
        for failure in (api.CanvasError("down", 503), api.CanvasError("offline")):
            with mock.patch.object(cli, "sync_all", side_effect=failure):
                cli.sync(mock.Mock())
        self.assertEqual(self.questions, [])

    def test_giving_up_on_a_new_token_keeps_the_app_open(self):
        self.link(token="expired")
        self.typed = [KeyboardInterrupt]
        with mock.patch.object(cli, "sync_all", side_effect=api.CanvasError("no", 401)):
            cli.sync(mock.Mock())
        self.assertEqual(config.get("CANVAS_API_TOKEN"), "expired")

    def test_key_dying_mid_chat_is_replaced_and_question_retried(self):
        self.link(key="expired")
        self.typed = ["good-key"]
        agent = mock.Mock()
        agent.chat.side_effect = [BrainError("no", 401), {"reply": "hi"}]
        cli.answer(agent, "hello")
        self.assertEqual(agent.brain.api_key, "good-key")
        self.assertEqual(agent.chat.call_args.args[0], "hello")


class LauncherTest(unittest.TestCase):
    def test_text(self):
        text = updater.launcher_text(r"C:\Users\Zoë\AppData\Roaming\uv\python.exe",
                                     r"C:\Users\Zoë\AppData\Roaming")
        self.assertIn(r'"%APPDATA%\uv\python.exe" -I -m canvaspanda %*', text)
        self.assertIn(r'"D:\100%%\python.exe"', updater.launcher_text(r"D:\100%\python.exe", ""))


if __name__ == "__main__":
    unittest.main()
