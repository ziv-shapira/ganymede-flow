"""Tools for the research-brief example. ganymede-flow runs each in a worker process that can reach only the hosts
its caller was granted (here en.wikipedia.org), so a model that asks for another URL gets an error."""
import html
import re
import urllib.request

_TAGS = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.S | re.I)
_SPACE = re.compile(r"\s+")


def fetch(url: str) -> str:
    if not url.startswith("https://"):
        raise ValueError("only https URLs")
    req = urllib.request.Request(url, headers={"User-Agent": "ganymede-flow-example/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        page = resp.read(2_000_000).decode("utf-8", errors="replace")
    text = _SPACE.sub(" ", html.unescape(_TAGS.sub(" ", page))).strip()
    return text[:20_000]
