"""Keys, models and commands, with a scripted user."""

import io
import sys
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console
from textual import events

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import api, brain, chat, cli, config, downloads, keys, llama, models, provider, ui, updater
from canvaspanda.brain import DEFAULT_MODEL, BrainError

LOG = {"added": [], "updated": [], "removed": [], "unchanged_count": 1, "errors": [],
       "pdfs": {"parsed": [], "errors": []}}


class AppTest(unittest.TestCase):
    """Runs with a scripted user. `asked` records each question's label."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.typed, self.asked, self.links = [], [], []

        def ask(title, text, label, error="", secret=False, link=None):
            self.links.append(link and link[1])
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
        self.picks = []  # what is chosen from each list, by name

        def choose(title, text, options, chosen=0):
            self.asked.append(title)
            pick = self.picks.pop(0)
            if isinstance(pick, type):
                raise pick
            return [name for name, _ in options].index(pick)

        screen = Console(file=io.StringIO())
        for target, name, new in (
            (config, "DATA_DIR", Path(folder.name)), (keys, "ask", ask), (models, "ask", ask),
            (keys, "check_api_key", self.key_check), (keys, "get_balance", self.balance),
            (api.CanvasClient, "get", get), (provider, "choose", choose), (provider, "ask", ask),
            (ui, "console", screen),
        ):
            patcher = mock.patch.object(target, name, new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.screen = screen.file

    def link(self, token="good", key="good-key"):
        config.save(CANVAS_BASE_URL="https://x.edu", CANVAS_API_TOKEN=token)
        config.save_api_key(key)
        config.save(CANVASPANDA_PROVIDER="openrouter")

    def saved(self):
        return config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN"), config.get_api_key()


class KeysTest(AppTest):
    def test_setup_asks_only_for_canvas_with_a_link_to_it(self):
        self.typed = ["typo.edu", "good", "x.edu/courses", "", "bad", "good"]
        keys.ensure_canvas()
        self.assertEqual(self.typed, [])
        self.assertEqual(self.links[-1], "https://x.edu/profile/settings")
        self.assertEqual(self.saved(), ("https://x.edu", "good", ""))
        self.asked.clear()
        keys.ensure_canvas()  # the next run
        self.assertEqual(self.asked, [])

    def test_bad_key_is_asked_for_but_not_when_offline(self):
        self.link(key="expired")
        self.typed = ["good-key"]
        keys.ensure_openrouter()
        self.assertEqual(self.asked, ["Paste your key"])
        self.key_check.side_effect = BrainError("offline")
        keys.ensure_openrouter()
        self.assertEqual(len(self.asked), 1)
        self.typed = ["unchecked"]  # a key pasted while offline is still saved
        keys.link_openrouter("why")
        self.assertEqual(config.get_api_key(), "unchecked")

    def test_low_balance_waits_for_credits(self):
        self.link()
        self.balance.side_effect = [0.0, 0.1, 5.0]
        self.typed = ["", ""]
        keys.ensure_openrouter()
        self.assertEqual(self.balance.call_count, 3)
        self.balance.side_effect = [0.0]
        self.typed = ["skip"]
        keys.ensure_openrouter()

    def test_key_command_changes_both(self):
        self.link(token="old-token-that-is-long", key="old-key-that-is-long")
        self.typed = ["", "good", "good-key"]
        self.assertTrue(keys.key_command(openrouter=True))
        self.assertEqual(self.saved(), ("https://x.edu", "good", "good-key"))
        self.assertNotIn("old-token-that-is-long", self.screen.getvalue())

    def test_key_command_keeps_what_you_skip(self):
        self.link()
        self.typed = ["", "", ""]
        self.assertFalse(keys.key_command(openrouter=True))
        self.assertEqual(self.saved(), ("https://x.edu", "good", "good-key"))

    def test_key_command_leaves_openrouter_out_when_it_is_not_used(self):
        self.link()
        self.typed = ["", ""]
        keys.key_command(openrouter=False)
        self.key_check.assert_not_called()
        self.assertNotIn("OpenRouter", self.screen.getvalue())


class ProviderTest(AppTest):
    """Choosing between OpenRouter and a model on this computer."""

    def setUp(self):
        super().setUp()
        self.folder = config.DATA_DIR / "my models"
        self.folder.mkdir()
        for name, size in (("Big.gguf", 60), ("mmproj-Big.gguf", 60), ("tiny.gguf", 1),
                           ("Split-00001-of-00002.gguf", 60), ("Split-00002-of-00002.gguf", 60)):
            with open(self.folder / name, "wb") as file:
                file.truncate(size * 1_000_000)
        self.started = []

        def start(model, on_progress=None):
            self.started.append(Path(model).name)
            return llama._Running(mock.Mock(), model, "http://127.0.0.1:1", "k",
                                  "Vulkan · Card", True)

        def find(on_progress):
            server = config.DATA_DIR / "llama-server"
            server.touch()
            llama.save_state(folders=[str(self.folder)], server=str(server))

        for name, new in (("start", start), ("find", mock.Mock(side_effect=find)),
                          ("stop", mock.Mock())):
            patcher = mock.patch.object(llama, name, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_first_choice_llama_never_touches_openrouter(self):
        self.picks = ["Llama", "Big"]
        made = provider.connect()
        self.assertTrue(made.local)
        self.assertEqual(self.started, ["Big.gguf"])
        self.assertEqual(self.typed + self.links, [])
        self.key_check.assert_not_called()
        self.balance.assert_not_called()
        self.assertEqual(provider.label(), "Big on this computer")
        provider.connect()  # the next run asks nothing
        self.assertEqual(len(self.asked), 2)

    def test_label_says_where_it_really_runs(self):
        def log(layers, gpu, cpu):
            return (f"x: offloaded {layers}/33 layers to GPU\nx:  CPU_Mapped model buffer size =  {cpu} MiB\n"
                    f"x:      Vulkan0 model buffer size =  {gpu} MiB")

        for text, where, expected in (
            (log(33, "4403.49", "281.81"), "Vulkan · Card", "GPU"),
            (log(20, "2600.00", "1900.00"), "Vulkan · Card, 20 of 33 layers", "GPU + CPU"),
            (log(33, "3000.00", "9000.00"), "Vulkan · Card", "GPU + CPU"),
            ("", "processor only", "CPU"), ("", "Vulkan · Card", ""),
        ):
            self.assertEqual(llama._runs_on(text, where), expected)
        config.save(CANVASPANDA_PROVIDER="llama")
        llama.save_state(model="/m/Big.gguf")
        process = mock.Mock()
        process.poll.return_value = None
        running = llama._Running(process, "/m/Big.gguf", "", "", "", True, "GPU")
        with mock.patch.object(llama, "_running", running):
            self.assertEqual(provider.label(), "Big running on GPU")
            process.poll.return_value = 1  # it stopped
            self.assertEqual(provider.label(), "Big on this computer")

    def test_why_a_model_did_not_start(self):
        for log, expected in (
            ("0.01.2 I print_info: rope_finetuned = unknown\n", "stopped with code -9"),
            ("0.01.2 I x: failed = 0\n0.01.3 E load: error loading model: bad magic\n", "bad magic"),
            ("ggml_vulkan: Device memory allocation failed: ErrorOutOfDeviceMemory\n", "more memory"),
        ):
            llama.log_path().write_text(log)
            self.assertIn(expected, llama._last_error(-9))

    def test_first_choice_openrouter_asks_for_its_key_once(self):
        self.picks, self.typed = ["OpenRouter"], ["good-key"]
        self.assertFalse(provider.connect().local)
        self.assertEqual(self.key_check.call_count, 1)
        self.assertEqual(self.links, [brain.KEYS_URL])

    def test_an_old_key_alone_does_not_bring_up_openrouter(self):
        self.link(key="expired")
        config.save(CANVASPANDA_PROVIDER="")
        self.balance.return_value = 0
        self.picks = ["Llama", "Big"]
        self.assertTrue(provider.connect().local)
        self.assertEqual(self.typed + [link for link in self.links if link], [])
        self.key_check.assert_not_called()
        self.balance.assert_not_called()

    def install(self, build, on_progress):
        self.installs.append(build.name)
        if build.name == "ROCm":
            raise downloads.DownloadError("No card.")
        server = config.DATA_DIR / "installed"
        server.touch()
        llama.save_state(server=str(server), device="CUDA · Card")

    def test_nothing_is_installed_yet(self):
        self.installs = []
        llama.find.side_effect = None

        def get_model(offer, on_progress):
            path = llama.models_folder() / offer.file
            path.parent.mkdir()
            with open(path, "wb") as file:
                file.truncate(60_000_000)
            return str(path)

        self.picks = ["Llama", "ROCm", "CUDA", "Gemma 4 E4B"]
        with mock.patch.object(llama, "WINDOWS", True), \
                mock.patch.object(downloads, "install_llama", self.install), \
                mock.patch.object(downloads, "get_model", get_model):
            self.assertTrue(provider.connect().local)
        self.assertEqual(self.installs, ["ROCm", "CUDA"])
        self.assertEqual(self.started, ["gemma-4-E4B-it-Q4_0.gguf"])
        self.assertEqual(self.asked, [
            "Which AI should CanvasPanda use?", "Would you like to install llama.cpp?",
            "Would you like to install llama.cpp?", "Would you like to download a model?"])
        self.key_check.assert_not_called()

    def test_escape_while_downloading(self):
        self.link()
        llama.find.side_effect = lambda _: self.install(downloads.BUILDS[1], None)
        self.installs, self.picks = [], ["Llama", "Qwen3.5 4B"]
        with mock.patch.object(downloads, "get_model", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                provider.choose_provider()
        self.assertEqual(provider.current(), "openrouter")

    def test_a_folder_with_models_can_be_given(self):
        self.installs = []
        llama.find.side_effect = lambda _: self.install(downloads.BUILDS[1], None)
        empty = config.DATA_DIR / "empty"
        empty.mkdir()
        self.picks = ["Llama", "I already have one", "I already have one", "Big"]
        self.typed = [str(empty), str(self.folder)]
        provider.choose_provider()
        self.assertEqual(llama.load_state()["folders"], [str(self.folder)])

    def test_escape_keeps_the_old_choice(self):
        self.link()
        self.picks = ["Llama", KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            provider.choose_provider()
        self.assertEqual(provider.current(), "openrouter")

    def test_model_list_and_search_again(self):
        self.picks = ["Llama", "Search again", "Split"]
        provider.choose_provider()
        self.assertEqual(llama.find.call_count, 2)
        self.assertEqual([(m.name, m.size) for m in llama.models()],
                         [("Big", 60_000_000), ("Split", 120_000_000)])

    def test_switching_in_the_chat(self):
        self.link()
        console = cli.Console()
        console.agent = mock.Mock()
        self.picks = ["Llama", "Big"]
        console.command("/provider")
        self.assertTrue(console.agent.use_brain.call_args.args[0].local)
        self.picks = ["OpenRouter"]
        console.command("/provider")
        self.assertFalse(console.agent.use_brain.call_args.args[0].local)
        llama.stop.assert_called_once()


class LlamaErrorTest(AppTest):
    """An error from llama.cpp ends its process, which is a real one here."""

    def running(self, key="k"):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return llama._Running(process, "/m/Big.gguf", "http://127.0.0.1:1", key, "", True)

    def setUp(self):
        super().setUp()
        config.save(CANVASPANDA_PROVIDER="llama")
        self.now = self.running()
        patcher = mock.patch.object(llama, "_running", self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.brain = llama.brain(self.now)
        self.console = cli.Console()
        self.console.agent = mock.Mock(brain=self.brain)
        self.console.agent.chat = lambda *args: self.brain.complete([])

    def reply(self, status, lines=()):
        made = mock.MagicMock(status_code=status, text="broken")
        made.iter_lines.return_value = lines
        made.json.side_effect = ValueError
        return mock.patch.object(self.brain.session, "post", return_value=made)

    def stopped(self):
        return self.now.process.poll() is not None

    def test_every_kind_of_error_stops_it(self):
        for status, lines in ((500, ()), (400, ()), (200, [b'data: {"error": {"message": "x"}}']), (200, [])):
            llama._running = self.now = self.running()
            self.brain = llama.brain(self.now)
            with self.subTest(status=status, lines=lines), self.reply(status, lines):
                with self.assertRaises(brain.BrainError):
                    self.brain.complete([])
                self.assertTrue(self.stopped())

    def test_the_chat_says_so_and_starts_it_again(self):
        self.console.answer("hi")  # nothing listens at that address
        self.assertTrue(self.stopped())
        self.assertIn("Llama was stopped", " ".join(self.screen.getvalue().split()))
        with mock.patch.object(self.console, "connect", return_value=False) as connect:
            self.console.answer("hi")
        connect.assert_called_once()

    def test_stopping_an_answer_is_not_an_error(self):
        self.brain.on_progress = mock.Mock(side_effect=KeyboardInterrupt)
        piece = b'data: {"choices": [{"delta": {"content": "a"}}]}'
        with self.reply(200, [piece]), self.assertRaises(KeyboardInterrupt):
            self.brain.complete([])
        self.assertFalse(self.stopped())

    def test_an_old_error_leaves_a_newer_model_alone(self):
        llama._running = self.running("new")
        with self.assertRaises(brain.BrainError):
            self.brain.complete([])
        self.assertIsNone(llama._running.process.poll())
        self.assertFalse(self.console._ai_works())

    def test_learning_in_the_background(self):
        def learn(made, on_class):
            made.complete([])

        with mock.patch.object(provider, "background_brain", lambda: llama.brain(self.now)), \
                mock.patch.object(cli.profiles, "learn", learn):
            self.console.working = True
            self.console.learn()
            self.assertFalse(self.stopped())  # an answer may be coming from it
            self.console.working = False
            self.console.learn()
            self.assertTrue(self.stopped())


class ConsoleTest(AppTest):
    def setUp(self):
        super().setUp()
        self.console = cli.Console()
        self.console.agent = self.agent = mock.Mock()
        self.agent.brain.local = False
        self.console._read_last_synced = lambda: None

    def drawn(self):
        events = []
        while not self.console.events.empty():
            events.append(self.console.events.get())
        return events

    def test_questions_wait_for_the_window(self):
        seen = []

        class Now:  # a thread that gets going before anything else happens
            def __init__(self, target, daemon):
                self.start = lambda: seen.append(ui._window)

        with mock.patch.object(cli.threading, "Thread", Now), mock.patch.object(cli, "ChatApp"):
            self.console.run()
        self.assertEqual(seen, [self.console] * 2)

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
        self.assertEqual(self.asked, ["Paste your key"])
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
            self.assertEqual(self.drawn()[-1], ("note", ("Stopped", [], False)))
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

    async def ask(self, pilot, *question, choose=False):
        answers = []
        call = self.console.choose if choose else self.console.ask
        threading.Thread(target=lambda: answers.append(call(*question)), daemon=True).start()
        await self.wait(pilot, lambda: self.app.question)
        await pilot.pause()
        return answers

    async def test_choose_from_a_list(self):
        options = [("Gemma 4B", "2.5 GB"), ("Qwen 8B", "5 GB"), ("Qwen 14B", "9 GB")]
        for keys_pressed, expected in ((["enter"], 1), (["down", "enter"], 2),
                                       ([*"14b", "enter"], 2), ([*"zzz", "enter"], None)):
            async with chat.ChatApp(self.console).run_test(size=(90, 30)) as pilot:
                self.app = pilot.app
                answers = await self.ask(pilot, "Choose", "Why", options, 1, choose=True)
                self.assertEqual(len(self.app.menu.matches), 3)
                for key in keys_pressed:
                    await pilot.press(key)
                    await pilot.pause()
                if expected is None:
                    self.assertTrue(self.app.question)
                    continue
                await self.wait(pilot, lambda: answers)
                self.assertEqual(answers, [expected])
                self.assertFalse(self.app.menu.display)

    async def test_click_a_choice_and_a_link(self):
        async with self.app.run_test(size=(90, 30)) as pilot:
            answers = await self.ask(pilot, "Choose", "Why", [("A", ""), ("B", "")], 0, choose=True)
            await pilot.click(self.app.menu, offset=(6, 1))
            await self.wait(pilot, lambda: answers)
            self.assertEqual(answers, [1])
            await self.ask(pilot, "Key", "Why", "Paste", "", True, ("Click here", "https://x.edu/a"))
            with mock.patch.object(chat.webbrowser, "open") as browser:
                await pilot.click(chat.Link)
            browser.assert_called_once_with("https://x.edu/a")
            self.assertTrue(self.app.question)

    async def test_click_hides_what_was_learned(self):
        async with self.app.run_test(size=(90, 30)) as pilot:
            self.console._show_learned([{"class": "Bio", "action": "add", "fact": "Labs on Friday"}])
            await self.wait(pilot, lambda: self.app.query(chat.Fold))
            await pilot.pause()
            fold = self.app.query_one(chat.Fold)
            self.assertTrue(fold.lines.display)
            await pilot.click(fold.name_line)
            self.assertFalse(fold.lines.display)
            await pilot.click(fold.name_line)
            self.assertTrue(fold.lines.display)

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
        agent.brain.local = False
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
