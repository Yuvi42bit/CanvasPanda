"""How CanvasPanda looks: a full-window chat in black and white, after MSMD's,
made with Textual (https://textual.textualize.io).

The panda and the model stay at the top, the chat scrolls in the middle, and the
box to type in stays at the bottom. This file only draws and passes on what is
typed; the Console in cli.py does the work, on another thread. That thread never
touches the app: it puts things in Console.events, and ChatApp.tick() draws them.
"""

from __future__ import annotations

import queue
import re
import sys
import time
import unicodedata
import webbrowser
from typing import Any

from rich.text import Text
from textual import events
from textual.app import App
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.theme import Theme
from textual.widgets import Input, Markdown, Static

from . import __version__, clipboard

BLACK, WHITE, SOFT, GREY, DIM = "#0c0c0c", "#ffffff", "#e4e4e4", "#a8a8a8", "#7c7c7c"
DOTS = ("●    ", "● ●  ", "● ● ●")
HINT = "click CanvasPanda to show or hide its thinking  ·  Esc to stop  ·  /help"
MENU_HINT = "Up and Down to choose  ·  Enter to run  ·  Tab to fill in  ·  Esc to clear"
CHOICE_HINT = "Up and Down to choose  ·  Enter or click to pick  ·  type to search  ·  Esc to cancel"
PLACEHOLDER = "Message CanvasPanda"
SHORT = 20  # a window with fewer rows than this has no panda

THEME = Theme(
    name="panda", dark=True, primary=WHITE, secondary=GREY, accent=WHITE, warning=WHITE,
    error=WHITE, success=WHITE, foreground=SOFT, background=BLACK, surface=BLACK, panel="#1c1c1c",
)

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
EYES = "KEKWWWWKEK"


def draw_panda(eyes: str = EYES) -> Text:
    """The panda in half blocks, two pixels per character cell."""
    rows = PANDA.replace(EYES, eyes).splitlines()
    art = Text(no_wrap=True)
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
    art.right_crop(1)
    return art


OPEN, BLINK = draw_panda(), draw_panda("KKKWWWWKKK")
LEFT, RIGHT = draw_panda("EKKWWWWEKK"), draw_panda("KKEWWWWKKE")
ANIMATIONS = {  # (picture, seconds)
    False: [(OPEN, 3.5), (BLINK, 0.15)],
    True: [(LEFT, 0.6), (OPEN, 0.3), (RIGHT, 0.6), (OPEN, 0.3), (BLINK, 0.15)],
}


def plain(text: Any) -> str:
    """Without control characters, which could move the cursor or change colors."""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(text)).expandtabs(4)
    return "".join(c for c in text if c == "\n" or unicodedata.category(c) != "Cc")


def label(text: Any, classes: str | None = None) -> Static:
    """Text exactly as it is: "[...]" in it isn't formatting."""
    return Static(plain(text), markup=False, classes=classes)


class Panda(Static):
    """Blinks when idle, and looks around while CanvasPanda works."""

    def __init__(self) -> None:
        super().__init__(id="panda")
        self.busy: bool | None = None
        self.frame = 0
        self.until = 0.0  # when the next frame is due

    def animate_as(self, busy: bool) -> None:
        now = time.monotonic()
        if busy != self.busy:
            self.busy, self.frame = busy, 0
        elif now < self.until:
            return
        else:
            self.frame = (self.frame + 1) % len(ANIMATIONS[busy])
        picture, seconds = ANIMATIONS[busy][self.frame]
        self.until = now + seconds
        self.update(picture)


class Menu(Static):
    """Above the box: the commands that fit what is typed after a "/", or the
    `choices` of a question."""

    def __init__(self, commands: list[tuple[str, str]]) -> None:
        super().__init__(id="menu")
        self.commands = commands
        self.choices: list[tuple[str, str]] = []
        self.matches: list[tuple[str, str]] = []
        self.chosen = 0
        self.first = 0  # the first one shown, when they don't all fit
        self.display = False

    def match(self, typed: str) -> None:
        """Show what `typed` could become. Nothing fitting hides the menu."""
        typed = typed.lower()
        self.matches = [c for c in self.commands if c[0].startswith(typed)] if (
            typed.startswith("/")) else []
        if self.choices:
            self.matches = [c for c in self.choices if typed in c[0].lower()]
        self.chosen = self.first = 0
        self.draw()

    def offer(self, choices: list[tuple[str, str]], chosen: int = 0) -> None:
        self.choices = choices
        self.match("")
        self.chosen = chosen
        self.draw()

    def move(self, direction: int) -> None:
        self.chosen = (self.chosen + direction) % len(self.matches)
        self.draw()

    def draw(self) -> None:
        self.display = bool(self.matches)
        rows = max(3, self.app.size.height - 14)  # leave some of the chat in view
        self.first = max(self.chosen - rows + 1, min(self.first, self.chosen))
        width = max(len(name) for name, _ in self.choices or self.commands) + 2
        text = Text(no_wrap=True, overflow="ellipsis")
        for n, (name, what) in list(enumerate(self.matches))[self.first:self.first + rows]:
            chosen = n == self.chosen
            text.append(("› " if chosen else "  ") + name.ljust(width),
                        f"bold {WHITE}" if chosen else GREY)
            text.append(what + "\n", SOFT if chosen else DIM)
        text.right_crop(1)
        self.update(text)

    async def on_click(self, event: events.Click) -> None:
        n = self.first + event.y
        if n < len(self.matches):
            self.chosen = n
            await self.app.run_chosen()


class Entry(Vertical):
    """One entry in the chat."""


class Link(Static):
    """Opens a web page when clicked."""

    def __init__(self, text: str, url: str) -> None:
        super().__init__(plain(text), markup=False, classes="link")
        self.url = url

    def on_click(self) -> None:
        try:
            webbrowser.open(self.url)
        except (OSError, webbrowser.Error):
            pass  # the address is shown below it


class Name(Static):
    """A title to click: shows or hides what is under it."""

    def on_click(self) -> None:
        self.parent.toggle()


class Answer(Entry):
    """What CanvasPanda thought, did and said for one message.

    The thinking shows while it works and folds away when the answer comes,
    unless it was clicked before that.
    """

    def __init__(self) -> None:
        self.name_line = Name("", markup=False, classes="name")
        self.steps = Vertical(classes="steps")
        self.steps.display = False
        self.count = 0  # tools used
        self.clicked = False
        super().__init__(self.name_line, self.steps)
        self._draw_name()

    @property
    def has_steps(self) -> bool:
        return bool(self.steps.children)

    def _draw_name(self) -> None:
        text = Text("● CanvasPanda", f"bold {WHITE}")
        if self.has_steps:
            text.append("  ▼ hide thinking" if self.steps.display else "  ► show thinking", DIM)
            if self.count:
                text.append(f" · {self.count} step{'' if self.count == 1 else 's'}", DIM)
        self.name_line.update(text)

    def _show(self, visible: bool) -> None:
        self.steps.display = visible
        self._draw_name()

    def toggle(self) -> None:
        if self.has_steps:
            self.clicked = True
            self._show(not self.steps.display)
            self.app.keep_in_view(self, self.steps.display)

    async def add_step(self, text: str, is_tool: bool) -> None:
        first = not self.has_steps
        await self.steps.mount(label(f"└ {text}" if is_tool else text,
                                     "tool" if is_tool else "thought"))
        self.count += is_tool
        self._show(True if first and not self.clicked else self.steps.display)

    async def finish(self, reply: str, time_taken: str) -> None:
        if not self.clicked:
            self._show(False)
        await self.mount(Markdown(plain(reply), classes="reply"),
                         label(f"Done in {time_taken}", "dim"))


class Fold(Vertical):
    """A note whose lines can be hidden. They start shown."""

    def __init__(self, title: str, lines: list[Static]) -> None:
        self.title = title
        self.name_line = Name("", markup=False, classes="name")
        self.lines = Vertical(*lines, classes="lines")
        super().__init__(self.name_line, self.lines)
        self._draw_name()

    def _draw_name(self) -> None:
        self.name_line.update(Text(f"● {plain(self.title)}", f"bold {WHITE}").append(
            "  ▼ hide" if self.lines.display else "  ► show", DIM))

    def toggle(self) -> None:
        self.lines.display = not self.lines.display
        self._draw_name()
        self.app.keep_in_view(self, self.lines.display)


class ChatApp(App):
    ENABLE_COMMAND_PALETTE = False
    VERTICAL_BREAKPOINTS = [(0, "-short"), (SHORT, "-tall")]
    BINDINGS = [
        Binding("ctrl+c", "copy_or_quit", priority=True),
        Binding("ctrl+d", "leave", priority=True),
        Binding("ctrl+q", "leave", priority=True),
        Binding("ctrl+v", "paste", priority=True),
        Binding("escape", "cancel", priority=True),
        Binding("up", "up_down(-1)", priority=True),
        Binding("down", "up_down(1)", priority=True),
        Binding("tab", "fill_in", priority=True),
        Binding("pageup", "scroll_chat(-1)", priority=True),
        Binding("pagedown", "scroll_chat(1)", priority=True),
    ]
    CSS = f"""
    Screen {{ background: {BLACK}; color: {SOFT}; }}
    #top {{ height: 7; padding: 1 3 0 3; }}
    #panda {{ width: 17; }}
    #about {{ padding-top: 1; height: auto; }}
    .-short #top {{ height: 1; padding-top: 0; }}
    .-short #panda {{ display: none; }}
    .-short #about {{ padding-top: 0; }}
    #chat {{ height: 1fr; padding: 0 2; background: {BLACK};
             scrollbar-size-vertical: 1; scrollbar-color: {DIM}; scrollbar-background: {BLACK};
             scrollbar-color-hover: {GREY}; scrollbar-color-active: {WHITE};
             scrollbar-background-hover: {BLACK}; scrollbar-background-active: {BLACK}; }}
    Entry {{ height: auto; border-top: solid #3a3a3a; padding: 0 1; }}
    Entry Static {{ height: auto; }}
    .you {{ align-horizontal: right; }}
    .you Static {{ width: auto; max-width: 75%; color: {WHITE}; text-style: bold; }}
    .name {{ width: auto; }}
    .name:hover {{ background: #2a2a2a; }}
    Fold, .lines {{ height: auto; }}
    .link {{ width: auto; margin: 1 0 0 2; color: {WHITE}; text-style: bold underline; }}
    .link:hover {{ background: #2a2a2a; }}
    .steps {{ height: auto; padding-left: 2; margin-bottom: 1; }}
    .thought {{ color: {DIM}; text-style: italic; }}
    .tool, .detail {{ color: {GREY}; }}
    .detail, .dim {{ padding-left: 2; }}
    .dim {{ color: {DIM}; }}
    .title {{ color: {WHITE}; text-style: bold; }}
    .problem {{ color: {WHITE}; text-style: bold; padding-left: 2; }}
    .reply {{ padding: 0 0 0 2; margin: 0; background: {BLACK}; }}
    MarkdownH1, MarkdownH2, MarkdownH3 {{ content-align: left middle; color: {WHITE};
             text-style: bold; margin: 0 0 1 0; }}
    MarkdownFence {{ margin: 0 0 1 0; }}
    #status {{ height: 1; padding: 0 3; margin-top: 1; }}
    #menu {{ height: auto; padding: 0 3; }}
    #frame {{ border: round {GREY}; height: 3; margin: 0 1; padding: 0 1; }}
    #frame Static {{ width: 2; color: {WHITE}; text-style: bold; }}
    #box, #box:focus {{ border: none; height: 1; width: 1fr; padding: 0;
                       background: {BLACK}; background-tint: transparent; }}
    #box > .input--placeholder {{ color: {DIM}; }}
    #box > .input--cursor {{ background: {WHITE}; color: {BLACK}; text-style: none; }}
    #hint {{ height: 1; padding: 0 3; color: {DIM}; }}
    """

    def __init__(self, console: Any) -> None:
        super().__init__()
        self.bot = console
        self.register_theme(THEME)
        self.theme = "panda"
        self.answer: Answer | None = None       # what thinking and answers go into
        self.notes: Entry | None = None         # what other messages go into
        self.question: queue.Queue | None = None  # where the answer to a question goes
        self.question_entry: Entry | None = None
        self.draft = ""                         # typed before a question came up
        self.menu = Menu(console.commands)
        self.follow = True                      # stay at the newest message
        self.sent: list[str] = []
        self.recalled = 0
        self.recalled_text = ""                 # Up and Down go on past a command
        self.shown: dict[str, str] = {}         # what the changing lines say now

    def compose(self) -> Any:
        yield Horizontal(Panda(), Static(id="about"), id="top")
        chat = VerticalScroll(id="chat")
        chat.can_focus = False  # typing always goes to the box
        yield chat
        yield Static(id="status")
        yield self.menu
        yield Horizontal(Static("›"), Input(placeholder=PLACEHOLDER, id="box"), id="frame")
        yield Static(HINT, id="hint", markup=False)

    async def on_mount(self) -> None:
        self.chat = self.query_one("#chat")
        self.box = self.query_one("#box", Input)
        self.panda = self.query_one(Panda)
        self.box.focus()
        await self.tick()
        self.set_interval(0.05, self.tick)

    # --- drawing ---

    async def tick(self) -> None:
        """Draw what the other thread reported, and move what moves."""
        while True:
            try:
                what, args = self.bot.events.get_nowait()
            except queue.Empty:
                break
            await getattr(self, "show_" + what)(*args)
        if not self.bot.running:
            self.exit()
            return
        # Stay at the newest message, unless the user scrolls up. Not before the
        # chat fills the window: Textual would push it down to the bottom.
        fills = self.chat.max_scroll_y > 0
        if fills and self.follow and not self.chat.is_anchored:
            self.chat.anchor()
        elif not fills and self.chat.is_anchored:
            self.chat.anchor(False)
            self.chat.scroll_y = 0
        if not self.box.has_focus:
            self.box.focus()

        status = self.bot.status()
        self.panda.animate_as(bool(status) and not self.question)
        line = Text(no_wrap=True, overflow="ellipsis")
        if status and not self.question:
            line.append(DOTS[int(time.monotonic() * 2.5) % len(DOTS)] + "  ", WHITE)
            line.append(plain(status), GREY)
        self._set("#status", line)
        self._set("#hint", Text(CHOICE_HINT if self.menu.choices else
                                MENU_HINT if self.menu.display else HINT,
                                no_wrap=True, overflow="ellipsis"))

        about = Text(no_wrap=True, overflow="ellipsis")
        about.append("CanvasPanda", f"bold {WHITE}").append(f"  {__version__}", DIM)
        greeting, model, synced = self.bot.about()
        about.append("  " if self.size.height < SHORT else f"\n{plain(greeting)}\n", SOFT)
        about.append(plain(model), GREY).append(f"  {plain(synced)}", DIM)
        self._set("#about", about)

    def _set(self, selector: str, text: Text) -> None:
        """Update a line only if it changed."""
        if self.shown.get(selector) != text.plain:
            self.shown[selector] = text.plain
            self.query_one(selector, Static).update(text)

    def keep_in_view(self, answer: Answer | Fold, opened: bool) -> None:
        """After a click: don't let what opened push its title away."""
        if opened:
            self._read_back()
            self.call_after_refresh(self.chat.scroll_to_widget, answer.name_line, animate=False)
        else:
            self.call_after_refresh(self._follow_if_at_end)

    async def _answer(self) -> Answer:
        if self.answer is None:
            self.answer, self.notes = Answer(), None
            await self.chat.mount(self.answer)  # it must be there before anything goes into it
        return self.answer

    # Each of these draws one kind of event from Console.show().

    async def show_started(self) -> None:
        """A new command or message: what comes next gets its own entry."""
        self.answer = self.notes = None

    async def show_cleared(self) -> None:
        await self.chat.remove_children()

    async def show_user(self, text: str) -> None:
        await self.chat.mount(Entry(label(text), classes="you"))
        self._follow_newest()

    async def show_thought(self, text: str) -> None:
        await (await self._answer()).add_step(text, is_tool=False)

    async def show_tool(self, text: str) -> None:
        await (await self._answer()).add_step(text, is_tool=True)

    async def show_reply(self, text: str, time_taken: str) -> None:
        await (await self._answer()).finish(text, time_taken)
        self.answer = None

    async def show_note(self, title: str, lines: list[tuple[str, str]],
                        folds: bool = False) -> None:
        """A bold title, and lines as (text, CSS class)."""
        self.answer = None
        if self.notes is None:
            self.notes = Entry()
            await self.chat.mount(self.notes)
        shown = [label(text, css) for text, css in lines]
        if folds:
            await self.notes.mount(Fold(title, shown))
        else:
            await self.notes.mount(label("● " + title, "title"), *shown)

    async def show_question(self, title: str, text: str, prompt: str, error: str,
                            secret: bool, link: tuple[str, str] | None,
                            choices: list[tuple[str, str]], chosen: int,
                            answers: queue.Queue) -> None:
        lines: list[Static] = [label("● " + title, "title")]
        if link:
            lines += [Link(*link), label(link[1] + "\n", "dim")]
        lines.append(label(text, "detail"))
        if error:
            lines.append(label("! " + error, "problem"))
        if prompt:
            lines.append(label(prompt + ":", "detail"))
        entry = Entry(*lines)
        await self.chat.mount(entry)
        self.question, self.question_entry = answers, entry
        self.draft = self.box.value
        self.box.value = ""
        self.box.password = secret
        self.box.placeholder = "Paste it here (Esc to cancel)" if secret else (
            "Type to search" if choices else "Type your answer (Esc to cancel)")
        self.menu.offer(choices, chosen)
        self._follow_newest()

    async def _close_question(self, answer: str | None) -> None:
        """Send the answer. The question disappears from the chat."""
        answers, entry = self.question, self.question_entry
        self.question = self.question_entry = None
        self.menu.offer([])
        self.box.value, self.draft = self.draft, ""
        self.box.password = False
        self.box.placeholder = PLACEHOLDER
        await entry.remove()
        answers.put(answer)

    # --- typing ---

    async def on_event(self, event: events.Event) -> None:
        if isinstance(event, events.Paste):  # the box has one line, and would drop the others
            event = events.Paste(" ".join(event.text.split()))
        await super().on_event(event)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 3:  # right-click pastes, as in PowerShell
            self.action_paste()

    def action_paste(self) -> None:
        """Only reached when the terminal doesn't paste by itself."""
        if sys.platform != "win32":
            return
        try:
            self.box.insert_text_at_cursor(" ".join(clipboard.get_text().split()))
        except OSError:
            pass

    def on_input_changed(self, event: Input.Changed) -> None:
        if self.menu.choices:
            self.menu.match(event.value)
        elif self.question or event.value == self.recalled_text:
            self.menu.match("")
        else:
            self.recalled_text = ""
            self.menu.match(event.value)

    def on_resize(self) -> None:
        if self.menu.display:
            self.menu.draw()

    def action_fill_in(self) -> None:
        """Tab: put the chosen command in the box, without running it."""
        if self.menu.display and not self.menu.choices:
            self.box.value = self.menu.matches[self.menu.chosen][0]
            self.box.cursor_position = len(self.box.value)

    async def run_chosen(self) -> None:
        if self.menu.choices:
            picked = self.menu.choices.index(self.menu.matches[self.menu.chosen])
            await self._close_question(str(picked))
            return
        name = self.menu.matches[self.menu.chosen][0]
        if name.endswith(" "):  # it needs something typed after it
            self.action_fill_in()
        else:
            await self._send(name)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if self.menu.choices:
            if self.menu.matches:
                await self.run_chosen()
            return
        # The menu can be a moment behind when a whole command is pasted.
        fits = self.menu.display and self.menu.matches[self.menu.chosen][0].startswith(
            event.value.lower())
        if fits and not self.question:
            await self.run_chosen()
        else:
            await self._send(event.value.strip())

    async def _send(self, text: str) -> None:
        self.box.value = ""
        self.menu.match("")
        if self.question:
            await self._close_question(text)
        elif text:
            self.sent.append(text)
            self.recalled = len(self.sent)
            self.bot.submit(text)

    def action_up_down(self, direction: int) -> None:
        """Up and down: choose a command, or bring back messages sent before."""
        if self.menu.display:
            self.menu.move(direction)
            return
        if self.question or not self.sent:
            return
        self.recalled = max(0, min(self.recalled + direction, len(self.sent)))
        self.recalled_text = self.box.value = (self.sent + [""])[self.recalled]
        self.box.cursor_position = len(self.box.value)

    async def action_cancel(self) -> None:
        """Esc: throw away the line, or stop what is going on if it's empty."""
        if self.box.value:
            self.box.value = ""
        elif self.question:
            await self._close_question(None)
        else:
            self.bot.stop()

    async def action_copy_or_quit(self) -> None:
        """Ctrl+C: copy the selected text. With nothing selected, stop or leave."""
        text = self.screen.get_selected_text() or (
            "" if self.box.password else self.box.selected_text)
        if text:
            self.copy_to_clipboard(text)
            self.screen.clear_selection()
        elif self.question:
            await self._close_question(None)
        elif not self.bot.stop():
            self.exit()

    def copy_to_clipboard(self, text: str) -> None:
        if sys.platform != "win32":
            super().copy_to_clipboard(text)
            return
        try:
            clipboard.set_text(text)
        except OSError:
            pass

    def action_leave(self) -> None:
        self.exit()

    def action_scroll_chat(self, direction: int) -> None:
        if direction < 0:
            self._read_back()
            self.chat.scroll_page_up(animate=False)
        else:
            self.chat.scroll_page_down(animate=False, on_complete=self._follow_if_at_end)

    def _read_back(self) -> None:
        """New messages don't scroll the chat, until the user is back at the end."""
        self.follow = False
        self.chat.release_anchor()

    def _follow_newest(self) -> None:
        self.follow = True
        if self.chat.is_anchored:
            self.chat.anchor()

    def _follow_if_at_end(self) -> None:
        if self.chat.is_vertical_scroll_end:
            self._follow_newest()
