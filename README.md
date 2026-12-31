# CanvasPanda

A homework assistant for Canvas, in your terminal. It syncs your classes when you
open it, reads the PDFs your teachers post, and answers questions about them.

## Install

**Windows:** open PowerShell and paste

```
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Yuvi42bit/CanvasPanda/main/install.ps1 | iex"
```

You don't need Python or admin rights. From then on, type `canvaspanda` in any terminal.

**Mac or Linux:** with [uv](https://docs.astral.sh/uv/) installed,

```
uv tool install https://github.com/Yuvi42bit/CanvasPanda/archive/refs/heads/main.zip
```

The first run asks for your Canvas address, a Canvas access token, and an
[OpenRouter key](https://openrouter.ai/keys) (your OpenRouter account needs some credit).
If either one expires or stops working, CanvasPanda asks for a new one.

| | |
|---|---|
| `canvaspanda` | open CanvasPanda |
| `canvaspanda update` | update to the newest version |
| `canvaspanda version` | show the version |
| `canvaspanda model` | choose the AI model |
| `canvaspanda key` | show or change your Canvas token and OpenRouter key |

## Commands in the app

| | |
|---|---|
| `/sync` | check Canvas for anything new (also happens every time you open it) |
| `/notes` | show what is marked done and every note |
| `/clear` | start a new conversation |
| `/model` | choose the AI model; `/model default` goes back to the standard one |
| `/key` | show or change your Canvas token and OpenRouter key |
| `/exit` | quit |

Click **CanvasPanda** above an answer to show or hide its thinking. Press Esc to stop
it, and select text with the mouse and press Ctrl+C to copy it.

## Your data

Everything is in `.canvaspanda` in your home folder. Don't share it: it holds your
Canvas token, your OpenRouter key and your scores.

| File | Contents |
|---|---|
| `sync.db` | what Canvas has, plus the original PDFs |
| `parsed.db` | the same, plus the text of the PDFs |
| `brief.db` | names and dates only, for the bot's system prompt |
| `sqlbot.db` | done, priority, tags and a note for each assignment and announcement |

Syncing never replaces your flags or notes; it only marks work done once, when Canvas
first shows it as submitted. `sqlbot.db` is the only file a sync can't rebuild.
CanvasPanda only reads from Canvas. What the bot reads to answer you is sent to
OpenRouter and the AI model.

## Development

```
pip install -e ".[server]"
python -m unittest discover tests
uvicorn canvaspanda.main:app
```

To release: set `__version__` in `canvaspanda/__init__.py` and merge to `main`. The
installer and `canvaspanda update` both install from there.
