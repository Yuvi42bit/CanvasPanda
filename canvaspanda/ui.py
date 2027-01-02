"""Messages, the flashing status and questions, for commands like `canvaspanda key`.

They appear in the plain terminal, or in the chat window while it is open.
"""

from __future__ import annotations

import re
import textwrap
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from prompt_toolkit import PromptSession
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.live import Live
from rich.text import Text

ACCENT = "bright_white"
DIM = "grey58"

console = Console(highlight=False)
_window: Any = None  # the Console in cli.py, while the chat is open


@contextmanager
def shown_by(window: Any) -> Iterator[None]:
    """Send everything to the chat window instead of the terminal."""
    global _window
    _window = window
    try:
        yield
    finally:
        _window = None


def clean(text: str) -> str:
    """One line without control characters, which could restyle the terminal."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text).split())


def bullet(title: str, detail: str = "") -> None:
    if _window:
        _window.note(clean(title), [(clean(detail), "detail")] if detail else [])
        return
    console.print(Text.assemble(("● ", ACCENT), (title, f"bold {ACCENT}")))
    if detail:
        console.print(Text(f"  └ {detail}", DIM))


class Flash:
    """A status line that blinks between bright and dim."""

    def __init__(self, title: str, check: Callable[[], None] = lambda: None) -> None:
        self.title = title
        self.step = ""
        self.started = time.monotonic()
        self.check = check  # raises KeyboardInterrupt once the user wants to stop

    def update(self, step: str) -> None:
        self.check()
        self.step = step

    def __rich__(self) -> Text:
        elapsed = time.monotonic() - self.started
        style = f"bold {ACCENT}" if int(elapsed * 2) % 2 == 0 else "grey35"
        detail = f" {clean(self.step)}" if self.step else ""
        line = Text.assemble((f"● {self.title}…", style), (f"{detail} ({elapsed:.0f}s)", DIM))
        line.truncate(console.width - 1, overflow="ellipsis")
        return line


@contextmanager
def flashing(title: str) -> Iterator[Flash]:
    if _window:
        with _window.flashing(title) as flash:
            yield flash
        return
    flash = Flash(title)
    with Live(flash, console=console, refresh_per_second=8, transient=True):
        yield flash


_QUESTION_STYLE = Style.from_dict(
    {"title": "ansiwhite bold", "text": "ansibrightblack", "error": "ansired",
     "link": "ansiwhite underline"}
)


def ask(title: str, text: str, label: str, error: str = "", secret: bool = False,
        link: tuple[str, str] | None = None) -> str:
    """Ask a question. All of it disappears from the screen once it is answered.

    `link` is (what it says, web address), shown above the text.
    """
    if _window:
        return _unquote(_window.ask(title, text, label, error, secret, link))
    message = [("class:title", f"● {title}\n")]
    if link:  # the address too, as not every terminal can open links
        words, url = link
        message += [("", "  "), ("[ZeroWidthEscape]", f"\x1b]8;;{url}\x1b\\"),
                    ("class:link", words), ("[ZeroWidthEscape]", "\x1b]8;;\x1b\\"),
                    ("class:text", f"\n  {url}\n\n")]
    message.append(("class:text", _wrap(text)))
    if error:
        message.append(("class:error", _wrap(error)))
    message.append(("", f"  {label}: "))
    session: PromptSession = PromptSession(erase_when_done=True, style=_QUESTION_STYLE)
    return _unquote(session.prompt(message, is_password=secret))


def choose(title: str, text: str, options: list[tuple[str, str]], chosen: int = 0) -> int:
    """Pick one of `options`, each (name, what it is). Returns its position."""
    options = [(clean(name), clean(what)) for name, what in options]
    if _window:
        return _window.choose(title, text, options, chosen)
    listed = "\n".join(f"{n}. {name}  {what}" for n, (name, what) in enumerate(options, 1))
    error = ""
    while True:
        answer = ask(title, f"{text}\n\n{listed}", f"Number (Enter for {chosen + 1})", error)
        if not answer:
            return chosen
        if answer.isdecimal() and 1 <= int(answer) <= len(options):
            return int(answer) - 1
        error = f"Type a number from 1 to {len(options)}."


def _unquote(answer: str) -> str:
    return answer.strip().strip("\"'").strip()  # quotes often come along with a paste


def _wrap(text: str) -> str:
    """Indent and wrap, as prompt_toolkit cuts off long lines above the answer."""
    lines = []
    for line in text.splitlines():
        indent = " " * (2 + len(line) - len(line.lstrip()))
        lines += textwrap.wrap(line.strip(), max(console.width - 1, 20),
                               initial_indent=indent, subsequent_indent=indent) or [""]
    return "\n".join(lines) + "\n" if lines else ""
