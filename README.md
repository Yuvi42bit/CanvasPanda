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

The first run asks for your Canvas address and a Canvas access token, then which AI to
use: OpenRouter, or Llama on your own computer. If a token or key in use stops working,
CanvasPanda asks for a new one.

| | |
|---|---|
| `canvaspanda` | open CanvasPanda |
| `canvaspanda update` | update to the newest version |
| `canvaspanda version` | show the version |
| `canvaspanda provider` | choose OpenRouter, or Llama on this computer |
| `canvaspanda model` | choose the AI model |
| `canvaspanda key` | show or change your Canvas token and OpenRouter key |

## Choosing the AI

Change it any time with `/provider`.

- **OpenRouter** runs online and gives better answers. It needs an
  [OpenRouter key](https://openrouter.ai/keys) and some credit, and only asks for them
  when you choose it.
- **Llama** runs a model on your own computer with
  [llama.cpp](https://github.com/ggml-org/llama.cpp), for free. Made for Windows for now.

Choose Llama, and CanvasPanda looks for llama.cpp and for models (`.gguf` files) on your
computer. If llama.cpp isn't there, it offers to install it:

| | |
|---|---|
| ROCm | AMD graphics cards |
| CUDA | NVIDIA graphics cards |
| Vulkan | AMD, Intel and NVIDIA; recommended for integrated graphics |
| CPU | no graphics card needed, but slowest |

If you have no models, it offers to download one:

| | Download | |
|---|---|---|
| DeepSeek V4 Pro Qwen3.5 4B | 2.8 GB | a Qwen model that others trained on DeepSeek's answers; DeepSeek has no 4B of its own |
| Gemma 4 E4B | 4.6 GB | by Google |
| Qwen3.5 4B | 3.0 GB | by Alibaba |
| Llama 3.2 3B | 2.0 GB | by Meta, which has no 4B; weakest at finding homework |

Everything goes into `.canvaspanda` in your user folder. You can press Esc to stop a
download; choose the same one again to go on from there. You don't need to start
llama.cpp yourself. If it has an error, CanvasPanda stops it, and your next message
starts it again. The
top of the window shows `running on GPU`, `CPU` or `GPU + CPU` (too big to fit on the
graphics card, so slower).
`/model` also has **Download a model**, and **Search again** for models you added yourself.

Small models make more mistakes and can miss homework, so use the biggest one that fits
your graphics card.

## Commands in the app

| | |
|---|---|
| `/sync` | check Canvas for anything new (also happens every time you open it) |
| `/todo` | show today's calendar: to-dos, reminders and what is due |
| `/notes` | show what is marked done and every note |
| `/classes` | show what it has learned about each class; `/classes forget 3` deletes number 3 |
| `/clear` | start a new conversation |
| `/provider` | choose OpenRouter, or Llama on this computer |
| `/model` | choose the AI model; `/model default` goes back to the standard OpenRouter one |
| `/key` | show or change your Canvas token and OpenRouter key |
| `/exit` | quit |

Click **CanvasPanda** above an answer to show or hide its thinking, or a class or
"Learned about your classes" to hide what is under it. Press Esc to stop
it, and select text with the mouse and press Ctrl+C to copy it.

## Web search

Ask it to look something up, or it searches by itself when a fact isn't on Canvas. It
opens the best pages, picks the passages that fit your question, and links to them. This
works with OpenRouter and Llama, is free, and uses [Haystack](https://haystack.deepset.ai)
and [ddgs](https://github.com/deedy5/ddgs). What is due always comes from Canvas.

## Calendar

Ask for what you want on it: "remind me at 5 PM to print my lab", or "help me plan my
week". A plan is only added after you say yes. Canvas due dates show up by themselves.
Reminders only appear while CanvasPanda is open.

## Class profiles

CanvasPanda gets to know how each class works: where the teacher puts homework, what
they mean by "due Friday", how they want work done. It learns when you tell it, and by
studying new posts after a sync, a few facts at a time. A habit counts once three posts
show it. What you say always wins over what it worked out. The bot gets a class's profile
whenever it looks something up in that class.

## Your data

Everything is in `.canvaspanda` in your home folder. Don't share it: it holds your
Canvas token, your OpenRouter key if you added one, and your scores.

| File | Contents |
|---|---|
| `sync.db` | what Canvas has, plus the original PDFs |
| `parsed.db` | the same, plus the text of the PDFs |
| `brief.db` | names and dates only, for the bot's system prompt |
| `sqlbot.db` | done, priority, tags and a note for each assignment and announcement, the class profiles, and the calendar |

Syncing never replaces your flags or notes; it only marks work done once, when Canvas
first shows it as submitted. `sqlbot.db` is the only file a sync can't rebuild.
CanvasPanda only reads from Canvas. With OpenRouter, what the bot reads to answer you is
sent to OpenRouter and the AI model, and so are the newest posts of a class when it
studies them. With Llama, they stay on your computer. Web searches go to search engines;
CanvasPanda tells the AI to keep anything personal out of them.
