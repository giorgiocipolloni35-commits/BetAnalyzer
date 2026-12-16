"""
Password unica per tutto il sito (variabile d'ambiente SITE_PASSWORD).

Senza la variabile il sito resta aperto come prima. Con la variabile ogni pagina
e ogni API chiedono l'accesso; il dispositivo resta collegato per un anno.
Cambiare la password scollega tutti i dispositivi.
"""
import hashlib
import hmac
import logging
import os
import secrets
import time
from datetime import timedelta
from pathlib import Path

from flask import jsonify, redirect, render_template, request, session

logger = logging.getLogger(__name__)

KEY_FILE = Path(__file__).resolve().parent.parent / "data" / ".session_key"
# Limite unico per tutti: l'indirizzo di chi chiama è falsificabile, perché il sito
# risponde anche sulla porta 5000 senza passare dal proxy. Chi è già dentro non ne risente.
MAX_FAILURES = 20
WINDOW_SECONDS = 15 * 60


def _session_key():
    """Chiave che firma i cookie: casuale, conservata nel volume per sopravvivere ai deploy."""
    try:
        if KEY_FILE.exists():
            key = KEY_FILE.read_bytes()
            if len(key) >= 32:
                return key
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_bytes(32)
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        return key
    except OSError as e:
        logger.warning(f"Chiave di sessione non salvata, al riavvio servirà rifare l'accesso: {e}")
        return secrets.token_bytes(32)


def _safe_next(target):
    """Solo percorsi interni: niente rimandi ad altri siti dopo l'accesso."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return "/"
    if "\\" in target or any(ord(c) < 32 for c in target):
        return "/"
    return target


def init_auth(app):
    password = os.getenv("SITE_PASSWORD", "").strip()
    if not password:
        logger.warning("SITE_PASSWORD non impostata: il sito è aperto a chiunque abbia l'indirizzo")
        return

    app.secret_key = _session_key()
    app.config.update(
        SESSION_COOKIE_NAME="betanalyzer_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(days=365),
    )
    # Nel cookie va un'impronta firmata della password, mai la password
    stamp = hmac.new(app.secret_key, password.encode(), hashlib.sha256).hexdigest()
    failures = []

    @app.before_request
    def require_login():
        if request.endpoint in ("login", "static"):
            return None
        if hmac.compare_digest(str(session.get("auth", "")).encode(), stamp.encode()):
            return None
        if request.path.startswith("/api/") or request.method != "GET":
            return jsonify({"error": "Accesso scaduto: ricarica la pagina e inserisci la password"}), 401
        return redirect("/login?" + _next_query(request.full_path.rstrip("?")))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        target = _safe_next(request.values.get("next"))
        if request.method == "GET":
            return render_template("login.html", next=target, error=None)

        now = time.time()
        failures[:] = [t for t in failures if now - t < WINDOW_SECONDS]
        if len(failures) >= MAX_FAILURES:
            return render_template("login.html", next=target,
                                   error="Troppi tentativi sbagliati. Riprova tra un quarto d'ora."), 429
        typed = request.form.get("password", "").strip()
        if not hmac.compare_digest(typed.encode(), password.encode()):
            failures.append(now)
            logger.warning("Accesso al sito: password sbagliata")
            return render_template("login.html", next=target, error="Password sbagliata."), 401
        session.permanent = True
        session["auth"] = stamp
        return redirect(target)


def _next_query(path):
    from urllib.parse import urlencode
    return urlencode({"next": path})
