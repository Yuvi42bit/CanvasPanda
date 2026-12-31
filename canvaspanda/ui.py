"""Drawing in the terminal: messages, the flashing status and questions."""

from __future__ import annotations

import re
import textwrap
import time
from contextlib import contextmanager
from typing import Iterator

from prompt_toolkit import PromptSession
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.live import Live
from rich.text import Text

ACCENT = "bright_white"
DIM = "grey58"

console = Console(highlight=False)


def clean(text: str) -> str:
    """One line without control characters, which could restyle the terminal."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text).split())


def say(text: str, style: str = "") -> None:
    console.print(Text(text, style))


def bullet(title: str, detail: str = "") -> None:
    console.print(Text.assemble(("● ", ACCENT), (title, f"bold {ACCENT}")))
    if detail:
        say(f"  └ {detail}", DIM)


class Flash:
    """A status line that blinks between bright and dim."""

    def __init__(self, title: str) -> None:
        self.title = title
        self.step = ""
        self.started = time.monotonic()

    def __rich__(self) -> Text:
        elapsed = time.monotonic() - self.started
        style = f"bold {ACCENT}" if int(elapsed * 2) % 2 == 0 else "grey35"
        detail = f" {clean(self.step)}" if self.step else ""
        line = Text.assemble((f"● {self.title}…", style), (f"{detail} ({elapsed:.0f}s)", DIM))
        line.truncate(console.width - 1, overflow="ellipsis")
        return line


@contextmanager
def flashing(title: str) -> Iterator[Flash]:
    flash = Flash(title)
    with Live(flash, console=console, refresh_per_second=8, transient=True):
        yield flash


_QUESTION_STYLE = Style.from_dict(
    {"title": "ansiwhite bold", "text": "ansibrightblack", "error": "ansired"}
)


def ask(title: str, text: str, label: str, error: str = "", secret: bool = False) -> str:
    """Ask a question. All of it disappears from the screen once it is answered."""
    message = [("class:title", f"● {title}\n"), ("class:text", _wrap(text))]
    if error:
        message.append(("class:error", _wrap(error)))
    message.append(("", f"  {label}: "))
    session: PromptSession = PromptSession(erase_when_done=True, style=_QUESTION_STYLE)
    answer = session.prompt(message, is_password=secret).strip()
    return answer.strip("\"'").strip()  # quotes often come along with a paste


def _wrap(text: str) -> str:
    """Indent and wrap, as prompt_toolkit cuts off long lines above the answer."""
    lines = []
    for line in text.splitlines():
        indent = " " * (2 + len(line) - len(line.lstrip()))
        lines += textwrap.wrap(line.strip(), max(console.width - 1, 20),
                               initial_indent=indent, subsequent_indent=indent) or [""]
    return "\n".join(lines) + "\n" if lines else ""
