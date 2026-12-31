"""Keys, models and commands, with a scripted user."""

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import api, brain, cli, config, keys, models, ui, updater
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
            (ui, "console", screen), (cli, "console", screen),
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


class ChatTest(AppTest):
    def test_expired_token_is_replaced_and_sync_retried(self):
        self.link(token="expired")
        self.typed = ["good"]
        agent = mock.Mock()
        with mock.patch.object(cli, "sync_all", side_effect=[api.CanvasError("no", 401), LOG]):
            cli.sync(agent)
        self.assertEqual(self.asked, ["Paste your token"])
        self.assertEqual(config.get("CANVAS_API_TOKEN"), "good")
        self.assertIs(agent.sync_log, LOG)

    def test_other_sync_failures_ask_nothing(self):
        for failure in (api.CanvasError("down", 503), api.CanvasError("offline")):
            with mock.patch.object(cli, "sync_all", side_effect=failure):
                cli.sync(mock.Mock())
        self.assertEqual(self.asked, [])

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
        self.assertEqual(agent.use_brain.call_args.args[0].api_key, "good-key")
        self.assertEqual(agent.chat.call_args.args[0], "hello")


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
        agent = mock.Mock()
        self.typed = ["acme/toolless", "smart 2", "y"]
        cli.run_command(agent, "/model")
        self.assertEqual(agent.use_brain.call_args.args[0].model, "acme/smart-2")
        self.assertEqual(brain.current_model(), "acme/smart-2")
        cli.run_command(agent, "/model default")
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
