"""
CanvasPanda brain: a plain chatbot.

Talks to an OpenAI-compatible chat completions endpoint: OpenRouter with the key
from apikey.txt (see config.py), or a model on this computer (see llama.py).
agent.py adds the tools.
"""

from __future__ import annotations

import json
from typing import Any, Callable

import requests

from . import config

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1214"
DEFAULT_SYSTEM_PROMPT = (
    "You are CanvasPanda, a concise homework and announcement assistant "
    "for a student."
)
KEY_URL = "https://openrouter.ai/api/v1/key"
BALANCE_URL = "https://openrouter.ai/api/v1/credits"
KEYS_URL = "https://openrouter.ai/settings/keys"
CREDITS_URL = "https://openrouter.ai/settings/credits"
REQUEST_TIMEOUT_SECONDS = 120
LOCAL_TIMEOUT_SECONDS = 600  # without hearing anything


class BrainError(RuntimeError):
    """Raised when the brain cannot be configured or the API call fails.

    `status` is the HTTP status; 401 from OpenRouter means the key is not valid.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def current_model() -> str:
    """The model chosen with `canvaspanda model`, or the default."""
    return config.get("CANVASPANDA_MODEL") or DEFAULT_MODEL


def load_api_key() -> str:
    """Return the OpenRouter key stored in apikey.txt."""
    key = config.get_api_key()
    if not key:
        raise BrainError("No OpenRouter key yet; run canvaspanda to add one", 401)
    return key


def check_api_key(key: str) -> bool:
    """Ask OpenRouter whether a key is valid."""
    try:
        resp = requests.get(
            KEY_URL, headers={"Authorization": f"Bearer {key}"}, timeout=30
        )
    except requests.RequestException as exc:
        raise BrainError(f"Could not reach OpenRouter: {type(exc).__name__}") from exc
    if resp.status_code == 401:  # not 403, which can be a school network's filter
        return False
    if not resp.ok:
        raise BrainError(f"OpenRouter returned {resp.status_code}")
    return True


def get_balance(key: str) -> float | None:
    """Dollars this key can still spend, or None if that can't be checked."""
    headers = {"Authorization": f"Bearer {key}"}
    try:
        credits = requests.get(BALANCE_URL, headers=headers, timeout=15).json()["data"]
        left = float(credits["total_credits"]) - float(credits["total_usage"])
        limit = requests.get(KEY_URL, headers=headers, timeout=15).json()["data"]
        if limit.get("limit_remaining") is not None:
            left = min(left, float(limit["limit_remaining"]))
    except (requests.RequestException, KeyError, TypeError, ValueError, AttributeError):
        return None
    return left


class Brain:
    """Stateful wrapper around one chat conversation.

    A `local` one is a model on this computer. It reads at most `context_chars`, and
    its answer comes in pieces: `on_progress` hears about each, and can raise to stop it.
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        system_prompt: str | None = DEFAULT_SYSTEM_PROMPT,
        local_url: str = "",
        context_chars: int | None = None,
    ) -> None:
        self.api_key = api_key or load_api_key()
        self.model = model or current_model()
        self.history: list[dict[str, str]] = []
        self.system_prompt = system_prompt
        self.local = bool(local_url)
        self.url = local_url or OPENROUTER_URL
        self.service = "Llama" if self.local else "OpenRouter"
        self.context_chars = context_chars
        self.on_progress: Callable[[str], None] = lambda step: None
        self.on_error: Callable[[], None] = lambda: None  # before a BrainError is raised
        self.session = requests.Session()
        self.session.trust_env = not self.local  # a school's proxy can't reach this computer
        self.session.headers.update(
            {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "X-Title": "CanvasPanda",
            }
        )

    def reset(self) -> None:
        """Forget the conversation so far."""
        self.history.clear()

    def _messages(self) -> list[dict[str, str]]:
        msgs: list[dict[str, str]] = []
        if self.system_prompt:
            msgs.append({"role": "system", "content": self.system_prompt})
        msgs.extend(self.history)
        return msgs

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
    ) -> dict[str, Any]:
        """Send messages as they are and return the model's message."""
        try:
            return self._complete(messages, tools, tool_choice)
        except BrainError:
            self.on_error()
            raise

    def _complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, tool_choice: str,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            body.update(tools=tools, tool_choice=tool_choice)
        if self.local:
            body.update(stream=True, return_progress=True)
        try:
            resp = self.session.post(
                self.url, json=body, stream=self.local,
                timeout=LOCAL_TIMEOUT_SECONDS if self.local else REQUEST_TIMEOUT_SECONDS,
            )
            if self.local and resp.status_code == 200:
                with resp:  # closing it early makes llama.cpp stop too
                    return self._read_pieces(resp)
        except requests.RequestException as exc:
            raise BrainError(f"{self.service} request failed: {exc}") from exc
        if resp.status_code != 200:
            raise BrainError(
                f"{self.service} returned {resp.status_code}: {_reason(resp)}", resp.status_code
            )
        try:
            message = resp.json()["choices"][0]["message"]
            message["role"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise BrainError(f"Unexpected {self.service} response: {resp.text[:500]}") from exc
        return message

    def _read_pieces(self, resp: requests.Response) -> dict[str, Any]:
        """Put a streamed answer together into one message."""
        text, thinking, calls, finished = "", "", {}, False
        for line in resp.iter_lines():
            if not line.startswith(b"data: ") or line == b"data: [DONE]":
                continue
            try:
                data = json.loads(line[6:])
                if "error" in data:
                    raise BrainError(f"Llama stopped: {data['error'].get('message')}")
                if progress := data.get("prompt_progress"):
                    percent = 100 * progress["processed"] // max(progress["total"], 1)
                    self.on_progress(f"reading {percent}%")
                for choice in data.get("choices") or []:
                    finished = finished or bool(choice.get("finish_reason"))
                    delta = choice.get("delta") or {}
                    text += delta.get("content") or ""
                    thinking += delta.get("reasoning_content") or ""
                    for piece in delta.get("tool_calls") or []:
                        call = calls.setdefault(piece["index"], {
                            "id": f"call_{piece['index']}", "type": "function",
                            "function": {"name": "", "arguments": ""}})
                        call["id"] = piece.get("id") or call["id"]
                        for part, value in (piece.get("function") or {}).items():
                            call["function"][part] += value or ""
                    if delta.get("content") or delta.get("reasoning_content") or calls:
                        self.on_progress("writing" if text or calls else "")
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise BrainError(f"Unexpected Llama response: {line[:300]!r}") from exc
        if not finished:
            raise BrainError("Llama stopped before it finished")
        message: dict[str, Any] = {"role": "assistant", "content": text}
        if thinking:
            message["reasoning"] = thinking
        if calls:
            message["tool_calls"] = [calls[n] for n in sorted(calls)]
        return message

    def chat(self, user_message: str) -> str:
        """Send one user message, keep the exchange in history, return the reply."""
        self.history.append({"role": "user", "content": user_message})
        try:
            reply = self.complete(self._messages()).get("content") or ""
        except BrainError:
            self.history.pop()
            raise
        self.history.append({"role": "assistant", "content": reply})
        return reply


def _reason(resp: requests.Response) -> str:
    if resp.status_code == 402:
        return f"your balance is too low. Add credits at {CREDITS_URL}"
    try:
        return resp.json()["error"]["message"]
    except (KeyError, TypeError, ValueError):
        return resp.text[:300]
