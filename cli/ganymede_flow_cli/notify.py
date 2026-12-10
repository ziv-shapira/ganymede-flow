"""Messages `gmd serve` sends when a run suspends and needs someone: `[[serve.notify]]` in ganymede.toml.

A message says that a run waits, for what, and where to answer it. It is a side channel and nothing more: a
failed delivery is logged and never touches the run, and a message carries no power, since answering still takes
a token. By default it also leaves out the value awaiting a decision (a person who can act on the message can
open the approval page for that); `include_value = true` puts it in.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from typing import Callable, Optional
from urllib.parse import urlparse

PERSON_KINDS = ("approval", "review", "input")      # waits a person ends: these get an approval link
ATTEMPTS = 3
RETRY_SECONDS = (0.5, 2.0)                          # waits between attempts
TIMEOUT_SECONDS = 10
VALUE_LIMIT = 500                                   # characters of the value in a "slack" message
WHAT = {"approval": "an approval", "review": "a review", "input": "an answer",
        "event": "an event", "time": "a timer"}


def approval_url(public_url: Optional[str], run_id: str) -> Optional[str]:
    return f"{public_url}/approve/{run_id}" if public_url else None


def wants(cfg, flow: str, kind: str) -> bool:
    return kind in cfg.on and (cfg.flow is None or cfg.flow == flow)


def build_payload(cfg, summary: dict, url: Optional[str], now: Optional[float] = None) -> dict:
    """The JSON a `json` notification carries (and the facts behind a `slack` one)."""
    a = summary["awaiting"]
    out = {"type": "run.suspended", "run_id": summary["run_id"], "flow": summary["flow"],
           "awaiting": {"kind": a["kind"], "step": a["step"]},
           "approval_url": url if a["kind"] in PERSON_KINDS else None,
           "at": datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).isoformat(timespec="seconds")}
    if a.get("until"):
        out["awaiting"]["until"] = a["until"]
    if cfg.include_value:
        out["asking"] = a["asking"]
    return out


def slack_text(payload: dict) -> str:
    a = payload["awaiting"]
    text = f"ganymede-flow: run {payload['run_id']} of `{payload['flow']}` is waiting for {WHAT.get(a['kind'], a['kind'])}"
    if a.get("until"):
        text += f" until {a['until']}"
    if payload.get("approval_url"):
        text += f"\n{payload['approval_url']}"
    if "asking" in payload:
        asking = payload["asking"]
        shown = asking if isinstance(asking, str) else json.dumps(asking, ensure_ascii=False)
        text += "\n> " + (shown if len(shown) <= VALUE_LIMIT else shown[:VALUE_LIMIT] + "...").replace("\n", "\n> ")
    return text


class Notifier:
    """Delivers notifications on background threads, a few attempts each."""

    def __init__(self, configs: list, public_url: Optional[str], log: Callable, *,
                 opener: Callable = urllib.request.urlopen, sleep: Callable = time.sleep):
        self.configs, self.public_url, self.log = list(configs), public_url, log
        self._open, self._sleep = opener, sleep
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="flow-notify")
        self._futures: list = []

    def suspended(self, summary: dict) -> None:
        """A run has suspended (`summary` is Service.summary's, with `awaiting`): tell whoever asked to hear."""
        a = summary.get("awaiting")
        if not a:
            return
        for cfg in self.configs:
            if wants(cfg, summary["flow"], a["kind"]):
                payload = build_payload(cfg, summary, approval_url(self.public_url, summary["run_id"]))
                self._futures.append(self._pool.submit(self._deliver, cfg, payload))
        self._futures = [f for f in self._futures if not f.done()]

    def wait(self, timeout: float = 30.0) -> bool:
        """Block until what is queued has been sent or given up on (tests, and a clean shutdown)."""
        pending: list[Future] = list(self._futures)
        _, not_done = wait(pending, timeout=timeout)
        return not not_done

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ---------------------------------------------------------------- one delivery
    def _deliver(self, cfg, payload: dict) -> bool:
        url = os.environ.get(cfg.url_env, "")
        if not url:
            self.log(f"notify `{cfg.name}`: environment variable {cfg.url_env} is not set; nothing sent")
            return False
        body = json.dumps({"text": slack_text(payload)} if cfg.format == "slack" else payload,
                          ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "ganymede-flow"}
        secret = os.environ.get(cfg.secret_env, "") if cfg.secret_env else ""
        if secret:
            from .serve import Service                       # the signature webhooks into the server use
            stamp = int(time.time())
            headers["X-Ganymede-Timestamp"] = str(stamp)
            headers["X-Ganymede-Signature"] = Service.sign(secret, body, stamp)
        last = ""
        for attempt in range(ATTEMPTS):
            if attempt:
                self._sleep(RETRY_SECONDS[min(attempt - 1, len(RETRY_SECONDS) - 1)])
            try:
                req = urllib.request.Request(url, data=body, headers=headers, method="POST")
                with self._open(req, timeout=TIMEOUT_SECONDS) as resp:
                    if 200 <= getattr(resp, "status", 200) < 300:
                        return True
                    last = f"HTTP {resp.status}"
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
                if 400 <= e.code < 500 and e.code != 429:      # the receiver refused it; sending again will not help
                    break
            except (urllib.error.URLError, OSError, ValueError) as e:
                last = type(e).__name__ if not getattr(e, "reason", None) else str(e.reason)
        self.log(f"notify `{cfg.name}`: could not deliver the message for run {payload['run_id']} "
                 f"({last}; the URL is not shown)")
        return False


def check_url(value: str) -> Optional[str]:
    """Why `value` cannot be a notification URL, or None."""
    p = urlparse(value)
    if p.scheme not in ("http", "https") or not p.hostname:
        return "is not an http or https URL"
    return None
