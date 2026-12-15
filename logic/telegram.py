"""Avvisi brevi su Telegram. Gratis: serve un bot (da @BotFather) e la chat dove scrivere.
Variabili d'ambiente: TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID (anche più di una, separate da virgola).
Senza queste variabili non fa niente."""
import logging
import os

import requests

logger = logging.getLogger(__name__)


def enabled():
    return bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"))


def send(text):
    """True se il messaggio è arrivato a tutte le chat."""
    token, chats = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID", "")
    if not (token and chats):
        return False
    ok = True
    for chat in (c.strip() for c in chats.split(",") if c.strip()):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=15, json={
                "chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
            if not r.ok:
                ok = False
                logger.warning(f"Telegram: risposta {r.status_code}")
        except requests.RequestException as e:
            ok = False
            logger.warning(f"Telegram non raggiungibile: {type(e).__name__}")
    return ok
