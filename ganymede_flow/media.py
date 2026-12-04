"""Images and documents an agent is given (docs/language.md, "Images and documents").

`Image` and `Document` are built-in record types:

    type Image    = { path: Text?, url: Text?, data: Text?, media_type: Text? }
    type Document = { path: Text?, url: Text?, data: Text?, media_type: Text? }

A value names its content in exactly one way: a `path` (a file the run reads when the agent is called, under the
agent's `fs.read`), a `url` (the provider fetches it) or `data` (base64, with its `media_type`). The helpers
`image.file(p)`, `image.url(u)`, `image.data(b64, type)` and the same for `document.` build them in a flow;
JSON input gives the object.

An agent parameter of one of these types (or optional, or a list of them) is not written into the prompt: the
prompt says where it is (`{photo}` becomes "(image `photo`, attached)"), and the content goes to the model as an
image or document block before the prompt's text, labelled with the parameter's name. Blocks use the Messages
API's shapes; providers.to_openai_messages translates them.
"""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Callable, Optional

from . import nodes as N
from .values import Variant

IMAGE, DOCUMENT = "Image", "Document"
MEDIA = (IMAGE, DOCUMENT)
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
DOCUMENT_TYPES = {"application/pdf", "text/plain"}
BY_EXTENSION = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp", ".pdf": "application/pdf", ".txt": "text/plain", ".md": "text/plain",
                ".csv": "text/plain"}
MAX_BYTES = 32 * 1024 * 1024           # the largest file or `data` sent (the Messages API's request limit)
IMAGE_TOKENS = 1_600                   # a pessimistic count for an image, for budgets (the API scales them down)
SOURCES = ("path", "url", "data")


def _decl(name: str) -> N.TypeDecl:
    opt = lambda: [N.Variant("Text"), N.Variant("none")]       # noqa: E731
    return N.TypeDecl(name, None, {"path": opt(), "url": opt(), "data": opt(), "media_type": opt()},
                      doc=f"{'An image' if name == IMAGE else 'A document'}: exactly one of `path`, `url` or "
                          f"`data` (base64, with `media_type`).")


IMAGE_TYPE, DOCUMENT_TYPE = _decl(IMAGE), _decl(DOCUMENT)
TYPES = {IMAGE: IMAGE_TYPE, DOCUMENT: DOCUMENT_TYPE}

HELPERS = {"image.file": 1, "image.url": 1, "image.data": 2,
           "document.file": 1, "document.url": 1, "document.data": 2}


def _given(rec: dict, key: str) -> Optional[str]:
    v = rec.get(key)
    return None if v is None or isinstance(v, Variant) else v


def allowed(kind: str) -> set:
    return IMAGE_TYPES if kind == IMAGE else DOCUMENT_TYPES


def problem(kind: str, rec: dict) -> Optional[str]:
    """What is wrong with an Image or Document record, or None."""
    given = [k for k in SOURCES if _given(rec, k) is not None]
    if len(given) != 1:
        return f"{'an Image' if kind == IMAGE else 'a Document'} needs exactly one of `path`, `url` or `data`" + \
            (f", but has {', '.join(f'`{k}`' for k in given)}" if given else "")
    mt = _given(rec, "media_type")
    if mt is not None and mt not in allowed(kind):
        return f"`media_type` {mt!r} is not one {'an image' if kind == IMAGE else 'a document'} can have " \
               f"({', '.join(sorted(allowed(kind)))})"
    if given == ["data"]:
        if mt is None:
            return "`data` needs a `media_type`"
        if mt != "text/plain":
            try:
                base64.b64decode(rec["data"], validate=True)
            except ValueError:
                return "`data` is not base64"
    return None


def make(kind: str, how: str, *args: str) -> dict:
    """What `image.file(p)`, `document.url(u)`, `image.data(b64, type)` and so on build."""
    rec = {"path": Variant("none"), "url": Variant("none"), "data": Variant("none"), "media_type": Variant("none")}
    if how == "file":
        rec["path"] = args[0]
    elif how == "url":
        rec["url"] = args[0]
    else:
        rec["data"], rec["media_type"] = args
    why = problem(kind, rec)
    if why is not None:
        raise ValueError(why)
    return rec


def run_helper(name: str, args: list) -> dict:
    group, how = name.split(".")
    return make(IMAGE if group == "image" else DOCUMENT, how, *args)


# ---------------------------------------------------------------- agent parameters
def media_kind(param_type: list) -> Optional[str]:
    """IMAGE or DOCUMENT if a parameter of this type (list[Variant]) holds images or documents: `Image`,
    `Document?`, `[Image]`, `[Image | Document]`; else None."""
    names = set()
    for v in param_type:
        if v.name == "none":
            continue
        if N.is_list(v.name):
            names.update(p for p in N.list_parts(v.name) if p != "none")
        else:
            names.add(v.name)
    if names and names <= set(MEDIA):
        return IMAGE if names == {IMAGE} else DOCUMENT if names == {DOCUMENT} else "media"
    return None


def placeholder(name: str, kind: str) -> str:
    word = {"Image": "image", "Document": "document"}.get(kind, "file")
    return f"({word} `{name}`, attached)"


def blocks_for(name: str, value: Any, read: Callable[[str], bytes], kind: str) -> list:
    """The content blocks for one parameter's value: a label, then one block per image or document (none for
    `none` or an empty list). `read(path)` gives a file's bytes (the caller checks it may); `kind` is what
    media_kind said of the parameter (in `Image | Document`, each value is tagged with its type)."""
    items = []
    for x in (value if isinstance(value, list) else [value]):
        if isinstance(x, Variant) and isinstance(x.payload, dict) and x.name in MEDIA:
            items.append((x.name, x.payload))
        elif isinstance(x, dict):
            items.append((kind, x))
    if not items:
        return []
    label = f"`{name}`:" if len(items) == 1 else f"`{name}` ({len(items)} items, in order):"
    return [{"type": "text", "text": label}] + [block(k, rec, read) for k, rec in items]


def block(kind: str, rec: dict, read: Callable[[str], bytes]) -> dict:
    why = problem(kind, rec)
    if why is not None:
        raise ValueError(why)
    btype = "image" if kind == IMAGE else "document"
    mt = _given(rec, "media_type")
    if _given(rec, "url") is not None:
        return {"type": btype, "source": {"type": "url", "url": rec["url"]}}
    if _given(rec, "data") is not None:
        data = rec["data"]
        if len(data) > MAX_BYTES * 4 // 3:
            raise ValueError(f"`data` is larger than {MAX_BYTES // (1024 * 1024)} MB")
        if mt == "text/plain":
            return {"type": btype, "source": {"type": "text", "media_type": mt, "data": data}}
        return {"type": btype, "source": {"type": "base64", "media_type": mt, "data": data}}
    path = rec["path"]
    mt = mt or BY_EXTENSION.get(Path(path).suffix.lower())
    if mt is None or mt not in allowed(kind):
        raise ValueError(f"cannot tell what kind of {btype} {path!r} is from its extension: give `media_type` "
                         f"({', '.join(sorted(allowed(kind)))})")
    raw = read(path)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{path!r} is larger than {MAX_BYTES // (1024 * 1024)} MB")
    if mt == "text/plain":
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{path!r} is not UTF-8 text") from None
        return {"type": btype, "source": {"type": "text", "media_type": mt, "data": text}}
    return {"type": btype, "source": {"type": "base64", "media_type": mt,
                                      "data": base64.b64encode(raw).decode("ascii")}}


def is_media_block(b: Any) -> bool:
    return isinstance(b, dict) and b.get("type") in ("image", "document")


def tokens_of(b: dict) -> int:
    """A pessimistic token count for an image or document block, for budgets."""
    if b.get("type") == "image":
        return IMAGE_TOKENS
    src = b.get("source") or {}
    data = src.get("data") or ""
    if src.get("type") == "text":
        return max(1, len(data) // 3)
    if src.get("type") == "base64":
        return max(IMAGE_TOKENS, len(data) * 3 // 4 // 4)      # about a token per 4 bytes of PDF, at least a page
    return URL_TOKENS                                          # a URL: the size is not known before the call


URL_TOKENS = 10_000
