"""`canvaspanda model` and /model: choose which AI model CanvasPanda uses."""

from __future__ import annotations

import difflib
import re
from typing import Any

import requests

from . import config
from .brain import DEFAULT_MODEL, current_model
from .ui import ask, bullet, flashing

LIST_URL = "https://openrouter.ai/api/v1/models"
MIN_CONTEXT = 64_000  # the brief, several long PDFs and the conversation
MIN_SIMILARITY = 0.5


def model_command(argument: str = "") -> bool:
    """Ask for a model and save it. Returns whether it changed.

    `argument` answers the question ahead of time: a model id or "default".
    """
    current = current_model()
    if argument.lower() == "default":
        return _use(DEFAULT_MODEL)
    try:
        with flashing("Getting the list of models"):
            resp = requests.get(LIST_URL, timeout=30)
            resp.raise_for_status()
            models = {m["id"]: m for m in resp.json()["data"]}
    except (requests.RequestException, KeyError, TypeError, ValueError):
        bullet("Model not changed", "Couldn't get the list of models from OpenRouter.")
        return False

    typed, error = tidy_id(argument), ""
    while True:
        if not typed:
            typed = tidy_id(ask(
                "Choose the AI model",
                f"You are using {current}\n\n"
                "Type a model's name or ID from https://openrouter.ai/models\n"
                f'Type "default" for {DEFAULT_MODEL}',
                "Model (Enter keeps the current one)", error,
            ))
        if not typed:
            bullet("Model not changed", current)
            return False
        if typed.lower() == "default":
            return _use(DEFAULT_MODEL)
        model_id = next((m for m in models if m.lower() == typed.lower()), None)
        guess = model_id or closest(typed, models)
        if guess is None:
            typed, error = "", f"There is no model like {typed!r} on OpenRouter."
            continue
        problems = missing_requirements(models[guess])
        if problems:
            typed, error = "", f"CanvasPanda can't use {guess}: {', '.join(problems)}."
            continue
        if model_id is None:
            answer = ask("Choose the AI model", f"{typed!r} isn't an exact match.",
                         f"Did you mean {guess}, {price(models[guess])}? [Y/n]")
            if answer.lower() not in ("", "y", "yes"):
                typed, error = "", ""
                continue
        return _use(guess, price(models[guess]))


def _use(model_id: str, detail: str = "") -> bool:
    changed = model_id != current_model()
    # The default is saved as empty, so a later version can change it.
    config.save(CANVASPANDA_MODEL="" if model_id == DEFAULT_MODEL else model_id)
    bullet(f"Now using {model_id}" if changed else f"Already using {model_id}", detail)
    return changed


def tidy_id(text: str) -> str:
    """What was typed or pasted, without a web address around it."""
    return re.sub(r"^(https?://)?openrouter\.ai/", "", text.strip(), flags=re.I).strip("/")


def closest(typed: str, models: dict[str, dict[str, Any]]) -> str | None:
    """The id most like what was typed, or None if nothing is close."""
    def simple(text: str) -> str:
        return re.sub(r"[^a-z0-9.:/]+", "-", text.lower()).strip("-")

    def similarity(model: dict[str, Any]) -> float:
        full = simple(model["id"])
        names = (full, full.split("/")[-1], simple((model.get("name") or "").split(": ")[-1]))
        return max(difflib.SequenceMatcher(None, simple(typed), n).ratio() for n in names)

    options = [m for m in models.values() if not m["id"].endswith(":batch")]
    if not options:
        return None
    best = max(options, key=lambda m: (similarity(m), -len(m["id"])))
    return best["id"] if similarity(best) >= MIN_SIMILARITY else None


def missing_requirements(model: dict[str, Any]) -> list[str]:
    problems = []
    if model["id"].endswith(":batch"):
        problems.append("it is for delayed jobs, not chatting")
    if "text" not in ((model.get("architecture") or {}).get("output_modalities") or []):
        problems.append("it can't answer in text")
    if "tools" not in (model.get("supported_parameters") or []):
        problems.append("it can't use tools, so it can't look up your homework")
    if (model.get("context_length") or 0) < MIN_CONTEXT:
        problems.append("it can't read enough text at once")
    return problems


def price(model: dict[str, Any]) -> str:
    """"$0.03 in / $0.15 out per million tokens"."""
    try:
        cost = [float(model["pricing"][k]) * 1_000_000 for k in ("prompt", "completion")]
    except (KeyError, TypeError, ValueError):
        return "price unknown"
    if min(cost) < 0:  # routers that pick a model for you
        return "price varies"
    return f"${cost[0]:.2f} in / ${cost[1]:.2f} out per million tokens"
