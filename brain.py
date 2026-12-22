"""
CanvasPanda brain: a plain OpenRouter chatbot.

Reads the OpenRouter API key from apikey.txt (next to this file) and talks to
the OpenAI-compatible chat completions endpoint. agent.py adds the tools.

Run directly for a quick interactive test:
    python brain.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import requests

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1214"
DEFAULT_SYSTEM_PROMPT = (
    "You are CanvasPanda, a concise homework and announcement assistant "
    "for a student."
)
APIKEY_PATH = Path(__file__).resolve().parent / "apikey.txt"
PLACEHOLDER = "PASTE_YOUR_OPENROUTER_KEY_HERE"
REQUEST_TIMEOUT_SECONDS = 120


class BrainError(RuntimeError):
    """Raised when the brain cannot be configured or the API call fails."""


def load_api_key(path: Path = APIKEY_PATH) -> str:
    """Return the OpenRouter key stored in apikey.txt."""
    if not path.is_file():
        raise BrainError(f"API key file not found: {path}")
    key = path.read_text(encoding="utf-8").strip()
    if not key or key == PLACEHOLDER:
        raise BrainError(f"Put your OpenRouter API key in {path}")
    return key


class Brain:
    """Stateful wrapper around one OpenRouter chat conversation."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        system_prompt: str | None = DEFAULT_SYSTEM_PROMPT,
    ) -> None:
        self.api_key = api_key or load_api_key()
        self.model = model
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
            raise BrainError(f"OpenRouter returned {resp.status_code}: {resp.text[:500]}")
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


def _interactive() -> int:
    try:
        brain = Brain()
    except BrainError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"CanvasPanda brain ({brain.model}). Type /reset or /quit.")
    while True:
        try:
            line = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line in {"/quit", "/exit"}:
            return 0
        if line == "/reset":
            brain.reset()
            print("(conversation cleared)")
            continue
        try:
            print(f"panda> {brain.chat(line)}")
        except BrainError as exc:
            print(f"Error: {exc}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(_interactive())
