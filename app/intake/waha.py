from __future__ import annotations
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
import httpx

from contracts.models import IncomingMessage
from contracts.protocols import IntakeSource

MEDIA_DIR = Path("app_data/media")


def download_or_save_media(
    source_id: str,
    media_info: Dict[str, Any],
    base_url: str = "",
    api_key: str = "",
) -> Optional[str]:
    """Downloads or saves media locally from WAHA URL or base64 data payload."""
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    url = media_info.get("url")
    data_b64 = media_info.get("data")
    raw_filename = str(media_info.get("filename") or "media.png")
    clean_filename = "".join(c for c in raw_filename if c.isalnum() or c in "._-")
    target_path = MEDIA_DIR / f"{hashlib.sha256(source_id.encode()).hexdigest()}_{clean_filename[:80]}"

    if target_path.exists():
        return str(target_path)

    if data_b64 and len(data_b64) <= 12000000:
        try:
            import base64
            if "," in data_b64:
                data_b64 = data_b64.split(",", 1)[1]
            target_path.write_bytes(base64.b64decode(data_b64,validate=True))
            return str(target_path)
        except Exception:
            pass

    if url:
        if url.startswith("http://") or url.startswith("https://") or url.startswith("/"):
            fetch_url = url if url.startswith("http") else f"{base_url.rstrip('/')}{url}"
            from urllib.parse import urlsplit
            expected,actual=urlsplit(base_url),urlsplit(fetch_url)
            if ((expected.scheme,expected.netloc)!=(actual.scheme,actual.netloc)
                    or not actual.path.startswith("/api/files/")
                    or any(c in actual.path for c in ("..","%","\\"))):
                return None
            try:
                headers = {"X-Api-Key": api_key} if api_key else {}
                with httpx.stream("GET",fetch_url,headers=headers,timeout=10.0,trust_env=False) as resp:
                    if resp.status_code == 200:
                        data=bytearray()
                        for chunk in resp.iter_bytes(65536):
                            if len(data)+len(chunk)>9_000_000:
                                return None
                            data.extend(chunk)
                        target_path.write_bytes(data)
                        return str(target_path)
            except Exception:
                pass


    return None


def parse_waha_message(payload: Dict[str, Any]) -> IncomingMessage:
    """Normalizes raw WAHA message event payload into IncomingMessage."""
    data = payload.get("payload") or payload

    source_id = str(data.get("id") or "")
    chat_id = str(data.get("from") or "")
    raw_text = str(data.get("body") or "")
    sender = str(data.get("_data", {}).get("notifyName") or data.get("sender", {}).get("pushname") or "")

    # Group and channel detection
    is_group = chat_id.endswith("@g.us")
    is_channel = chat_id.endswith("@newsletter")
    is_self_forward = chat_id.endswith("@c.us") and ("myself" in chat_id.lower() or "me" in chat_id.lower())

    # Media handling
    media_path = None
    media_mime = None
    if data.get("hasMedia") and data.get("media"):
        m = data["media"]
        media_mime = m.get("mimetype")
        base_url = os.getenv("WAHA_BASE_URL", "http://whatsapp:3000")
        api_key = os.getenv("WAHA_API_KEY", "")
        media_path = download_or_save_media(source_id, m, base_url, api_key)


    # Content hash for deduplication
    digest = hashlib.sha256(Path(media_path).read_bytes()).hexdigest() if media_path else ""
    content_str = digest + f"{chat_id}:{raw_text}:{media_mime or ''}"
    message_hash = hashlib.sha256(content_str.encode("utf-8")).hexdigest()

    stamp=datetime.now(timezone.utc)
    if data.get("timestamp"):
        try:
            ts=float(data["timestamp"])
            stamp=datetime.fromtimestamp(ts / 1000 if ts > 1e11 else ts, timezone.utc)
        except (ValueError,TypeError,OverflowError,OSError):
            pass
    return IncomingMessage(
        source_id=source_id,
        chat_id=chat_id,
        chat_name=chat_id.split("@")[0],
        sender=sender,
        timestamp=stamp,
        raw_text=raw_text,
        media_path=media_path,
        media_mime=media_mime,
        is_group=is_group,
        is_channel=is_channel,
        is_self_forward=is_self_forward,
        message_hash=message_hash,
    )


class WAHAIntakeAdapter:
    """Interacts with WAHA Core container in listen-only mode."""

    def __init__(self, base_url: Optional[str] = None, api_key: Optional[str] = None):
        self.base_url = base_url or os.getenv("WAHA_BASE_URL", "http://whatsapp:3000")
        self.api_key = api_key or os.getenv("WAHA_API_KEY", "")
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)

    async def poll_or_receive(self) -> List[IncomingMessage]:
        # Listen-only mode receives messages via webhooks
        return []

    def get_status(self) -> Dict[str, Any]:
        try:
            headers = {"X-Api-Key": self.api_key} if self.api_key else {}
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(f"{self.base_url}/api/sessions/default", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    status = data.get("status", "STOPPED")
                    return {
                        "connected": status == "WORKING",
                        "engine": "WAHA Core (WEBJS)",
                        "status": status,
                        "phone": data.get("me", {}).get("id"),
                    }
        except Exception as e:
            return {
                "connected": False,
                "engine": "WAHA Core (WEBJS)",
                "error": str(e),
                "status": "UNREACHABLE",
            }
        return {"connected": False, "status": "DISCONNECTED"}

    def get_qr(self) -> Optional[str]:
        try:
            headers = {"X-Api-Key": self.api_key} if self.api_key else {}
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(f"{self.base_url}/api/default/auth/qr", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    return data.get("qr")
        except Exception:
            pass
        return None
