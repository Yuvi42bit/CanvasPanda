"""The terminal app: first-time setup, sync on open, then chat."""

from __future__ import annotations

import re
from contextlib import closing
from typing import Any, Callable

from prompt_toolkit.application import Application
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import (
    FormattedTextControl, HSplit, Layout, VerticalAlign, Window,
)
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea
from rich.console import Group
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__, api, config, db
from .agent import Agent
from .brain import Brain, BrainError, current_model
from .brief import build_brief, local_time
from .keys import EXPIRED, ensure_linked, key_command, link_canvas, link_openrouter
from .models import model_command
from .sync import sync_all
from .ui import ACCENT, DIM, bullet, clean, console, flashing, say

WIDE = 76
MAX_CHANGES_SHOWN = 8

COMMANDS = {
    "/sync": "check Canvas for anything new",
    "/notes": "show what is marked done and every note",
    "/clear": "start a new conversation",
    "/model": "choose the AI model (/model default: the standard one)",
    "/key": "show or change your Canvas token and OpenRouter key",
    "/help": "show this list",
    "/exit": "quit",
}
TOOL_LABELS = {
    "search_items": "Search",
    "get_upcoming_work": "Upcoming work",
    "read_items": "Read",
    "update_bot_flags": "Update notes",
}

# --- drawing -----------------------------------------------------------------

# W white, K black, E eye shine. Each character is one pixel.
PANDA = """\
.KKK......KKK.
KKKKWWWWWWKKKK
KKWWWWWWWWWWKK
.WWWWWWWWWWWW.
.WWKKWWWWKKWW.
WWKEKWWWWKEKWW
WWKKWWKKWWKKWW
.WWWWWKKWWWWW.
..WWWWWWWWWW..
....WWWWWW...."""
PIXELS = {"W": "#ffffff", "K": "#4a4a4a", "E": "#ffffff"}


def panda() -> Text:
    """The panda in half blocks, two pixels per character cell."""
    rows = PANDA.splitlines()
    art = Text()
    for top_row, bottom_row in zip(rows[::2], rows[1::2]):
        for top, bottom in zip(top_row, bottom_row):
            a, b = PIXELS.get(top), PIXELS.get(bottom)
            if a and b:
                art.append("▀", f"{a} on {b}")
            elif a or b:
                art.append("▀" if a else "▄", a or b)
            else:
                art.append(" ")
        art.append("\n")
    art.right_crop(1)  # the last newline; rstrip would push the last row off center
    return art


def welcome() -> None:
    name = config.get("STUDENT_NAME")
    left = Group(
        Text(f"Welcome back, {clean(name)}!" if name else "Welcome!", f"bold {ACCENT}",
             justify="center"),
        Text(),
        _centered(panda()),
        Text(),
        Text(current_model().split("/")[-1], DIM, justify="center"),
    )
    body: Any = left
    if console.width >= WIDE:
        right = Text()
        right.append("Try asking\n", f"bold {ACCENT}")
        right.append("What homework do I have?\nWhat's new since last time?\n"
                     "I finished part 1 of the essay\n")
        right.append("─" * 32 + "\n", DIM)
        right.append("Commands\n", f"bold {ACCENT}")
        right.append("/sync   /notes   /model   /key   /help")
        body = Table.grid(expand=True, padding=(0, 2))
        body.add_column(ratio=1)
        body.add_column(ratio=1)
        body.add_row(left, right)
    console.print()
    console.print(Panel(body, title=f"[bold]CanvasPanda[/bold] [{DIM}]v{__version__}[/]",
                        title_align="left", border_style=ACCENT, padding=(1, 2)))


def _centered(art: Text) -> Table:
    grid = Table.grid(expand=True)
    grid.add_column(justify="center")
    grid.add_row(art)
    return grid


# --- sync --------------------------------------------------------------------

def sync(agent: Agent) -> None:
    """Sync with a flashing status, asking for a new token if Canvas refuses it.

    On any other failure the saved data stays usable.
    """
    while True:
        try:
            with flashing("Syncing") as flash:
                def progress(step: str) -> None:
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
        except (KeyboardInterrupt, EOFError):
            bullet("Not synced", "Using what was saved last time. Type /sync to try again.")
            return
    agent.sync_log = log

    counts = [f"{len(log[word])} {word}" for word in ("added", "updated", "removed") if log[word]]
    counts.append(f"{log['unchanged_count']} unchanged")
    if log["pdfs"]["parsed"]:
        counts.append(f"{len(log['pdfs']['parsed'])} PDFs read")
    bullet("Synced", ", ".join(counts))
    changes = [(sign, e) for sign, word in (("+", "added"), ("~", "updated"), ("-", "removed"))
               for e in log[word]]
    for sign, entry in changes[:MAX_CHANGES_SHOWN]:
        say(f"    {sign} {clean(entry['name'])} · {clean(entry['course'])}", DIM)
    if len(changes) > MAX_CHANGES_SHOWN:
        say(f"    and {len(changes) - MAX_CHANGES_SHOWN} more", DIM)
    problems = [f"{e['item']}: {e['error']}" for e in log["errors"]]
    problems += [f"{e['file']}: {e['error']}" for e in log["pdfs"]["errors"]]
    for problem in problems[:MAX_CHANGES_SHOWN]:
        say(f"    ! {clean(problem)}", "yellow")
    if len(problems) > MAX_CHANGES_SHOWN:
        say(f"    ! and {len(problems) - MAX_CHANGES_SHOWN} more problems", "yellow")


# --- chat --------------------------------------------------------------------

def show_notes() -> None:
    """sqlbot.db, leaving out entries nobody has touched."""
    with closing(db.connect_parsed()) as conn:
        items = db.list_items(conn)
    for title, kind in (("Assignments", "assignment"), ("Announcements", "announcement")):
        bullet(title)
        rows = [i for i in items if i["type"] == kind and any(i["bot_flags"].values())]
        for item in rows:
            flags = item["bot_flags"]
            extras = [flags["priority"] and f"{flags['priority']} priority", *flags["tags"]]
            line = Text(f"  {'[x]' if flags['done'] else '[ ]'} {clean(item['name'])}")
            line.append(f" · {clean(item['course'])}", DIM)
            if any(extras):
                line.append(f" · {clean(', '.join(e for e in extras if e))}", DIM)
            console.print(line)
            for note in filter(None, flags["note"].splitlines()):
                say(f"      {clean(note)}", DIM)
        if not rows:
            say("  └ nothing yet", DIM)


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
    flags = result["bot_flags"]
    parts = [f"{result['name']}: {'done' if flags['done'] else 'not done'}"]
    if flags["priority"]:
        parts.append(f"{flags['priority']} priority")
    parts += [f"#{t}" for t in flags["tags"]]
    if flags["note"]:
        parts.append(f"note: {flags['note']}")
    return ", ".join(parts)


def answer(agent: Agent, message: str) -> None:
    try:
        with flashing("Thinking"):
            def on_tool(name: str, result: dict[str, Any]) -> None:
                bullet(TOOL_LABELS.get(name, clean(name)), clean(_tool_detail(name, result)))

            reply = agent.chat(message, on_tool)["reply"]
    except BrainError as exc:
        if exc.status != 401:
            bullet("The bot couldn't answer", clean(str(exc)))
            return
        try:
            link_openrouter(f"Your OpenRouter key no longer works. {EXPIRED}")
        except (KeyboardInterrupt, EOFError):
            bullet("Stopped")
            return
        agent.use_brain(Brain())
        answer(agent, message)
        return
    except KeyboardInterrupt:
        bullet("Stopped")
        return
    reply = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", reply)
    grid = Table.grid(padding=(0, 1))
    grid.add_row(Text("●", ACCENT), Markdown(reply))
    console.print()
    console.print(grid)


def _status() -> str:
    with closing(db.connect_parsed()) as conn:
        last = conn.execute("SELECT max(last_synced_at) FROM sync_state").fetchone()[0]
    return f"synced {local_time(last)}" if last else "not synced yet"


def _input_box() -> Callable[[], str]:
    """An input line between two rules, with a hint underneath."""
    hint = ""
    keys = KeyBindings()

    @keys.add("enter")
    def _(event: Any) -> None:
        box.buffer.append_to_history()
        event.app.exit(result=box.text)

    @keys.add("c-c")
    @keys.add("c-d")
    def _(event: Any) -> None:
        event.app.exit(exception=EOFError)

    # Multi-line, so long questions wrap and pasted ones keep their line breaks.
    box = TextArea(prompt=[("class:mark", "> ")], history=InMemoryHistory(),
                   dont_extend_height=True)
    app: Application = Application(
        layout=Layout(HSplit([
            Window(char="─", height=1, style="class:dim"),
            box,
            Window(char="─", height=1, style="class:dim"),
            Window(FormattedTextControl(lambda: hint), height=1, style="class:dim"),
        ], align=VerticalAlign.TOP)),
        key_bindings=keys,
        style=Style.from_dict({"dim": "ansibrightblack", "mark": "ansiwhite bold"}),
        erase_when_done=True,
    )

    def ask() -> str:
        nonlocal hint
        hint = f"  /help for commands · {_status()}"
        box.text = ""
        text = app.run().strip()
        if text:
            console.print(Text(f"> {text}", DIM))
        return text

    return ask


def run_command(agent: Agent, text: str) -> None:
    command, _, argument = text.partition(" ")
    command, argument = command.lower(), argument.strip()
    if command == "/sync":
        sync(agent)
    elif command == "/notes":
        show_notes()
    elif command == "/clear":
        agent.reset()
        bullet("New conversation")
    elif command == "/model":
        try:
            if model_command(argument):
                agent.use_brain(Brain())
        except (KeyboardInterrupt, EOFError):
            bullet("Model not changed", current_model())
    elif command == "/key":
        before = config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN")
        try:
            key_command()
        except (KeyboardInterrupt, EOFError):
            bullet("Stopped", "Anything not confirmed above is unchanged.")
        agent.use_brain(Brain())
        if before != (config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN")):
            sync(agent)
    else:
        if command != "/help":
            say(f"No command called {clean(command)}", "red")
        for name, description in COMMANDS.items():
            console.print(Text.assemble((f"  {name:<8}", ACCENT), (description, DIM)))


def main() -> int:
    """Run the app. __main__.py handles commands like `canvaspanda update`."""
    welcome()
    console.print()
    try:
        ensure_linked()
    except (KeyboardInterrupt, EOFError):
        say("Setup isn't finished. Run canvaspanda to continue.", DIM)
        return 1

    agent = Agent()
    build_brief()
    sync(agent)
    ask = _input_box()
    while True:
        console.print()
        try:
            text = ask()
        except (KeyboardInterrupt, EOFError):
            break
        if text in ("/exit", "/quit", "exit", "quit"):
            break
        if text.startswith("/"):
            run_command(agent, text)
        elif text:
            answer(agent, text)
    say("Bye!", DIM)
    return 0
