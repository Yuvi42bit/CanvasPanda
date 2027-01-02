"""Setting up, checking and changing the Canvas token and OpenRouter key.

The Canvas address and token are saved in .env and the OpenRouter key in
apikey.txt, as soon as each one is accepted.
"""

from __future__ import annotations

from . import api, config
from .brain import CREDITS_URL, KEYS_URL, BrainError, check_api_key, get_balance
from .ui import ask, bullet, clean, flashing

LOW_BALANCE = 0.25  # dollars
EXPIRED = "It may have expired or been deleted."


def _has_canvas() -> bool:
    return bool(config.get("CANVAS_BASE_URL") and config.get("CANVAS_API_TOKEN"))


def ensure_canvas() -> None:
    """Ask for the Canvas token if there is none. The next sync notices an expired one."""
    if not _has_canvas():
        link_canvas("CanvasPanda needs an access token to read your classes.",
                    config.get("CANVAS_BASE_URL"))


def ensure_openrouter() -> None:
    """Ask for the OpenRouter key if it is missing or no longer valid."""
    key = config.get_api_key()
    if not key:
        link_openrouter("CanvasPanda needs an OpenRouter key to reach its AI model.")
        return
    try:
        with flashing("Checking your OpenRouter key"):
            valid = check_api_key(key)
    except BrainError:
        return  # offline, so the key can't be judged now
    if valid:
        check_balance(key)
    else:
        link_openrouter(f"Your OpenRouter key no longer works. {EXPIRED}")


def link_canvas(reason: str, address: str = "", can_keep: bool = False) -> bool:
    """Ask for a Canvas address (unless given) and token until they work.

    Returns False if the current token was kept, which only `can_keep` allows.
    """
    error = ""
    while True:
        if not address:
            address, error = _ask_address(error), ""
        page = f"{address}/profile/settings"
        token = ask(
            "Link your Canvas account",
            f"{reason}\n\n"
            "To get an access token:\n"
            "  1. Go to Canvas in your web browser, not the Canvas app, and sign in.\n"
            "  2. Click Account, then Settings. The link above goes straight there.\n"
            "  3. Scroll down to Approved Integrations and click + New Access Token.\n"
            "  4. Type any purpose, like CanvasPanda, and click Generate Token.\n"
            "  5. Copy the token right away, as Canvas shows it only once.\n"
            f"  6. Paste it below. It is saved on this computer in {config.DATA_DIR / '.env'}\n\n"
            "It works like a password, so don't share it.",
            "Paste your token" + (", or press Enter to keep the current one" if can_keep else ""),
            error, secret=True, link=("Click here to open your Canvas settings", page),
        )
        if not token:
            if can_keep:
                return False
            continue
        try:
            with flashing("Checking your token"):
                user = api.CanvasClient(address, token).get("/users/self")
        except api.CanvasError as exc:
            if exc.status == 401:
                error = "Canvas didn't accept that token. Check you copied all of it."
            else:
                error = f"{exc}. Check the address."
                address, can_keep = "", False
            continue
        name = user.get("short_name") or user.get("name") or ""
        config.save(CANVAS_BASE_URL=address, CANVAS_API_TOKEN=token,
                    STUDENT_NAME=name.split(" ")[0])
        api.get_client.cache_clear()
        bullet(f"Linked to Canvas as {clean(name)}")
        return True


def _ask_address(error: str = "", current: str = "") -> str:
    while True:
        address = ask(
            "Link your Canvas account",
            "Type the address you see when you are logged in to Canvas,\n"
            "for example yourschool.instructure.com",
            f"Canvas address (Enter keeps {current})" if current else "Canvas address", error,
        )
        if not address:
            if current:
                return current
            continue
        if "://" not in address:
            address = "https://" + address
        try:
            return api.CanvasClient(address, "none").origin
        except (ValueError, api.CanvasError):
            error = "That doesn't look like a web address."


def link_openrouter(reason: str, can_keep: bool = False) -> bool:
    """Ask for an OpenRouter key until one works. Returns False if kept."""
    error = ""
    while True:
        key = ask(
            "Connect the AI",
            f"{reason}\n\n"
            "To get a key:\n"
            "  1. Open the link above and sign in, or make an account.\n"
            "  2. Click Create API Key and copy the key. It starts with sk-or-\n"
            f"  3. Paste it below. It is saved on this computer in {config.DATA_DIR / 'apikey.txt'}\n\n"
            "What the bot reads to answer you is sent to OpenRouter and the AI model.",
            "Paste your key" + (", or press Enter to keep the current one" if can_keep else ""),
            error, secret=True, link=("Click here to open your OpenRouter keys", KEYS_URL),
        )
        if not key:
            if can_keep:
                return False
            continue
        try:
            with flashing("Checking your key"):
                valid = check_api_key(key)
        except BrainError as exc:
            config.save_api_key(key)
            bullet("OpenRouter key saved", f"It couldn't be checked: {exc}.")
            return True
        if valid:
            config.save_api_key(key)
            bullet("OpenRouter key saved")
            check_balance(key)
            return True
        error = "OpenRouter didn't accept that key. Check you copied all of it."


def check_balance(key: str) -> None:
    """If the balance is low, wait for credits to be added or for "skip"."""
    while True:
        with flashing("Checking your balance"):
            left = get_balance(key)
        if left is None or left >= LOW_BALANCE:
            return
        answer = ask(
            "Your OpenRouter balance is " + ("empty" if left <= 0 else f"low: ${left:.2f} left"),
            "The AI can't answer without credits.",
            "Press Enter to check again, or type skip",
            link=("Click here to add credits", CREDITS_URL),
        )
        if answer.lower() == "skip":
            return


def key_command(openrouter: bool) -> bool:
    """Show the keys in use and offer to change them. Returns whether anything changed.

    Without `openrouter`, only the Canvas token.
    """
    address, token = config.get("CANVAS_BASE_URL"), config.get("CANVAS_API_TOKEN")
    key = config.get_api_key()
    with flashing("Checking your keys"):
        canvas_state = _canvas_state(address, token)
        key_state = _key_state(key) if openrouter else ""
    bullet("Canvas", f"{address or 'no address'}, token {_mask(token)}, {canvas_state}")
    if openrouter:
        bullet("OpenRouter", f"key {_mask(key)}, {key_state}")

    new_address = _ask_address(current=address)
    keep_token = bool(token) and new_address == address
    canvas_changed = link_canvas(f"Your current token is {_mask(token)}, {canvas_state}.",
                                 new_address, can_keep=keep_token)
    key_changed = openrouter and link_openrouter(
        f"Your current key is {_mask(key)}, {key_state}.", can_keep=bool(key))
    if not (canvas_changed or key_changed):
        bullet("Nothing changed")
    return canvas_changed or key_changed


def _canvas_state(address: str, token: str) -> str:
    if not (address and token):
        return "not set up"
    try:
        api.CanvasClient(address, token).get("/users/self")
    except api.CanvasError as exc:
        return "NOT valid" if exc.status == 401 else "couldn't be checked"
    return "valid"


def _key_state(key: str) -> str:
    if not key:
        return "not set up"
    try:
        if not check_api_key(key):
            return "NOT valid"
    except BrainError:
        return "couldn't be checked"
    left = get_balance(key)
    return "valid" if left is None else f"valid, ${left:.2f} left"


def _mask(secret: str) -> str:
    """Enough to recognise a key, not enough to use it."""
    if not secret:
        return "none"
    return f"{secret[:4]}...{secret[-4:]}" if len(secret) > 16 else "..."
