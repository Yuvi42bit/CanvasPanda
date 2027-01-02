"""What the app does: setup, sync on open, then answering messages and commands.

chat.py draws the window. The work happens here on a second thread, one job at a
time, so the window stays responsive.
"""

from __future__ import annotations

import queue
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from typing import Any, Callable, Iterator

from . import api, config, db, llama, planner, profiles, provider, ui
from .agent import Agent
from .brain import BrainError
from .brief import build_brief, local_time, now_local
from .chat import ChatApp
from .keys import EXPIRED, ensure_canvas, key_command, link_canvas, link_openrouter
from .sync import sync_all
from .ui import bullet, clean, flashing

MAX_CHANGES_SHOWN = 8
REMINDER_SECONDS = 15  # between looks at the calendar

# One that ends in a space needs something typed after it.
COMMANDS = [
    ("/sync", "check Canvas for anything new"),
    ("/todo", "show today's calendar: to-dos, reminders and what is due"),
    ("/notes", "show what is marked done and every note"),
    ("/classes", "show what it has learned about each class"),
    ("/classes forget ", "delete one thing it learned, by its number"),
    ("/provider", "choose OpenRouter, or Llama on this computer"),
    ("/model", "choose the AI model"),
    ("/model default", "go back to the standard OpenRouter model"),
    ("/key", "show or change your Canvas token and OpenRouter key"),
    ("/clear", "start a new conversation"),
    ("/help", "show every command and key"),
    ("/exit", "quit"),
]
KEYS = [
    ("Esc", "stop what CanvasPanda is doing"),
    ("Up, Down", "messages you sent before"),
    ("Ctrl+C", "copy the selected text, or quit"),
]
EXAMPLES = ["What homework do I have?", "What's new since last time?", "I finished part 1 of the essay",
            "Remember that my bio teacher never takes late work",
            "Remind me at 5 PM to print my lab", "Help me plan my week",
            "Look up when the AP Biology exam is"]
TOOL_LABELS = {
    "search_items": "Search",
    "get_upcoming_work": "Upcoming work",
    "read_items": "Read",
    "update_bot_flags": "Update notes",
    "get_class_profile": "Class profile",
    "update_class_profile": "Update class profile",
    "get_calendar": "Calendar",
    "update_calendar": "Update calendar",
    "web_search": "Web search",
    "read_web_page": "Read web page",
}


def _tool_detail(name: str, result: dict[str, Any]) -> str:
    if "error" in result:
        return result["error"]
    if name == "search_items":
        return f"{result['total_matches']} found"
    if name == "get_upcoming_work":
        news = next(v for k, v in result.items() if k.startswith("announcements"))
        late = next(v for k, v in result.items() if k.startswith("overdue"))
        return (f"{len(result['due'])} due, {len(result['no_due_date'])} without a date, "
                f"{len(late)} overdue, {len(news)} recent announcements")
    if name == "read_items":
        return ", ".join(i["name"] for i in result["items"]) or "nothing found"
    if name in ("get_class_profile", "update_class_profile"):
        count = len(result["profile"])
        return f"{result['class']}, {count} thing{'' if count == 1 else 's'} known"
    if name == "get_calendar":
        count = sum(len(d["entries"]) + len(d["due_on_canvas"]) for d in result["days"])
        return f"{count} thing{'' if count == 1 else 's'} in {len(result['days'])} days"
    if name == "web_search":
        links = [page["link"] for page in result["pages"] + result["other_results"]]
        return ", ".join(dict.fromkeys(_site(link) for link in links))
    if name == "read_web_page":
        return _site(result["link"])
    if name == "update_calendar":
        what, entries = next(iter(result.items()))
        entries = entries if isinstance(entries, list) else [entries]
        return f"{what} " + ", ".join(
            f"{e['title']} ({e['date']}{' ' + e['time'] if e['time'] else ''})" for e in entries)
    flags = result["bot_flags"]
    parts = [f"{result['name']}: {'done' if flags['done'] else 'not done'}"]
    if flags["priority"]:
        parts.append(f"{flags['priority']} priority")
    parts += [f"#{t}" for t in flags["tags"]]
    if flags["note"]:
        parts.append(f"note: {flags['note']}")
    return ", ".join(parts)


def _site(link: str) -> str:
    """"https://www.nasa.gov/moon" -> "nasa.gov"."""
    return re.sub(r"^\w+://(www\.)?", "", link).split("/")[0]


def duration(seconds: float) -> str:
    """8.4 -> "8.4 s", 83 -> "1 min 23 s"."""
    if seconds < 59.95:
        return f"{seconds:.1f} s"
    minutes, seconds = divmod(round(seconds), 60)
    return f"{minutes} min {seconds} s"


class Console:
    """The chat: what to show, and what to do with what is typed.

    Everything below `work` runs on the worker thread, and stops with a
    KeyboardInterrupt when the user presses Esc.
    """

    commands = COMMANDS  # what the window suggests after a "/"

    def __init__(self) -> None:
        self.events: queue.Queue = queue.Queue()  # (what, arguments): still to be drawn
        self.jobs: queue.Queue = queue.Queue()
        self.running = True
        self.working = False
        self.stopping = threading.Event()
        self.flash: ui.Flash | None = None  # what the line above the box says
        self.agent: Agent = None  # type: ignore[assignment]  # made by open()
        self.last_synced = ""
        self.learning = threading.Lock()  # held while studying new posts

    def run(self) -> None:
        """Show the chat until the user leaves."""
        self.jobs.put(self.open)
        with ui.shown_by(self):  # first, or a quick question would end up behind the window
            threading.Thread(target=self.work, daemon=True).start()
            threading.Thread(target=self.watch_reminders, daemon=True).start()
            ChatApp(self).run()
        self.running = False
        llama.kill()

    # --- what the window asks for ---

    def about(self) -> tuple[str, str, str]:
        name = config.get("STUDENT_NAME")
        activity = "  ·  learning" if self.learning.locked() else ""
        return (f"Welcome back, {clean(name)}!" if name else "Welcome!",
                provider.label(), self.last_synced + activity)

    def status(self) -> str:
        flash = self.flash
        if not self.working or flash is None:
            return ""
        if self.stopping.is_set():
            return "Stopping"
        waiting = self.jobs.qsize()
        return "  ".join(part for part in (
            flash.title, clean(flash.step), f"{time.monotonic() - flash.started:.0f} s",
            f"({waiting} waiting)" if waiting else "") if part)

    def submit(self, text: str) -> None:
        if text.lower() in ("/exit", "/quit", "exit", "quit"):
            self.running = False
        elif text.startswith("/"):
            self.jobs.put(lambda: self.command(text))
        else:
            self.jobs.put(lambda: self.message(text))

    def stop(self) -> bool:
        """Stop the current job. Returns False if there was none."""
        if self.working:
            self.stopping.set()
        return self.working

    # --- what ui.py needs to show messages and questions here ---

    def show(self, what: str, *args: Any) -> None:
        self.events.put((what, args))

    def note(self, title: str, lines: list[tuple[str, str]], folds: bool = False) -> None:
        """A title and lines. With `folds`, clicking the title hides the lines."""
        self.show("note", title, lines, folds)

    def ask(self, title: str, text: str, prompt: str, error: str, secret: bool,
            link: tuple[str, str] | None = None) -> str:
        return self._ask(title, text, prompt, error, secret, link, [], 0)

    def choose(self, title: str, text: str, options: list[tuple[str, str]], chosen: int) -> int:
        return int(self._ask(title, text, "", "", False, None, options, chosen))

    def _ask(self, *question: Any) -> str:
        answers: queue.Queue = queue.Queue()
        self.show("question", *question, answers)
        answer = answers.get()
        if answer is None:
            raise KeyboardInterrupt
        return answer

    @contextmanager
    def flashing(self, title: str) -> Iterator[ui.Flash]:
        before, self.flash = self.flash, ui.Flash(title, self.check_stop)
        try:
            yield self.flash
        finally:
            self.flash = before

    # --- jobs ---

    def work(self) -> None:
        while True:
            self.do(self.jobs.get())

    def do(self, job: Callable[[], None]) -> None:
        self.stopping.clear()
        self.working = True
        self.show("started")
        try:
            job()
        except KeyboardInterrupt:
            bullet("Stopped")
        except Exception as exc:  # keep the window alive
            bullet("Something went wrong", f"{type(exc).__name__}: {exc}")
        finally:
            self.working = False

    def _ai_works(self) -> bool:
        brain = self.agent.brain
        return brain is not None and (not brain.local or llama.runs(brain))

    def check_stop(self) -> None:
        if self.stopping.is_set():
            raise KeyboardInterrupt

    def open(self) -> None:
        """What happens each time the app opens."""
        self.agent = Agent()
        build_brief()
        self._read_last_synced()
        try:
            ensure_canvas()
        except KeyboardInterrupt:
            bullet("Canvas isn't linked", "Type /key to continue.")
        self.connect()
        if config.get("CANVAS_API_TOKEN"):
            self.sync()

    def connect(self, checked: bool = False) -> bool:
        """Get the chosen AI ready. Returns False, and says why, if it isn't."""
        try:
            brain = provider.connect(checked)
        except KeyboardInterrupt:
            bullet("The AI isn't ready", "Type /provider to continue.")
            return False
        except BrainError as exc:
            bullet("The AI isn't ready", f"{exc}.")
            return False
        brain.on_progress = self._show_progress
        self.agent.use_brain(brain)
        return True

    def _show_progress(self, step: str) -> None:
        self.check_stop()
        if self.flash:
            self.flash.step = step

    def watch_reminders(self) -> None:
        while self.running:
            try:
                with closing(db.connect_parsed()) as conn:
                    due = planner.take_due_reminders(conn)
            except sqlite3.Error:
                due = []  # busy; the next look finds them
            for entry in due:
                when = " ".join(filter(None, (entry["date"], entry["time"])))
                lines = [(clean(entry["title"]), "detail"), (when, "dim")]
                # After the current job, so it doesn't land in the middle of an answer.
                self.jobs.put(lambda lines=lines: self.note("Reminder", lines))
            time.sleep(REMINDER_SECONDS)

    def _read_last_synced(self) -> None:
        with closing(db.connect_parsed()) as conn:
            last = conn.execute("SELECT max(last_synced_at) FROM sync_state").fetchone()[0]
        self.last_synced = f"synced {local_time(last)}" if last else "not synced yet"

    def sync(self) -> None:
        """Sync, asking for a new token if Canvas refuses it.

        On any other failure the saved data stays usable.
        """
        while True:
            try:
                with flashing("Syncing") as flash:
                    log = sync_all(flash.update)
                break
            except api.CanvasError as exc:
                if exc.status != 401:
                    bullet("Couldn't sync", f"{exc}. Using what was saved last time.")
                    return
            except KeyboardInterrupt:
                bullet("Sync stopped", "Type /sync to finish it.")
                return
            try:
                link_canvas(f"Your Canvas token no longer works. {EXPIRED}",
                            config.get("CANVAS_BASE_URL"))
            except KeyboardInterrupt:
                bullet("Not synced", "Using what was saved last time. Type /sync to try again.")
                return
        self.agent.sync_log = log
        self._read_last_synced()
        self._show_sync(log)
        # On its own thread: this can take a while, and must not hold up the chat.
        threading.Thread(target=self.learn, daemon=True).start()

    def learn(self) -> None:
        """Update the class profiles from new posts. If it fails, the next sync retries."""
        def wait_for_chat(_: str) -> None:
            # A local model does one thing at a time, and the chat goes first.
            while brain.local and (self.working or not self.jobs.empty()):
                time.sleep(0.2)

        with self.learning:
            if not self._ai_works():
                return
            try:
                brain = provider.background_brain()
                stop = brain.on_error

                def stop_unless_chatting() -> None:
                    # The chat may be using it; if it is broken, the chat stops it.
                    if not self.working and self.jobs.empty():
                        stop()

                brain.on_error = stop_unless_chatting
                changes = profiles.learn(brain, on_class=wait_for_chat)
            except (BrainError, sqlite3.Error):
                return
        if changes:
            self.jobs.put(lambda: self._show_learned(changes))

    def _show_learned(self, changes: list[dict[str, Any]]) -> None:
        signs = {"add": "+", "reword": "~", "remove": "-"}
        lines = [(f"{signs[c['action']]} {clean(c['class'])}: {clean(c['fact'])}", "dim")
                 for c in changes[:MAX_CHANGES_SHOWN]]
        if len(changes) > MAX_CHANGES_SHOWN:
            lines.append((f"and {len(changes) - MAX_CHANGES_SHOWN} more", "dim"))
        self.note("Learned about your classes", [*lines, ("/classes shows everything", "detail")],
                  folds=True)

    def _show_sync(self, log: dict[str, Any]) -> None:
        counts = [f"{len(log[w])} {w}" for w in ("added", "updated", "removed") if log[w]]
        counts.append(f"{log['unchanged_count']} unchanged")
        if log["pdfs"]["parsed"]:
            counts.append(f"{len(log['pdfs']['parsed'])} PDFs read")
        lines = [(", ".join(counts), "detail")]
        changes = [f"{sign} {clean(e['name'])} · {clean(e['course'])}"
                   for sign, w in (("+", "added"), ("~", "updated"), ("-", "removed"))
                   for e in log[w]]
        problems = [f"{e['item']}: {e['error']}" for e in log["errors"]]
        problems += [f"{e['file']}: {e['error']}" for e in log["pdfs"]["errors"]]
        for found, css in ((changes, "dim"), ([f"! {clean(p)}" for p in problems], "problem")):
            lines += [(line, css) for line in found[:MAX_CHANGES_SHOWN]]
            if len(found) > MAX_CHANGES_SHOWN:
                lines.append((f"and {len(found) - MAX_CHANGES_SHOWN} more", css))
        self.note("Synced", lines)

    def message(self, text: str) -> None:
        self.show("user", text)
        self.answer(text)

    def answer(self, text: str) -> None:
        started = time.monotonic()
        if not self._ai_works() and not self.connect():
            return

        def on_message(message: dict[str, Any]) -> None:
            self.check_stop()
            thoughts = [message.get("reasoning")]
            if message.get("tool_calls"):  # it goes on working, so this isn't the answer
                thoughts.append(message.get("content"))
            for thought in thoughts:
                if isinstance(thought, str) and thought.strip():
                    self.show("thought", thought.strip())

        def on_tool(name: str, result: dict[str, Any]) -> None:
            detail = clean(_tool_detail(name, result))
            self.show("tool", f"{TOOL_LABELS.get(name, clean(name))}: {detail}")

        try:
            with flashing("Thinking"):
                reply = self.agent.chat(text, on_tool, on_message)["reply"]
        except BrainError as exc:
            if exc.status != 401 or provider.current() != provider.OPENROUTER:
                stopped = provider.current() == provider.LLAMA and not self._ai_works()
                bullet("The bot couldn't answer", f"{exc}" + (
                    ". Llama was stopped. Your next message starts it again" if stopped else ""))
                return
            link_openrouter(f"Your OpenRouter key no longer works. {EXPIRED}")
            if self.connect(checked=True):
                self.answer(text)
            return
        self.show("reply", reply, duration(time.monotonic() - started))

    def command(self, text: str) -> None:
        command, _, argument = text.partition(" ")
        command, argument = command.lower(), argument.strip()
        if command == "/sync":
            self.sync()
        elif command == "/todo":
            self.show_today()
        elif command == "/notes":
            self.show_notes()
        elif command == "/classes":
            self.classes(argument)
        elif command == "/clear":
            self.agent.reset()
            self.show("cleared")
            bullet("New conversation")
        elif command == "/model":
            try:
                changed = bool(provider.current()) and provider.change_model(argument)
            except KeyboardInterrupt:
                bullet("Model not changed", provider.label())
                return
            if changed or not provider.current() or not self._ai_works():
                self.connect(checked=changed)
        elif command == "/provider":
            try:
                checked = provider.choose_provider()
            except KeyboardInterrupt:
                bullet("Nothing changed", f"Using {provider.label()}.")
                return
            if self.connect(checked) and provider.current() == provider.OPENROUTER:
                bullet("Using OpenRouter", provider.label())
        elif command == "/key":
            before = config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN")
            try:
                key_command(openrouter=provider.current() == provider.OPENROUTER)
            except KeyboardInterrupt:
                bullet("Stopped", "Anything not confirmed above is unchanged.")
            if provider.current() != provider.LLAMA:
                self.connect(checked=True)
            if before != (config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN")):
                self.sync()
        else:
            if command != "/help":
                bullet(f"No command called {clean(command)}")
            self.note("Try asking", [(line, "detail") for line in EXAMPLES])
            self.note("Commands", [(f"{name:<17}{what}", "detail")
                                   for name, what in COMMANDS + KEYS])

    def classes(self, argument: str) -> None:
        """Show every class profile, or delete a fact with "forget 3"."""
        with closing(db.connect_parsed()) as conn:
            if argument:
                word, _, number = argument.partition(" ")
                if word.lower() != "forget" or not number.strip().isdecimal():
                    bullet("Type /classes, or /classes forget 3 to delete number 3")
                    return
                fact = profiles.forget(conn, int(number))
                bullet("Forgotten" if fact else f"There is no number {int(number)}", fact or "")
                return
            names = {i["id"]: i["name"] for i in db.list_items(conn)}
            courses = conn.execute(
                "SELECT course_id, official_name FROM courses WHERE active ORDER BY official_name"
            ).fetchall()
            for course_id, name in courses:
                lines = []
                for fact in profiles.get_profile(conn, course_id):
                    lines.append((f"{fact['id']}. {clean(fact['fact'])}", "detail"))
                    posts = [clean(names[p]) for p in fact["post_ids"] if p in names]
                    why = "you said so" if fact["source"] == "student" else (
                        f"from {', '.join(posts[:4])}" + (" and more" if len(posts) > 4 else "")
                        if posts else "from posts that are gone now")
                    lines.append((f"   {why}", "dim"))
                self.note(clean(name), lines or [("nothing yet", "dim")], folds=True)

    def show_today(self) -> None:
        with closing(db.connect_parsed()) as conn:
            plan = planner.view(conn, now_local().date(), 1)
        today = plan["days"][0]

        def lines(entries: list[dict[str, Any]], with_date: bool) -> list[tuple[str, str]]:
            return [(f"[{'x' if e['done'] else ' '}] " + " · ".join(filter(None, (
                clean(e["title"]), e["date"] if with_date else None, e["time"],
                None if e["kind"] == "todo" else e["kind"]))), "detail") for e in entries]

        self.note(f"Today, {today['date']}", lines(today["entries"], False)
                  or [("nothing planned. Ask CanvasPanda to add something", "dim")])
        if today["due_on_canvas"]:
            self.note("Due on Canvas today", [
                (f"[{'x' if d['done'] else ' '}] {clean(d['name'])} · {clean(d['course'])} · {d['due']}",
                 "detail") for d in today["due_on_canvas"]])
        if plan["left_over"]:
            self.note("Left over", lines(plan["left_over"], True))

    def show_notes(self) -> None:
        """sqlbot.db, leaving out entries nobody has touched."""
        with closing(db.connect_parsed()) as conn:
            items = db.list_items(conn)
        for title, kind in (("Assignments", "assignment"), ("Announcements", "announcement")):
            lines = []
            for item in items:
                flags = item["bot_flags"]
                if item["type"] != kind or not any(flags.values()):
                    continue
                parts = [item["name"], item["course"],
                         flags["priority"] and f"{flags['priority']} priority", *flags["tags"]]
                mark = "[x] " if flags["done"] else "[ ] "
                lines.append((mark + " · ".join(clean(p) for p in parts if p), "detail"))
                lines += [(f"    {clean(n)}", "dim") for n in flags["note"].splitlines() if n]
            self.note(title, lines or [("nothing yet", "dim")])


def main() -> int:
    """Run the app. __main__.py handles commands like `canvaspanda update`."""
    Console().run()
    return 0
