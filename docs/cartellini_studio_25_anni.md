# Cartellini: cosa dicono 25 anni di partite

Studio del 20/12/2026 su **133.681 partite** (20 campionati europei, stagioni 2000-01 → 2026-27,
dati gratuiti di football-data.co.uk) più la stagione 2025-26 di Sofascore per i moduli.

Metodo: per ogni partita un numero di gialli **atteso** calcolato solo con dati precedenti
(quanti gialli prende di solito ciascuna squadra, quanti ne fa prendere all'avversaria, media del
campionato, arbitro dove c'è). Poi si guarda dove i gialli veri si scostano dall'atteso.
"Rapporto 1,10" = 10% di gialli in più del previsto.

## Cosa conta

| Situazione | Rapporto | Note |
|---|---|---|
| Derby della stessa città/zona | 1,09 | 4.362 partite |
| Grandi rivalità (Real-Barça, Inter-Juve, Celtic-Rangers…) | 1,26 | 743 partite |
| Derby dal 2019 (con il VAR) | 1,10 | l'effetto non è sparito |
| Squadra di casa strafavorita | 0,82 | partite a senso unico: meno falli |
| La squadra favorita (per i suoi gialli) | 0,91 | chi ha la palla fa meno falli |
| Partita equilibrata | 1,02 | |
| Arbitro severo (storico ×1,15 o più) | 1,08 | conta davvero |
| Arbitro morbido (×0,85 o meno) | 0,89 | |
| Ultimo 10% della stagione | 0,91 | |
| Fine stagione, niente in palio per entrambe | 0,90 | |
| Agosto-ottobre | 1,04-1,05 | arbitri più severi a inizio stagione |
| Maggio | 0,89 | |

## Multiple nella stessa partita

Giocatori di **squadre opposte** vengono ammoniti insieme più spesso del prodotto delle loro
probabilità: quando la partita si accende i falli arrivano da tutte e due le parti. Tra compagni di
squadra nessun effetto. 30.884 partite (Transfermarkt 2013-2025, 7 campionati), giocatori con almeno
60 minuti:

| Combinazione | Veri / prodotto delle probabilità |
|---|---|
| 2 compagni di squadra | 1,00 |
| 2 di squadre opposte (tutti) | 1,07-1,08 |
| 2 di squadre opposte, tra i 3 più a rischio di ogni squadra | 1,08 |
| Tripla 2+1, tra i 3 più a rischio di ogni squadra | 1,18-1,20 |

Il sito propone coppie e triple di squadre opposte con x1,07 e x1,15 (un po' più prudenti):
`logic/card_combos.py`. Se la quota della multipla è il prodotto delle quote singole, è valore in più.
(`tools/studio_cartellini/tm_arbitro_multiple.py`)

## Arbitro: lo storico lungo

Su 61.680 squadre-partita (Transfermarkt 2013-2025, arbitro in tutti e 7 i campionati) l'arbitro conta
(+0,6-0,9% sulla previsione dei gialli di squadra). Con lo storico che ha il sito (1-2 stagioni) il peso
migliore è quello che usava già; con lo storico lungo (dal 2012, le stagioni vecchie pesano la metà
ogni anno) può pesare circa il doppio. Prova sul modello del sito (2025-26, 42.000 presenze, storico
fino al 2024-25): +0,05% con il moltiplicatore alla potenza 1,5, meglio in 7 campionati su 8 (Francia
-0,03%). In uso: `logic/referees.py` con `logic/arbitri_storico.json`, da rifare ogni estate con
`tools/studio_cartellini/tm_arbitri.py`. Tutti gli arbitri del 2025-26 trovati (nomi spagnoli e
diminutivi inglesi compresi); per gli arbitri nuovi resta il calcolo di prima.

## Cosa NON conta (nonostante si creda)

- **Modulo contro modulo**: rifatto su 14 stagioni (2012-2025, 7 campionati, 61.382 squadre-partita,
  modulo iniziale da Transfermarkt). Famiglie (difesa a 3/4/5, 1/2/3 punte): tutte tra 0,96 e 1,04;
  atteggiamento (difensivo/offensivo) tra 0,97 e 1,01; moduli esatti tra 0,91 e 1,12 ma con poche
  partite per coppia. Prova di previsione (imparato 2013-2019, provato 2020-2025): aggiungere il
  modulo **peggiora** le previsioni (−0,02% famiglie, −0,05% moduli esatti). Lo stile di gioco è già
  nei gialli che una squadra prende e fa prendere di solito. (`tools/studio_cartellini/tm_moduli.py`)
- **Giocatore contro una squadra precisa** ("ha già preso 2 gialli contro il Como", "ha già segnato
  2 gol al Milan"): 786.000 presenze, 2013-2025. Chi l'ha già fatto 2+ volte contro quella squadra
  ci ricasca il 7% (gialli) e il 10% (gol) più dell'atteso, ma quasi tutto perché è un giocatore che
  supera l'atteso contro tutte. Tolto questo, la squadra specifica aggiunge +0,01% (gialli) e
  +0,03% (gol) alla previsione: rumore, non inserito. (`tools/studio_cartellini/tm_contro_squadra.py`)
- **Precedente cattivo**: se l'ultima sfida tra le due è stata piena di gialli o di espulsioni,
  la prossima non ne ha di più (rapporto 0,99). Niente "vendetta".
- **Lotta salvezza / posizioni vicine in classifica**: nessun effetto (0,97-0,98, come le altre).
- **Giorno della settimana**: nessun effetto.
- **Neopromosse**: leggermente meno gialli (0,96), effetto piccolo.

## Livello del campionato

I gialli a partita cambiano negli anni. Stagione in corso contro la scorsa: Serie A −11% (3,3 a
partita, il livello più basso in 20 anni), Premier +11% (4,2), Liga +2%, Bundesliga −3%, Ligue 1 −5%.
Per prevedere la seconda metà di stagione conviene mescolare la stagione scorsa (circa 65-75%)
con quella in corso (25-35%): fidarsi solo della stagione in corso sbaglia di più.

## Cosa è cambiato nel modello (scraper/cards.py)

- Derby: +14% (prima +20% schiacciato dalla taratura, in pratica +6-7%).
- Scontro tra squadre di vertice vicine: +6% (prima +10%).
- Lotta salvezza e posizioni vicine: tolti (prima +12% e +8%, smentiti dai dati).
- Ultime giornate: −4% nell'80-90% della stagione, −9% nell'ultimo decimo.
- Questi effetti ora si applicano **dopo** la taratura, così valgono quanto misurato.

Prova sul modello dei giocatori (2025-26, 42.000 presenze): log loss +0,1%; nelle ultime
giornate i gialli attesi passano da 990 a 889 contro 860 veri.

## Limiti

- Chi prende il giallo resta in gran parte caso: anche i bookmaker ordinano bene solo il 60% delle
  coppie (50 = a caso).
- L'arbitro è nei dati di football-data solo per Inghilterra e Scozia (in Transfermarkt per tutti e 7 i campionati).
