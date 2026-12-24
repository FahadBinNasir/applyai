"""Bounded, read-only recovery of selected group and channel messages."""
import logging
import os
import re
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

_log = logging.getLogger(__name__)
_latest = {"state": "disabled"}
_CHAT = re.compile(r"[0-9]+(?:-[0-9]+)?@(?:g\.us|newsletter)")


def valid_chat(chat):
    return bool(_CHAT.fullmatch(chat))


def health():
    """Aggregate only. Excludes sender IDs, chat IDs, payloads and credentials."""
    return _latest.copy()


async def recover(handler):
    """Replay an overlapping window. Deduplication is shared with live events."""
    chats = sorted({x for x in handler.watched_chats if valid_chat(x)})
    stats = dict(state="ok", selected=len(chats), checked=0, queued=0, errors=0,
                 unavailable=0, full_windows=0, checked_at=datetime.now(timezone.utc).isoformat())

    def finish(state):
        global _latest
        stats["state"] = state
        _latest = stats
        if state not in ("ok", "disabled"):
            _log.warning("WAHA recovery %s", stats)
        return health()

    if os.getenv("WAHA_RECOVERY_ENABLED") != "1" or not chats:
        return finish("disabled")
    base = os.getenv("WAHA_BASE_URL", "http://whatsapp:3000").rstrip("/")
    key = os.getenv("WAHA_API_KEY")
    if not key:
        return finish("missing_key")
    async with httpx.AsyncClient(headers={"X-Api-Key":key}, timeout=12, follow_redirects=False,
                                 trust_env=False) as client:
        try:
            r = await client.get(base + "/api/sessions/default")
            r.raise_for_status()
            if r.json().get("status") != "WORKING":
                return finish("disconnected")
        except (httpx.HTTPError, ValueError, AttributeError):
            return finish("unreachable")

        for chat in chats:
            try:
                path = "/api/default/chats/" + quote(chat, safe="") + "/messages"
                async with client.stream("GET",base+path,params={"limit":50,"downloadMedia":"true"}) as r:
                    r.raise_for_status()
                    data = bytearray()
                    async for chunk in r.aiter_bytes(65536):
                        if len(data)+len(chunk)>4_000_000:
                            raise ValueError("History size limit")
                        data.extend(chunk)
                import json
                messages=json.loads(data)
                if not isinstance(messages,list):
                    raise ValueError("Expected list")
            except (httpx.HTTPError,ValueError):
                stats["errors"] += 1
                continue
            stats["checked"] += 1
            stats["full_windows"] += int(len(messages)>=50)
            for message in reversed(messages[:50]):
                if not isinstance(message,dict) or message.get("from")!=chat:
                    continue
                try:
                    _, reason, captured = await handler.capture({"payload":message})
                    if captured is not None:
                        stats["queued"] += 1
                    elif reason.startswith("Unavailable"):
                        stats["unavailable"] += 1
                except Exception:
                    # Never expose upstream URLs, message bodies or DB parameters.
                    stats["errors"] += 1
    return finish("partial" if stats["errors"] or stats["unavailable"] else "ok")
