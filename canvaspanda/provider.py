"""Which AI answers: OpenRouter, or a model on this computer with llama.cpp.

The OpenRouter key is only asked for, and its key and balance only checked, while
OpenRouter is the one chosen.
"""

from __future__ import annotations

from . import config, downloads, keys, llama, models
from .brain import Brain, BrainError, current_model
from .ui import ask, bullet, choose, clean, flashing

OPENROUTER, LLAMA = "openrouter", "llama"
VULKAN = [b.name for b in downloads.BUILDS].index("Vulkan")  # chosen at first in the lists
QWEN = [o.name for o in downloads.OFFERS].index("Qwen3.5 4B")


def current() -> str:
    """The chosen one, or "" before the first choice.

    A key saved before there was a choice doesn't count: nothing may ask about OpenRouter
    until it is chosen.
    """
    chosen = config.get("CANVASPANDA_PROVIDER")
    return chosen if chosen in (OPENROUTER, LLAMA) else ""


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
        pick_local_model(search=not (llama.models() and llama.has_server()))
        config.save(CANVASPANDA_PROVIDER=LLAMA)
    return linked


def pick_local_model(search: bool = False) -> bool:
    """Choose one of the models on this computer, or download one. Returns whether it changed.

    Without llama.cpp, it is installed first.
    """
    while True:
        if search:
            with flashing("Searching for llama.cpp and your models") as flash:
                llama.find(flash.update)
        _ensure_server()
        found = llama.models()
        now = llama.load_state().get("model")
        if not found:
            if path := _download_model("Would you like to download a model?", "You have no models yet."):
                llama.save_state(model=path)
                return path != now
            continue
        options = [(m.name, f"{m.size / 1e9:.1f} GB" + ("  (in use)" if m.path == now else ""))
                   for m in found]
        options += [("Search again", "look for new models on this computer"),
                    ("Download a model", "choose from a few small ones")]
        picked = choose("Choose a model", "These are the models on this computer.", options,
                        next((n for n, m in enumerate(found) if m.path == now), 0))
        if picked == len(found) + 1:
            path = _download_model("Download a model", "")
            if not path:
                continue
        elif picked == len(found):
            search = True
            continue
        else:
            path = found[picked].path
        llama.save_state(model=path)
        return path != now


def _ensure_server() -> None:
    """Install llama.cpp, or ask where it is, if it wasn't found."""
    error = ""
    while not llama.has_server():
        options = [(b.name, b.what) for b in downloads.BUILDS] if llama.WINDOWS else []
        options.append(("I already have it", "type where it is"))
        picked = choose("Would you like to install llama.cpp?" if llama.WINDOWS else "llama.cpp wasn't found",
                        error or "It runs the model, and wasn't found on this computer. Choose the "
                        "version for your graphics card.", options,
                        VULKAN if llama.WINDOWS else 0)
        if picked == len(options) - 1:
            path = ask("Where is llama.cpp?",
                       f"In File Explorer, right-click {llama.SERVER_NAME}, choose Copy as path, and "
                       "paste that here.", f"Path of {llama.SERVER_NAME}")
            error = "" if path and llama.use_best_server([path]) else "That program doesn't run."
            continue
        build = downloads.BUILDS[picked]
        try:
            with flashing(f"Installing llama.cpp for {build.name}") as flash:
                downloads.install_llama(build, flash.update)
            bullet("llama.cpp is installed", llama.load_state().get("device") or "runs on the processor")
        except downloads.DownloadError as exc:
            error = str(exc)


def _download_model(title: str, text: str) -> str:
    """Returns the path of the chosen model, or "" if a folder with models was given instead."""
    error = ""
    about = "Bigger ones are usually better, and need more graphics memory."
    options = [(offer.name, offer.what) for offer in downloads.OFFERS]
    options.append(("I already have one", "type the folder it is in"))
    while True:
        picked = choose(title, error or f"{text} {about}".strip(), options, QWEN)
        if picked == len(options) - 1:
            folder = ask("Where are your models?", "Models for llama.cpp are files that end in .gguf",
                         "Path of the folder they are in")
            before = llama.load_state().get("folders", [])
            count = len(llama.models())
            llama.save_state(folders=[*before, folder] if folder and folder not in before else before)
            if len(llama.models()) > count:
                return ""
            llama.save_state(folders=before)
            error = "There are no new .gguf models in that folder."
            continue
        offer = downloads.OFFERS[picked]
        try:
            with flashing(f"Downloading {offer.name}") as flash:
                return downloads.get_model(offer, flash.update)
        except downloads.DownloadError as exc:
            error = str(exc)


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
    if not (llama.load_state().get("model") and llama.has_server()):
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
