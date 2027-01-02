"""Running a model on this computer with llama.cpp.

find() looks for llama-server and .gguf models that are already here. start() runs
one model at a time, in the background, and stop() ends it. What was found and
chosen is kept in llama.json.

Nothing here turns Vulkan on: it is part of some builds of llama.cpp. When there are
several, the one that can see a graphics card through Vulkan is used.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

from . import config
from .brain import Brain, BrainError

WINDOWS = sys.platform == "win32"
SERVER_NAME = "llama-server.exe" if WINDOWS else "llama-server"
CONTEXT = 16_384           # tokens; more needs more graphics memory
ANSWER_TOKENS = 3_000      # room left for thinking and the answer
CHARS_PER_TOKEN = 2.6      # on the low side, for dates, ids and JSON
MIN_MODEL_BYTES = 50_000_000
SEARCH_SECONDS = 90
LOAD_SECONDS = 600
MOSTLY_GPU = 0.4    # with less than this share on the CPU, it counts as GPU
SKIPPED_FOLDERS = {
    "$recycle.bin", "windows", "programdata", "system volume information", "recovery",
    "node_modules", ".git", "__pycache__", "site-packages", "temp", "winsxs",
}
NOT_CHAT = re.compile(r"mmproj|embed|rerank|^ggml-vocab", re.I)  # helpers for other models
SHARD = re.compile(r"-(\d{5})-of-\d{5}$")
Progress = Callable[[str], None]


# --- what is on this computer ------------------------------------------------

def load_state() -> dict[str, Any]:
    """{"server", "device", "folders", "model"}, as far as known."""
    try:
        state = json.loads((config.DATA_DIR / "llama.json").read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(**changes: Any) -> None:
    config.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    (config.DATA_DIR / "llama.json").write_text(
        json.dumps({**load_state(), **changes}, indent=2), encoding="utf-8")


def has_server() -> bool:
    return os.path.isfile(load_state().get("server", ""))


def models_folder() -> Path:
    """Where downloads.py puts models."""
    return config.DATA_DIR / "models"


def find(on_progress: Progress) -> None:
    """Search the computer for llama-server and models, and remember where they are."""
    servers, folders = [], set()
    if found := shutil.which("llama-server"):
        servers.append(found)
    deadline = time.monotonic() + SEARCH_SECONDS
    for root, depth in _places():
        for folder, names in _walk(root, depth, on_progress, deadline):
            for name in names:
                if name.lower() == SERVER_NAME:
                    servers.append(os.path.join(folder, name))
                elif name.lower().endswith(".gguf"):
                    folders.add(folder)
    save_state(folders=sorted(folders))
    use_best_server(servers, on_progress)


def _places() -> list[tuple[str, int]]:
    """Where to look, and how many folders deep."""
    places = [(os.environ[name], 6) for name in ("LLAMA_CACHE", "HF_HOME") if os.environ.get(name)]
    places.append((str(Path.home()), 9))
    if WINDOWS:
        places += [(f"{letter}:\\", 5) for letter in string.ascii_uppercase
                   if os.path.isdir(f"{letter}:\\")]
    else:
        places += [("/opt", 5), ("/usr/local", 5)]
    return places


def _walk(root: str, depth: int, on_progress: Progress, deadline: float):
    home = os.path.normcase(str(Path.home()))
    base = root.rstrip("\\/").count(os.sep)
    for folder, subfolders, names in os.walk(root):
        on_progress(f"looking in {folder}")
        if time.monotonic() > deadline:
            return
        if folder.count(os.sep) - base >= depth:
            subfolders.clear()
        subfolders[:] = [
            s for s in subfolders if s.lower() not in SKIPPED_FOLDERS
            # Home was searched already, when this is a whole drive.
            and os.path.normcase(os.path.join(folder, s)) != home
        ]
        yield folder, names


def use_best_server(servers: list[str], on_progress: Progress = lambda step: None) -> bool:
    """Remember the first llama-server with a Vulkan card, else the best there is."""
    best: tuple[int, str, str] | None = None
    for server in dict.fromkeys(os.path.realpath(s) for s in servers):
        on_progress(f"checking {server}")
        cards = devices(server)
        if cards is None:
            continue  # it doesn't run
        vulkan = [d for d in cards if d.startswith("Vulkan")]
        device = (vulkan or cards or [""])[0]
        rank = 2 if vulkan else 1 if cards else 0
        if best is None or rank > best[0]:
            best = (rank, server, device)
    if best:
        save_state(server=best[1], device=best[2])
    return best is not None


def devices(server: str) -> list[str] | None:
    """Graphics cards a llama-server can use, like "Vulkan · AMD Radeon RX 7600"."""
    output = _output(server, "--list-devices")
    if output is None:
        return None
    return [f"{kind.rstrip('0123456789')} · {name}" for kind, name in
            re.findall(r"^\s+(\w+): (.+?) \(\d+ MiB", output, re.M)
            if kind not in ("BLAS", "CPU")]


def _output(server: str, option: str) -> str | None:
    try:
        done = subprocess.run(
            [server, option], capture_output=True, text=True, errors="replace", timeout=30,
            stdin=subprocess.DEVNULL, creationflags=0x08000000 if WINDOWS else 0,  # no window
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout + done.stderr


@dataclass(frozen=True)
class Model:
    path: str
    size: int

    @property
    def name(self) -> str:
        return name_of(self.path)


def name_of(path: str) -> str:
    return SHARD.sub("", Path(path).stem)


def models() -> list[Model]:
    """Chat models in the folders find() saw and in our own, so new downloads there show up too."""
    found: dict[str, Model] = {}
    for folder in [*load_state().get("folders", []), str(models_folder())]:
        try:
            files = [f for f in Path(folder).iterdir() if f.suffix.lower() == ".gguf"]
            for file in files:
                shard = SHARD.search(file.stem)
                if NOT_CHAT.search(file.name) or (shard and int(shard[1]) != 1):
                    continue
                parts = [f for f in files if f == file or (shard and name_of(str(f)) == name_of(str(file)))]
                size = sum(f.stat().st_size for f in parts)
                if size >= MIN_MODEL_BYTES:
                    found.setdefault(os.path.realpath(file), Model(str(file), size))
        except OSError:
            continue  # the folder is gone, or a link in it is broken
    return sorted(found.values(), key=lambda m: m.name.lower())


# --- running one -------------------------------------------------------------

@dataclass
class _Running:
    process: subprocess.Popen
    model: str
    url: str
    key: str
    where: str       # "Vulkan · AMD Radeon RX 7600", or "processor only"
    has_tools: bool
    runs_on: str = ""  # "GPU", "CPU" or "GPU + CPU"; "" if llama.cpp didn't say


_running: _Running | None = None
_lock = threading.RLock()


def log_path() -> Path:
    return config.DATA_DIR / "llama.log"


def start(model: str, on_progress: Progress = lambda step: None) -> _Running:
    """Run a model, unless it is running already, and wait until it can answer."""
    global _running
    with _lock:
        if _running and _running.model == model and _running.process.poll() is None:
            return _running
        stop()
        state = load_state()
        server = state.get("server", "")
        if not os.path.isfile(server):
            raise BrainError("llama.cpp isn't where it was. Type /provider to find it again")
        if not os.path.isfile(model):
            raise BrainError(f"{name_of(model)} isn't there any more. Type /model to choose another")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        key = secrets.token_urlsafe(24)  # so web pages and other programs can't use it
        command = [server, "-m", model, "--host", "127.0.0.1", "--port", str(port),
                   "-c", str(CONTEXT), "-np", "1", "--jinja",
                   "-lv", "4"]  # for what _where() reads
        # Newer versions put as much on the graphics card as fits; older ones put
        # nothing there unless told.
        if not re.search(r"gpu-layers.{0,300}?auto", _output(server, "--help") or "", re.S):
            command += ["-ngl", "99"]
        with open(log_path(), "wb") as log:
            try:
                # It shares this terminal, so closing the terminal ends it too.
                process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    env={**os.environ, "LLAMA_API_KEY": key},
                )
            except OSError as exc:
                raise BrainError(f"llama.cpp couldn't start: {exc}") from exc
        _running = _Running(process, model, f"http://127.0.0.1:{port}", key, "", True)
        try:
            _wait(_running, on_progress)
        except BaseException:  # Esc as well
            stop()
            raise
        _running.where = _where(state.get("device", ""))
        _running.runs_on = _runs_on(_log(), _running.where)
        _running.has_tools = _has_tools(_running)
        return _running


def _wait(running: _Running, on_progress: Progress) -> None:
    deadline = time.monotonic() + LOAD_SECONDS
    session = _session(running.key)
    while time.monotonic() < deadline:
        on_progress(name_of(running.model))
        if running.process.poll() is not None:
            raise BrainError(f"{name_of(running.model)} couldn't start: {_last_error(running.process.returncode)}")
        try:
            if session.get(running.url + "/health", timeout=5).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(0.2)
    raise BrainError(f"{name_of(running.model)} took too long to load")


def _session(key: str) -> requests.Session:
    session = requests.Session()
    session.trust_env = False  # a school's proxy can't reach this computer
    session.headers["Authorization"] = f"Bearer {key}"
    return session


def _log() -> str:
    try:
        return log_path().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _last_error(code: int) -> str:
    # Without what is only information, like "rope_finetuned = unknown".
    log = "\n".join(line for line in _log().splitlines() if not re.match(r"[\d.]+ [DIT] ", line))
    if re.search(r"out of (device |host )?memory|ErrorOutOf\w*Memory|failed to allocate", log, re.I):
        return "it needs more memory than there is. Try a smaller model"
    lines = [line for line in log.splitlines() if re.search(r"error|failed|unknown", line, re.I)]
    return f"{lines[0].strip()[:200]} (details in {log_path()})" if lines else (
        f"llama.cpp stopped with code {code}. See {log_path()}")


def _where(device: str) -> str:
    """What it runs on, from what llama.cpp reported while loading."""
    used = re.search(r"using device (\w+?)\d* \((.+?)\) \(", _log())
    if used:  # with two cards, the one it picked
        device = f"{used[1]} · {used[2]}"
    layers = re.findall(r"offloaded (\d+)/(\d+) layers", _log())
    if not device or (layers and layers[-1][0] == "0"):
        return "processor only"
    if layers and layers[-1][0] != layers[-1][1]:
        return f"{device}, {layers[-1][0]} of {layers[-1][1]} layers"
    return device


def _runs_on(log: str, where: str) -> str:
    """Where the model was loaded, which is where its answers are worked out."""
    if where == "processor only":
        return "CPU"
    layers = re.findall(r"offloaded (\d+)/(\d+) layers", log)
    if not layers:
        return ""
    sizes = {"GPU": 0.0, "CPU": 0.0}
    for name, size in re.findall(r"(\S+) model buffer size = +([\d.]+) MiB", log):
        sizes["CPU" if re.match(r"CPU|AMX|BLAS|\w+_Host", name) else "GPU"] += float(size)
    # Some models keep big parts on the CPU even with every layer "offloaded". A little
    # always stays there.
    split = layers[-1][0] != layers[-1][1] or sizes["CPU"] > MOSTLY_GPU * sum(sizes.values())
    return "GPU + CPU" if split else "GPU"


def runs_on() -> str:
    """What the running model uses, or "" if none is running."""
    running = _running
    return running.runs_on if running and running.process.poll() is None else ""


def _has_tools(running: _Running) -> bool:
    """False only if llama.cpp says the model's chat format has no tools."""
    try:
        props = _session(running.key).get(running.url + "/props", timeout=10).json()
        return props["chat_template_caps"].get("supports_tools") is not False
    except (requests.RequestException, KeyError, TypeError, ValueError, AttributeError):
        return True


def brain(running: _Running) -> Brain:
    """A Brain for a running model. Any error in it stops the model."""
    made = Brain(
        running.key, name_of(running.model), local_url=running.url + "/v1/chat/completions",
        context_chars=int((CONTEXT - ANSWER_TOKENS) * CHARS_PER_TOKEN),
    )
    made.on_error = lambda: stop(running)
    return made


def stop(only: _Running | None = None) -> None:
    """End the running model, which frees its memory. With `only`, not a newer one."""
    global _running
    with _lock:
        if only and only is not _running:
            return
        running, _running = _running, None
    if running and running.process.poll() is None:
        running.process.terminate()
        try:
            running.process.wait(5)
        except subprocess.TimeoutExpired:
            running.process.kill()


def runs(brain: Brain) -> bool:
    """Whether the model behind a local Brain is still there, and not a newer one."""
    running = _running
    return bool(running) and running.key == brain.api_key and running.process.poll() is None


def kill() -> None:
    """Like stop(), but without waiting for a start() in progress."""
    if _running and _running.process.poll() is None:
        _running.process.kill()


atexit.register(kill)
