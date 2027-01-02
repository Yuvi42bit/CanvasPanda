"""Searching the web for the bot, with Haystack (https://haystack.deepset.ai).

search() looks a question up with ddgs, which needs no key, opens the best pages,
cuts them into pieces and returns the ones that match the question best (BM25). So a
small model on this computer gets a few short passages and not whole pages.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import warnings
from typing import Any
from urllib.parse import urlsplit

from .parse import parse_pdf

RESULTS = 6          # links to look at
PAGES = 4            # of those, opened
PIECE_WORDS = 130
PIECES = 6           # passages given to the model for a search
PAGE_PIECES = 10     # and for one page
ATTEMPTS = 2
TIMEOUT = 10         # seconds
MAX_BYTES = 8_000_000
SNIPPET_CHARS = 400

# Lists of books and links at the end of a page. They match a question's words without
# saying anything about it.
ENDING = re.compile(r"^\W*(references|bibliography|further reading|external links|works cited|"
                    r"citations|see also|footnotes)\W*$", re.I | re.M)

# Links the bot may open: found by a search, or typed by the student. A page can't
# make it open another address, which could carry what it knows to someone else.
_allowed: set[str] = set()


def allow_links_in(text: str) -> None:
    """Let the bot open the links in something the student typed."""
    _allowed.update(link.rstrip(".,;:!?)\"'") for link in re.findall(r"https?://\S+", text))


def search(query: str) -> dict[str, Any]:
    """The passages that answer `query` best, grouped by page."""
    query = " ".join(str(query).split())
    if not query:
        raise ValueError("query is empty")
    _prepare()
    from haystack_integrations.components.websearch.ddgs import DDGSWebSearch

    for attempt in range(ATTEMPTS):
        try:
            found = DDGSWebSearch(top_k=RESULTS).run(query=query)["documents"]
            break
        except Exception as exc:  # many kinds; each try can use another search engine
            if attempt == ATTEMPTS - 1:
                raise ValueError(f"The web search didn't work: {str(exc)[:200]}") from exc
    titles, snippets = {}, {}
    for document in found:
        link = document.meta.get("link") or document.meta.get("url")
        if link and link not in titles:
            titles[link] = document.meta.get("title") or link
            snippets[link] = (document.content or "")[:SNIPPET_CHARS]
    if not titles:
        raise ValueError("The web search found nothing. Try other words")
    _allowed.update(titles)

    passages: dict[str, list[str]] = {}
    for piece in _best(_read(list(titles)[:PAGES]), query, PIECES):
        passages.setdefault(piece.meta["url"], []).append(piece.content.strip())
    return {
        "pages": [{"title": titles[link], "link": link, "preview": snippets[link],
                   "passages": texts}
                  for link, texts in passages.items()],
        "other_results": [{"title": titles[link], "link": link, "preview": snippets[link]}
                          for link in titles if link not in passages],
    }


def read_page(link: str, question: str) -> dict[str, Any]:
    """The parts of one page that fit `question`, in the order they have there."""
    if link not in _allowed:
        raise ValueError("Only links from web_search or from the student's messages can be opened")
    _prepare()
    pages = _read([link])
    if not pages:
        raise ValueError("That page couldn't be read")
    pieces = sorted(_best(pages, question, PAGE_PIECES), key=lambda p: p.meta["split_id"])
    return {"link": link, "passages": [p.content.strip() for p in pieces]}


def _prepare() -> None:
    """Import Haystack, quietly. That takes a moment, so it waits for the first search."""
    os.environ["HAYSTACK_TELEMETRY_ENABLED"] = "False"  # it would report how it is used
    for name in ("haystack", "haystack_integrations", "trafilatura", "ddgs", "httpx", "primp"):
        logger = logging.getLogger(name)
        logger.propagate = False  # messages would be drawn over the window
        logger.addHandler(logging.NullHandler())
    warnings.simplefilter("ignore")
    before = list(logging.root.handlers)
    import haystack  # noqa: F401

    for handler in logging.root.handlers[:]:  # it adds one that prints to the terminal
        if handler not in before:
            logging.root.removeHandler(handler)


def _read(links: list[str]) -> list[Any]:
    """Open pages and get their main text. Ones that fail are left out."""
    from haystack import Document
    from haystack.components.converters import HTMLToDocument
    from haystack.components.fetchers import LinkContentFetcher

    fetcher = LinkContentFetcher(
        raise_on_failure=False, retry_attempts=0, timeout=TIMEOUT,
        client_kwargs={"event_hooks": {"request": [_check_address], "response": [_check_size]}},
    )
    try:
        streams = fetcher.run(urls=links)["streams"]
    except Exception:  # with a single link it raises
        streams = []
    finally:
        fetcher.close()
    pages = []
    for stream in streams:
        kind, url = stream.mime_type or "", stream.meta.get("url")
        try:
            if "pdf" in kind:
                text = parse_pdf(stream.data).text
            elif "html" in kind:
                done = HTMLToDocument().run(sources=[stream])["documents"]
                text = done[0].content if done else ""
            elif kind.startswith("text/"):
                text = stream.data.decode("utf-8", "replace")
            else:
                continue
        except Exception:  # a broken file
            continue
        endings = [m.start() for m in ENDING.finditer(text or "") if m.start() > len(text) / 3]
        text = (text or "")[:endings[0] if endings else None].strip()
        if url and text:
            pages.append(Document(content=text, meta={"url": url}))
    return pages


def _best(pages: list[Any], question: str, count: int) -> list[Any]:
    """Cut pages into pieces and keep the ones that fit the question best."""
    from haystack.components.preprocessors import DocumentSplitter
    from haystack.components.retrievers.in_memory import InMemoryBM25Retriever
    from haystack.document_stores.in_memory import InMemoryDocumentStore
    from haystack.document_stores.types import DuplicatePolicy

    if not pages:
        return []
    splitter = DocumentSplitter(split_by="word", split_length=PIECE_WORDS, split_overlap=15)
    store = InMemoryDocumentStore()
    store.write_documents(splitter.run(documents=pages)["documents"], DuplicatePolicy.SKIP)
    return InMemoryBM25Retriever(store, top_k=count).run(query=question)["documents"]


def _check_address(request: Any) -> None:
    """Refuse addresses on this computer or its network. Runs for every redirect too."""
    parts = urlsplit(str(request.url))
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Not a web page")
    try:
        found = {entry[4][0] for entry in socket.getaddrinfo(parts.hostname, None)}
    except OSError:
        # Behind some school proxies, names can't be looked up here.
        if parts.hostname == "localhost" or "." not in parts.hostname:
            raise ValueError("Not a public web page") from None
        return
    if not all(ipaddress.ip_address(ip.split("%")[0]).is_global for ip in found):
        raise ValueError("Not a public web page")


def _check_size(response: Any) -> None:
    if int(response.headers.get("content-length") or 0) > MAX_BYTES:
        raise ValueError("Too big")
