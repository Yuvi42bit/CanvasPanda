"""What the app does: setup, sync on open, then answering messages and commands.

chat.py draws the window. The work happens here on a second thread, one job at a
time, so the window stays responsive.
"""

from __future__ import annotations

import queue
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from typing import Any, Callable, Iterator

from . import __version__, api, config, db, profiles, ui
from .agent import Agent
from .brain import Brain, BrainError, current_model
from .brief import build_brief, local_time
from .chat import ChatApp
from .keys import EXPIRED, ensure_linked, is_set_up, key_command, link_canvas, link_openrouter
from .models import model_command
from .sync import sync_all
from .ui import bullet, clean, flashing

MAX_CHANGES_SHOWN = 8

# One that ends in a space needs something typed after it.
COMMANDS = [
    ("/sync", "check Canvas for anything new"),
    ("/notes", "show what is marked done and every note"),
    ("/classes", "show what it has learned about each class"),
    ("/classes forget ", "delete one thing it learned, by its number"),
    ("/model", "choose the AI model"),
    ("/model default", "go back to the standard AI model"),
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
            "Remember that my bio teacher never takes late work"]
TOOL_LABELS = {
    "search_items": "Search",
    "get_upcoming_work": "Upcoming work",
    "read_items": "Read",
    "update_bot_flags": "Update notes",
    "get_class_profile": "Class profile",
    "update_class_profile": "Update class profile",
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
    flags = result["bot_flags"]
    parts = [f"{result['name']}: {'done' if flags['done'] else 'not done'}"]
    if flags["priority"]:
        parts.append(f"{flags['priority']} priority")
    parts += [f"#{t}" for t in flags["tags"]]
    if flags["note"]:
        parts.append(f"note: {flags['note']}")
    return ", ".join(parts)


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
        threading.Thread(target=self.work, daemon=True).start()
        with ui.shown_by(self):
            ChatApp(self).run()
        self.running = False

    # --- what the window asks for ---

    def about(self) -> tuple[str, str, str]:
        name = config.get("STUDENT_NAME")
        activity = "  ·  learning" if self.learning.locked() else ""
        return (f"Welcome back, {clean(name)}!" if name else "Welcome!",
                current_model().split("/")[-1], self.last_synced + activity)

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

    def note(self, title: str, lines: list[tuple[str, str]]) -> None:
        self.show("note", title, lines)

    def ask(self, title: str, text: str, prompt: str, error: str, secret: bool) -> str:
        answers: queue.Queue = queue.Queue()
        self.show("question", title, text, prompt, error, secret, answers)
        answer = answers.get()
        if answer is None:
            raise KeyboardInterrupt
        return answer

    @contextmanager
    def flashing(self, title: str) -> Iterator[ui.Flash]:
        before, self.flash = self.flash, ui.Flash(title)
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

    def check_stop(self) -> None:
        if self.stopping.is_set():
            raise KeyboardInterrupt

    def open(self) -> None:
        """What happens each time the app opens."""
        self.agent = Agent()
        build_brief()
        self._read_last_synced()
        try:
            ensure_linked()
        except KeyboardInterrupt:
            bullet("Setup isn't finished", "Type /key to continue.")
        self.agent.use_brain(Brain())
        self.sync()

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
                    def progress(step: str) -> None:
                        self.check_stop()
                        flash.step = step

                    log = sync_all(progress)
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
        with self.learning:
            try:
                changes = profiles.learn(Brain())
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
        self.note("Learned about your classes", [*lines, ("/classes shows everything", "detail")])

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
            if exc.status != 401:
                bullet("The bot couldn't answer", str(exc))
                return
            link_openrouter(f"Your OpenRouter key no longer works. {EXPIRED}")
            self.agent.use_brain(Brain())
            self.answer(text)
            return
        self.show("reply", reply, duration(time.monotonic() - started))

    def command(self, text: str) -> None:
        command, _, argument = text.partition(" ")
        command, argument = command.lower(), argument.strip()
        if command == "/sync":
            self.sync()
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
                if model_command(argument):
                    self.agent.use_brain(Brain())
            except KeyboardInterrupt:
                bullet("Model not changed", current_model())
        elif command == "/key":
            before = config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN")
            try:
                key_command()
            except KeyboardInterrupt:
                bullet("Stopped", "Anything not confirmed above is unchanged.")
            self.agent.use_brain(Brain())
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
                self.note(clean(name), lines or [("nothing yet", "dim")])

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
    if not is_set_up():
        # In the plain terminal, where every way of pasting a key works.
        ui.console.clear()
        bullet(f"CanvasPanda {__version__}", "Two things to set up, then you're ready.")
        try:
            ensure_linked()
        except (KeyboardInterrupt, EOFError):
            bullet("Setup isn't finished", "Run canvaspanda to continue.")
            return 1
    Console().run()
    return 0
