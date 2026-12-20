# Studio dei cartellini su 25 anni

Programmi usati per [docs/cartellini_studio_25_anni.md](../../docs/cartellini_studio_25_anni.md) e per i
pesi di `logic/card_totals.py`. Si avviano dalla cartella del progetto. I dati (circa 56 MB) stanno in
`data/`, che non va su GitHub: se mancano si riscaricano gratis con il primo comando.

| Ordine | Programma | Cosa fa |
|---|---|---|
| 1 | `scarica.py` | Scarica i CSV di football-data.co.uk in `data/storico_fd` (salta quelli già presenti) |
| 2 | `fd_cov.py` | Quante partite per campionato e da quando ci sono arbitro e falli |
| 3 | `fd_study.py` | Gialli attesi per ogni partita, solo con dati precedenti; salva `data/studio_cartellini/fd_rows.pkl` |
| 4 | `fd_report.py` | Rapporto veri/attesi per situazione: derby, favorita, arbitro, fase della stagione… |
| 5 | `fd_tension.py` | Verifica dei fattori di tensione del modello |
| 6 | `fd_drift.py` | Quanto pesare la stagione in corso rispetto alla scorsa |
| 7 | `fd_total2.py` | Modello dei gialli totali: prove fattore per fattore, Over 2,5-5,5 |
| 8 | `fd_final.py` | Pesi `W` e taratura `CAL` finali da copiare in `logic/card_totals.py` |
| — | `formations.py` | Modulo contro modulo (solo stagione 2025-26, dalla cache di Sofascore e `data/tm_positions.json`) |
| — | `tm_load.py` | Scarica l'archivio pubblico Transfermarkt (2012-oggi) in `data/transfermarkt`, circa 220 MB |
| — | `tm_moduli.py` | Modulo contro modulo su 14 stagioni |
| — | `tm_contro_squadra.py gialli` / `gol` | Il giocatore ci ricasca contro la stessa squadra? |
| — | `tm_arbitro_multiple.py` | Quanto pesare l'arbitro; multiple di giocatori della stessa partita |
| — | `fd_pareggi.py` | Le squadre che pareggiano tanto continuano? (andata→ritorno 0,00; ultime 5 stagioni 49%) |
| — | `fd_pareggi_partita.py` | Cosa prevede il pareggio di una partita: quote, tendenza, classifica; l'astinenza no |
| — | `fd_pareggi_tabella.py` | **Ogni estate**: rifà `logic/pareggi_storico.json` per la pagina Martingala |
| — | `tm_arbitri.py` | **Ogni estate**: rifà `logic/arbitri_storico.json` (storico lungo degli arbitri usato dal sito) |

Esempio:

    venv/bin/python tools/studio_cartellini/scarica.py
    venv/bin/python tools/studio_cartellini/fd_study.py
    venv/bin/python tools/studio_cartellini/fd_report.py

`formations.py` è superato da `tm_moduli.py` (14 stagioni invece di una).
