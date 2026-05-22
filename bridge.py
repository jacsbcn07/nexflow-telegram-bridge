"""
NexFlow Telegram MTProto Bridge — Hetzner sidecar (container)
=============================================================

FastAPI server that reads public Telegram channels via MTProto (Telethon).
Runs as a Docker sidecar in the Hetzner stack, alongside n8n + postgres + caddy.

Architecture:
  n8n workflow (WF1 A3 Sentiment / WF3 alerts)
    -> http://telegram-bridge:8080/fetch?channels=...&limit=...
       Header: Authorization: Bearer <BEARER_TOKEN>
    -> (docker internal network nexflow_net)
    -> this FastAPI server (uvicorn)
    -> Telethon (MTProto, persistent .session in /data volume)
    -> Telegram official API
    <- public channel messages

Drop-in replacement for the Mac-based bridge that used Cloudflare tunnel.
No external port exposure — only reachable from inside docker network.

Code identical to scripts/telegram_bridge/telegram_bridge.py (Mac version).
Differences are handled via env vars in docker-compose:
  HOST=0.0.0.0          (listen on all interfaces, container-side)
  SESSION_NAME=/data/nexflow   (absolute path inside mounted volume)
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

from dotenv import load_dotenv
from fastapi import Body, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from telethon import TelegramClient
from telethon.errors import (
    ChannelPrivateError,
    FloodWaitError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)

load_dotenv()

LOG = logging.getLogger("telegram_bridge")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)-7s %(name)s %(message)s",
)

API_ID = int(os.getenv("TELEGRAM_API_ID", "0"))
API_HASH = os.getenv("TELEGRAM_API_HASH", "")
BEARER_TOKEN = os.getenv("BEARER_TOKEN", "")
SESSION_NAME = os.getenv("SESSION_NAME", "/data/nexflow")
PORT = int(os.getenv("PORT", "8080"))
HOST = os.getenv("HOST", "0.0.0.0")
MAX_LIMIT = int(os.getenv("MAX_LIMIT", "50"))
ALLOWED_CHANNELS_RAW = os.getenv("ALLOWED_CHANNELS", "")
ALLOWED_CHANNELS: Optional[set[str]] = (
    {c.strip().lstrip("@").lower() for c in ALLOWED_CHANNELS_RAW.split(",") if c.strip()}
    if ALLOWED_CHANNELS_RAW
    else None
)
ALERT_CHAT_DEFAULT = os.getenv("TELEGRAM_ALERT_CHAT_ID", "me")
SEND_MAX_LENGTH = int(os.getenv("SEND_MAX_LENGTH", "4096"))

if not API_ID or not API_HASH:
    sys.exit("ERROR: TELEGRAM_API_ID and TELEGRAM_API_HASH required in env")
if not BEARER_TOKEN or len(BEARER_TOKEN) < 16:
    sys.exit("ERROR: BEARER_TOKEN required in env (min 16 chars, generate random)")

client = TelegramClient(SESSION_NAME, API_ID, API_HASH)


@asynccontextmanager
async def lifespan(app: FastAPI):
    LOG.info("Starting Telethon client (session=%s)...", SESSION_NAME)
    await client.start()
    me = await client.get_me()
    LOG.info("Telethon connected as user_id=%s username=%s", me.id, me.username or "n/a")
    yield
    LOG.info("Stopping Telethon client...")
    await client.disconnect()


app = FastAPI(
    title="NexFlow Telegram Bridge (Hetzner)",
    description="MTProto bridge to read public crypto Telegram channels for sentiment pipeline.",
    version="2.0.0",
    lifespan=lifespan,
)


def _check_auth(authorization: Optional[str]) -> None:
    if not authorization or authorization != f"Bearer {BEARER_TOKEN}":
        raise HTTPException(status_code=401, detail="Invalid or missing Authorization header")


def _check_channel(channel: str) -> str:
    cleaned = channel.strip().lstrip("@").lower()
    if not cleaned or not cleaned.replace("_", "").isalnum():
        raise HTTPException(status_code=400, detail=f"Invalid channel handle: {channel}")
    if ALLOWED_CHANNELS is not None and cleaned not in ALLOWED_CHANNELS:
        raise HTTPException(
            status_code=403,
            detail=f"Channel '{cleaned}' not in ALLOWED_CHANNELS whitelist",
        )
    return cleaned


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "telethon_connected": client.is_connected(),
        "session": SESSION_NAME,
        "max_limit": MAX_LIMIT,
        "whitelist_size": len(ALLOWED_CHANNELS) if ALLOWED_CHANNELS else None,
    }


@app.get("/fetch")
async def fetch_channels(
    channels: str = Query(..., description="Comma-separated channel handles (no @)"),
    limit: int = Query(15, ge=1, le=MAX_LIMIT, description=f"Messages per channel (1-{MAX_LIMIT})"),
    authorization: Optional[str] = Header(None),
) -> JSONResponse:
    """
    Fetch latest messages from one or more public Telegram channels.

    Example:
      GET /fetch?channels=cointelegraph,whale_alert_io&limit=15
      Header: Authorization: Bearer <BEARER_TOKEN>

    Returns JSON: { messages: [...], count: N, errors: {...} }
    """
    _check_auth(authorization)

    channel_list = [_check_channel(c) for c in channels.split(",") if c.strip()]
    if not channel_list:
        raise HTTPException(status_code=400, detail="No valid channels provided")

    messages: list[dict] = []
    errors: dict[str, str] = {}

    for channel in channel_list:
        try:
            async for msg in client.iter_messages(channel, limit=limit):
                if msg.text:
                    messages.append({
                        "channel": channel,
                        "message_id": msg.id,
                        "text": msg.text,
                        "date": msg.date.astimezone(timezone.utc).isoformat() if msg.date else None,
                        "views": msg.views or 0,
                        "forwards": msg.forwards or 0,
                        "reactions_total": sum((r.count for r in (msg.reactions.results if msg.reactions else [])), 0),
                        "is_reply": msg.is_reply,
                    })
        except (UsernameInvalidError, UsernameNotOccupiedError):
            errors[channel] = "channel_not_found"
            LOG.warning("Channel not found: %s", channel)
        except ChannelPrivateError:
            errors[channel] = "channel_private"
            LOG.warning("Channel private: %s", channel)
        except FloodWaitError as e:
            errors[channel] = f"flood_wait:{e.seconds}s"
            LOG.warning("Flood wait %ss for %s", e.seconds, channel)
        except Exception as e:  # noqa: BLE001
            errors[channel] = f"error:{type(e).__name__}"
            LOG.exception("Unexpected error fetching %s", channel)

    return JSONResponse({
        "messages": messages,
        "count": len(messages),
        "channels_requested": channel_list,
        "errors": errors,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    })


class SendMessageRequest(BaseModel):
    message: str = Field(..., min_length=1, description="Text to send")
    chat_id: Optional[str] = Field(None, description="Target chat (default: own Saved Messages 'me')")
    parse_mode: Optional[str] = Field("markdown", description="markdown | html | None")
    silent: bool = Field(False, description="Send without notification sound")


@app.post("/send")
async def send_message(
    payload: SendMessageRequest = Body(...),
    authorization: Optional[str] = Header(None),
) -> JSONResponse:
    """
    Send a Telegram message via your own MTProto session (Telethon).
    Default chat_id is 'me' (Saved Messages — your own private chat).

    Example:
      POST /send
      Header: Authorization: Bearer <BEARER_TOKEN>
      Body: {"message": "🚨 BUY BTC entry 98500 stop 96800 conf 87%"}

    Returns JSON: { ok: bool, message_id, chat_id, sent_at }
    """
    _check_auth(authorization)

    text = payload.message.strip()
    if len(text) > SEND_MAX_LENGTH:
        text = text[: SEND_MAX_LENGTH - 20] + "\n…[truncated]"

    target = payload.chat_id or ALERT_CHAT_DEFAULT
    parse_mode = payload.parse_mode if payload.parse_mode in ("markdown", "html") else None

    try:
        sent = await client.send_message(
            target,
            text,
            parse_mode=parse_mode,
            silent=payload.silent,
            link_preview=False,
        )
    except FloodWaitError as e:
        raise HTTPException(status_code=429, detail=f"flood_wait:{e.seconds}s")
    except (UsernameInvalidError, UsernameNotOccupiedError):
        raise HTTPException(status_code=400, detail=f"chat_not_found:{target}")
    except Exception as e:  # noqa: BLE001
        LOG.exception("send_message failed to %s", target)
        raise HTTPException(status_code=500, detail=f"send_failed:{type(e).__name__}")

    return JSONResponse({
        "ok": True,
        "message_id": sent.id,
        "chat_id": str(target),
        "length": len(text),
        "parse_mode": parse_mode,
        "silent": payload.silent,
        "sent_at": datetime.now(timezone.utc).isoformat(),
    })


def main() -> None:
    import uvicorn
    LOG.info("Starting uvicorn on %s:%d (session=%s)", HOST, PORT, SESSION_NAME)
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
