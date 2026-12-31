"""
CanvasPanda brain: a plain OpenRouter chatbot.

Talks to the OpenAI-compatible chat completions endpoint with the key from
apikey.txt (see config.py). agent.py adds the tools.
"""

from __future__ import annotations

from typing import Any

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


class BrainError(RuntimeError):
    """Raised when the brain cannot be configured or the API call fails.

    `status` is OpenRouter's HTTP status; 401 means the key is not valid.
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
    """Stateful wrapper around one OpenRouter chat conversation."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        system_prompt: str | None = DEFAULT_SYSTEM_PROMPT,
    ) -> None:
        self.api_key = api_key or load_api_key()
        self.model = model or current_model()
        self.history: list[dict[str, str]] = []
        self.system_prompt = system_prompt
        self.session = requests.Session()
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
        body: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            body.update(tools=tools, tool_choice=tool_choice)
        try:
            resp = self.session.post(
                OPENROUTER_URL, json=body, timeout=REQUEST_TIMEOUT_SECONDS
            )
        except requests.RequestException as exc:
            raise BrainError(f"OpenRouter request failed: {exc}") from exc
        if resp.status_code != 200:
            raise BrainError(
                f"OpenRouter returned {resp.status_code}: {_reason(resp)}", resp.status_code
            )
        try:
            message = resp.json()["choices"][0]["message"]
            message["role"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise BrainError(f"Unexpected OpenRouter response: {resp.text[:500]}") from exc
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
