#!/usr/bin/env python3
"""
BetAnalyzer — Nightly Scheduler (Docker version)

Replaces cron-based nightly_docker.sh with a reliable Python scheduler.
Uses APScheduler to run precache + nightly_sync at fixed times (UTC).

Runs as a long-lived process inside the 'nightly' Docker container.
"""

import os
import sys
import logging
import subprocess
from datetime import datetime
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from dotenv import load_dotenv

# Setup
sys.path.insert(0, os.path.dirname(__file__))
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler("data/scheduler.log"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("scheduler")


def run_nightly():
    """Full nightly update: precache + invalidate teams cache + nightly_sync."""
    logger.info("=" * 50)
    logger.info("🌙 Nightly update START")
    logger.info("=" * 50)

    # 1. Precache partite (Football-Data.org)
    logger.info("[STEP 1] Precache partite...")
    try:
        result = subprocess.run(
            [sys.executable, "precache_all.py"],
            capture_output=True, text=True, timeout=1800,
        )
        if result.stdout:
            logger.info(result.stdout.strip())
        if result.returncode != 0:
            logger.error(f"Precache failed (exit {result.returncode}): {result.stderr}")
    except subprocess.TimeoutExpired:
        logger.error("Precache timeout (30 min)")
    except Exception as e:
        logger.error(f"Precache error: {e}")

    # 1b. Modulo ufficiale di ogni partita (Sofascore), per la Formazione tipo delle squadre, e
    # decisioni riviste al VAR, per la pagina Arbitri
    logger.info("[STEP 1b] Moduli delle partite giocate (Sofascore)...")
    try:
        from scraper.formations import update_formations
        from scraper.var_reviews import update_var
        from scraper.penalties import PenaltyAnalyzer, LEAGUE_CODES
        pa = PenaltyAnalyzer(os.getenv("FOOTBALL_DATA_API_KEY"))
        for code in LEAGUE_CODES.values():
            try:
                data = pa._get(f"/competitions/{code}/matches", params={"status": "FINISHED"}) or {}
                added = update_formations(code, data.get("matches", []))
                logger.info(f"  {code}: {added} moduli aggiunti")
                added = update_var(code, data.get("matches", []))
                logger.info(f"  {code}: {added} partite lette per il VAR")
            except Exception as e:
                logger.error(f"  {code} moduli: {e}")
    except Exception as e:
        logger.error(f"Moduli error: {e}")

    # 2. Invalida cache statistiche Teams
    cache_file = Path("data/competitions_stats_cache.json")
    if cache_file.exists():
        cache_file.unlink()
        logger.info("[STEP 2] Cache Teams invalidata")
    else:
        logger.info("[STEP 2] Nessuna cache Teams da invalidare")

    # 3. Sync giocatori Sportmonks
    logger.info("[STEP 3] Sync giocatori (Sportmonks)...")
    try:
        from scraper.nightly_sync import run_nightly_sync
        run_nightly_sync()
    except ImportError:
        # Fallback: run as subprocess
        try:
            result = subprocess.run(
                [sys.executable, "-m", "scraper.nightly_sync"],
                capture_output=True, text=True, timeout=3600,
            )
            if result.stdout:
                logger.info(result.stdout.strip())
            if result.returncode != 0:
                logger.error(f"Nightly sync failed (exit {result.returncode}): {result.stderr}")
        except subprocess.TimeoutExpired:
            logger.error("Nightly sync timeout (60 min)")
        except Exception as e:
            logger.error(f"Nightly sync error: {e}")
    except Exception as e:
        logger.error(f"Nightly sync error: {e}")

    # 3b. Dettagli partite giocate (gol, cartellini, formazioni) per tutti i campionati.
    # Di giorno le pagine Rigori/Cartellini/Arbitri/Marcatori trovano la cache già
    # pronta invece di scaricare le partite nuove mentre l'utente aspetta.
    # Dopo lo step 3, così le rose aggiornate servono a collegare gli ID giocatore.
    logger.info("[STEP 3b] Dettagli partite (football-data + Sofascore)...")
    try:
        from scraper.penalties import PenaltyAnalyzer, LEAGUE_CODES
        pa = PenaltyAnalyzer(os.getenv("FOOTBALL_DATA_API_KEY"))
        for league_key in LEAGUE_CODES:
            code = LEAGUE_CODES[league_key]
            try:
                # Rose aggiornate prima dei dettagli: servono a collegare i giocatori
                pa.refresh_rosters(code)
            except Exception as e:
                logger.error(f"  {league_key} rose: {e}")
            try:
                pa.analyze_league(league_key)
            except Exception as e:
                logger.error(f"  {league_key}: {e}")
            try:
                # Nomi e posizioni per Martingala e Record: di giorno non si aspetta
                from scraper.standings import load_standings
                load_standings(code, refresh=True)
            except Exception as e:
                logger.error(f"  {league_key} classifica: {e}")
            try:
                pa.repair_swapped_ids(code)
            except Exception as e:
                logger.error(f"  {league_key} giocatori scambiati: {e}")
            try:
                pa.remap_fallback_ids(code)
            except Exception as e:
                logger.error(f"  {league_key} id giocatori: {e}")
            try:
                # Rigori sbagliati/parati per le partite salvate prima che venissero registrati
                pa.upgrade_missed_penalties(LEAGUE_CODES[league_key])
            except Exception as e:
                logger.error(f"  {league_key} rigori sbagliati: {e}")
        logger.info("  ✅ Dettagli partite OK")
    except Exception as e:
        logger.error(f"Dettagli partite error: {e}")

    # 3c. Chiusura previsioni per il backtest (servono i dettagli appena aggiornati)
    logger.info("[STEP 3c] Chiusura previsioni (backtest)...")
    try:
        from logic.backtest import settle_pending
        settle_pending()
    except Exception as e:
        logger.error(f"Chiusura previsioni error: {e}")
    try:
        from logic.backtest import settle_card_bets
        settle_card_bets()
    except Exception as e:
        logger.error(f"Chiusura giocate cartellini error: {e}")
    try:
        from logic.backtest import settle_predictions
        settle_predictions()
    except Exception as e:
        logger.error(f"Chiusura consigli error: {e}")
    try:
        from logic.backtest import settle_single_bets
        settle_single_bets()
    except Exception as e:
        logger.error(f"Chiusura giocate singole error: {e}")

    # 4. Sofascore player stats (3 leagues per night, rotates through all 9)
    logger.info("[STEP 4] Sofascore player stats (3-league rotation)...")
    try:
        result = subprocess.run(
            [sys.executable, "fetch_sofascore_stats.py", "--rotate", "3"],
            capture_output=True, text=True, timeout=3600,
        )
        if result.stdout:
            lines = result.stdout.strip().split("\n")
            for line in lines[-8:]:
                logger.info(f"  {line}")
        if result.returncode != 0:
            logger.error(f"Sofascore stats failed (exit {result.returncode}): {result.stderr[-200:]}")
        else:
            logger.info("  ✅ Sofascore stats OK")
    except subprocess.TimeoutExpired:
        logger.error("Sofascore stats timeout (60 min)")
    except Exception as e:
        logger.error(f"Sofascore stats error: {e}")

    logger.info("✅ Nightly update DONE")
    logger.info("=" * 50)


def run_weekly():
    """Weekly data enrichment: market values, squad values, VAR stats."""
    logger.info("=" * 50)
    logger.info("📊 Weekly enrichment START")
    logger.info("=" * 50)

    scripts = [
        ("fetch_tm_positions.py", "Detailed Positions (TM)", 600),
        ("fetch_squad_values.py", "Squad Values (TM)", 120),
        ("fetch_market_values.py", "Player Market Values (TM)", 600),
        # fetch_var_stats.py tolto: usa Sportmonks, non più disponibile (data/var_stats.json resta com'è)
        ("fetch_referee_stats.py", "Referee Stats (TM)", 600),
        ("fetch_brazil_stats.py", "Brazil Player Stats (TM)", 900),
    ]

    for script, label, timeout_s in scripts:
        logger.info(f"[WEEKLY] {label}...")
        try:
            result = subprocess.run(
                [sys.executable, script],
                capture_output=True, text=True, timeout=timeout_s,
            )
            # Log last 5 lines of output (summary)
            if result.stdout:
                lines = result.stdout.strip().split("\n")
                for line in lines[-5:]:
                    logger.info(f"  {line}")
            if result.returncode != 0:
                logger.error(f"  {label} failed (exit {result.returncode}): {result.stderr[-200:]}")
            else:
                logger.info(f"  ✅ {label} OK")
        except subprocess.TimeoutExpired:
            logger.error(f"  {label} timeout ({timeout_s}s)")
        except Exception as e:
            logger.error(f"  {label} error: {e}")

    logger.info("✅ Weekly enrichment DONE")
    logger.info("=" * 50)


if __name__ == "__main__":
    scheduler = BlockingScheduler(timezone="UTC")

    # Nightly job: 04:15 UTC (= 06:15 CEST) — every day
    scheduler.add_job(run_nightly, "cron", hour=4, minute=15, id="nightly")

    # Weekly job: Monday 05:00 UTC (= 07:00 CEST) — after nightly finishes
    scheduler.add_job(run_weekly, "cron", day_of_week="mon", hour=5, minute=0, id="weekly")

    # Run immediately on startup if we missed today's window
    now = datetime.utcnow()
    if now.hour >= 5:
        logger.info("⏰ Startup after scheduled time — running nightly now...")
        run_nightly()

    # next_run_time esiste solo dopo scheduler.start(): prima darebbe AttributeError
    logger.info("📅 Scheduler avviato")
    logger.info("   Nightly: 04:15 UTC ogni giorno")
    logger.info("   Weekly:  Lunedì 05:00 UTC")

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler fermato")
