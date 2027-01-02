"""Which AI answers: OpenRouter, or a model on this computer with llama.cpp.

The OpenRouter key is only asked for, and its key and balance only checked, while
OpenRouter is the one chosen.
"""

from __future__ import annotations

from . import config, keys, llama, models
from .brain import Brain, BrainError, current_model
from .ui import ask, bullet, choose, clean, flashing

OPENROUTER, LLAMA = "openrouter", "llama"


def current() -> str:
    """The chosen one, or "" before the first choice."""
    chosen = config.get("CANVASPANDA_PROVIDER")
    if chosen in (OPENROUTER, LLAMA):
        return chosen
    return OPENROUTER if config.get_api_key() else ""  # set up before there was a choice


def label() -> str:
    """The model in use, for the top of the window."""
    if current() == LLAMA:
        name, device = llama.name_of(llama.load_state().get("model", "")), llama.runs_on()
        return f"{name} running on {device}" if device else f"{name} on this computer"
    return current_model().split("/")[-1] if current() else "no AI chosen yet"


def choose_provider() -> bool:
    """Choose, and set up what the choice needs. True if a key was just checked."""
    options = [
        ("OpenRouter", "online; better answers, needs a key and some credit"),
        ("Llama", "on this computer with llama.cpp; free and private"),
    ]
    now = current()
    picked = choose("Which AI should CanvasPanda use?",
                    "You can change this any time with /provider",
                    options, 1 if now == LLAMA else 0)
    linked = False
    if picked == 0:
        if not config.get_api_key():
            linked = keys.link_openrouter("CanvasPanda needs an OpenRouter key to reach its AI model.")
        config.save(CANVASPANDA_PROVIDER=OPENROUTER)
        llama.stop()
    else:
        pick_local_model(search=not (llama.models() and llama.load_state().get("server")))
        config.save(CANVASPANDA_PROVIDER=LLAMA)
    return linked


def pick_local_model(search: bool = False) -> bool:
    """Choose one of the models on this computer. Returns whether it changed."""
    while True:
        if search:
            _search()
        found = llama.models()
        now = llama.load_state().get("model")
        options = [(m.name, f"{m.size / 1e9:.1f} GB" + ("  (in use)" if m.path == now else ""))
                   for m in found]
        options.append(("Search again", "look for new models on this computer"))
        picked = choose("Choose a model", "These are the models on this computer.", options,
                        next((n for n, m in enumerate(found) if m.path == now), 0))
        if picked < len(found):
            llama.save_state(model=found[picked].path)
            return found[picked].path != now
        search = True


def _search() -> None:
    with flashing("Searching for llama.cpp and your models") as flash:
        llama.find(flash.update)
    error = ""
    while not llama.load_state().get("server"):
        path = ask("Where is llama.cpp?",
                   f"{llama.SERVER_NAME} wasn't found. In File Explorer, right-click it, choose "
                   "Copy as path, and paste that here.", f"Path of {llama.SERVER_NAME}", error)
        error = "That program doesn't run."
        llama.use_best_server([path] if path else [])
    error = ""
    while not llama.models():
        folder = ask("Where are your models?",
                     "No models were found. Models for llama.cpp are files that end in .gguf",
                     "Path of the folder they are in", error)
        error = "There are no .gguf models in that folder."
        llama.save_state(folders=[folder] if folder else [])


def connect(checked: bool = False) -> Brain:
    """Make the chosen AI ready to answer, asking for anything that is missing.

    `checked` means the OpenRouter key was checked a moment ago.
    """
    if not current():
        checked = choose_provider()
    if current() == OPENROUTER:
        if not checked:
            keys.ensure_openrouter()
        return Brain()
    if not llama.load_state().get("model"):
        pick_local_model(search=True)
    with flashing("Starting") as flash:
        running = llama.start(llama.load_state()["model"], flash.update)
    slow = running.where == "processor only"
    bullet(f"{clean(llama.name_of(running.model))} is ready",
           f"{running.where}{', so it will be slow' if slow else ''}")
    if not running.has_tools:
        bullet("This model can't use tools", "It can't look up your homework. Choose another with /model")
    return llama.brain(running)


def background_brain() -> Brain:
    """The chosen AI without asking anything, or a BrainError if it isn't ready."""
    if current() == OPENROUTER:
        return Brain()
    model = llama.load_state().get("model")
    if current() != LLAMA or not model:
        raise BrainError("No AI is set up yet; run canvaspanda to choose one")
    return llama.brain(llama.start(model))


def change_model(argument: str = "") -> bool:
    """/model, for whichever is chosen. Returns whether it changed."""
    if current() == LLAMA:
        return pick_local_model(search=not llama.models())
    return models.model_command(argument)
