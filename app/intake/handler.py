from __future__ import annotations
import os
import asyncio
from app.intake.recovery import valid_chat
from typing import Any, Dict, Optional, Tuple
from app.intake.security import verify_webhook_signature
from app.intake.waha import parse_waha_message
from contracts.models import IncomingMessage
from contracts.protocols import InboxRepo, Queue


class WebhookIntakeHandler:
    """Capture-first intake handler for selected group and channel messages."""

    def __init__(self, inbox_repo: InboxRepo, queue: Queue, webhook_secret: Optional[str] = None):
        self._lock = asyncio.Lock()
        self.inbox_repo = inbox_repo
        self.queue = queue
        self.webhook_secret = webhook_secret or os.getenv("WEBHOOK_SECRET", "")
        self.watched_chats = [
            c.strip()
            for c in os.getenv("WATCHED_CHATS", "").split(",")
            if c.strip()
        ]

    async def process_incoming(
        self,
        payload: Dict[str, Any],
        raw_body: bytes,
        signature: Optional[str] = None,
        timestamp: Optional[str] = None,
        waha_hmac: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[str]]:
        # 1. Verify HMAC Signature and timestamp
        is_valid, sig_err = verify_webhook_signature(
            raw_body, self.webhook_secret, signature, timestamp, waha_hmac_header=waha_hmac
        )
        if not is_valid:
            return False, f"Auth Error: {sig_err}", None

        return await self.capture(payload)

    async def capture(self, payload):
        """For authenticated events or direct WAHA history responses only."""
        if not isinstance(payload,dict) or payload.get("event","message") not in ("message","message.any"):
            return True, "Ignored: unsupported event", None
        data = payload.get("payload", payload)
        if not isinstance(data,dict) or data.get("fromMe"):
            return True, "Ignored: invalid or outbound", None
        chat = str(data.get("from") or "")
        if not valid_chat(chat) or chat not in self.watched_chats:
            return True, "Ignored: unselected source", None
        if "Waiting for this message" in str(data.get("body","")):
            return True, "Unavailable: pending decryption", None
        # 2. Normalize message
        msg: IncomingMessage = await asyncio.to_thread(parse_waha_message, payload)
        if data.get("hasMedia") and not msg.media_path:
            return True, "Unavailable: media", None
        msg.sender = ""
        if not msg.media_path and not msg.raw_text.strip():
            return True, "Ignored: Empty or non-message event", None

        async with self._lock:
            return await self._save(msg)

    async def _save(self, msg):
        # 4. Deduplication by message hash
        if await self.inbox_repo.is_duplicate_message(msg.message_hash):
            return True, "Ignored: Duplicate message hash", None

        # 5. Capture-first: persist to DB raw inbox BEFORE any AI / rules call
        inbox_item = await self.inbox_repo.save_raw_message(msg)

        # 6. Enqueue for async worker pipeline (groups get higher priority 5, channels priority 1)
        priority = 5 if msg.is_group or msg.is_self_forward else 1
        queue_payload = {
            "inbox_id": inbox_item.id,
            "message": msg.model_dump(mode="json"),
        }
        await self.queue.enqueue(queue_payload, priority=priority)

        return True, "Successfully captured and queued", inbox_item.id
