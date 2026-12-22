# CanvasPanda

A homework assistant for Canvas, in your terminal. It syncs your classes when you
open it, reads the PDFs your teachers post, and answers questions about them.

## Install (Windows PowerShell)

You need [Python 3.11 or newer](https://www.python.org/downloads/). Tick
**Add python.exe to PATH** in its installer. Then, in this folder:

```powershell
py -m pip install .
canvaspanda
```

If PowerShell can't find `canvaspanda`, run `py -m canvaspanda` instead.
On Mac or Linux: `pipx install .`

The first run asks for your Canvas address, a Canvas access token, and an
[OpenRouter key](https://openrouter.ai/keys).

## Commands

| | |
|---|---|
| `/sync` | check Canvas for anything new (also happens every time you open it) |
| `/notes` | show what is marked done and every note |
| `/clear` | start a new conversation |
| `/link` | change your Canvas account or OpenRouter key |
| `/exit` | quit |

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
