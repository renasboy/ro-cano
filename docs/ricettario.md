# Il primo algoritmo di Ro Cano

Copia algo/my_first_algo.py in algo/prova.py. Modifica solo la funzione.

```python
def decide(bot):
    if not bot.has_position and bot.rsi < 30:
        return bot.buy(percentage=25, reason="RSI basso")
    if bot.has_position and bot.price > bot.break_even_price:
        return bot.sell()
    return bot.hold()
```

Dalla cartella ro-cano esegui i comandi seguenti.

```sh
./bin/ro-cano check prova --it
./bin/ro-cano backtest prova --minutes 300
```

Se Ruff segnala F821 verifica il nome della variabile alla riga indicata.
Per SyntaxError controlla parentesi, rientri e i due punti dopo if.
Per Dati insufficienti aumenta lo storico o riduci il periodo. Il controllo
usa dati sintetici e non garantisce guadagni. Esegui solo codice fidato.

Per avviare la simulazione inserisci STRATEGY=prova nel file .env e lancia
`docker compose up -d --force-recreate --no-deps runner`. Ripeti dopo una modifica.
La versione precedente rimane nello storico. In Grafana controlla capitale,
decisioni e commissioni incluse nei saldi. Confronta periodi diversi.

## Guida rapida alle formule

Ogni candela dura un minuto. Ro Cano decide alla chiusura e simula lo scambio
all'apertura della candela successiva, quando questa si chiude. Se manca un
minuto la strategia aspetta. buy() spende il 50% del denaro disponibile,
sell() vende il 100% delle unità possedute. Usa percentage tra 0 escluso e
100 incluso. hold() o None significa attendere.

| Formula | Significato |
|---|---|
| bot.price, bot.price_ago(minutes=15), bot.price_ago(hours=1) | Ultima chiusura e prezzi precedenti |
| bot.hour.min, bot.day.max, bot.week.mean | Minimo, massimo e media delle chiusure. Tutti e tre disponibili per ora, giorno e settimana |
| bot.sma(20), bot.ema(20), bot.wma(20) | Media semplice, esponenziale e ponderata |
| bot.rsi, bot.get_rsi(21) | Quota percentuale dei rialzi sulle variazioni assolute di 14 o 21 minuti. Vale 50 a prezzo costante |
| bot.macd, bot.macd_signal, bot.macd_histogram | Differenza tra EMA 12 e 26, segnale EMA 9 e differenza dal segnale. Calcolo sulle ultime 180 chiusure |
| bot.macd_trend | breakup se l'istogramma passa sopra zero, breakdown se scende sotto, altrimenti up o down |
| bot.atr, bot.bollinger.upper, bot.bollinger.lower | Media del true range su 14 minuti e bande a due deviazioni standard dalla media a 20 minuti |
| bot.roc(10), bot.momentum(10) | Variazione percentuale e assoluta |
| bot.is_rising(15), bot.is_falling(15) | Prezzo superiore o inferiore a 15 minuti fa |
| bot.balance.base, bot.balance.quote, bot.balance.total_value | Quantità, liquidità e valore complessivo |
| bot.has_position, bot.break_even_price | Presenza di una posizione e prezzo di pareggio incluse le commissioni |
| bot.last_action, bot.last_trade_price | Ultima operazione eseguita e relativo prezzo |

Per usare bot.week.mean servono 10080 minuti consecutivi. Vedi
algo/boring_but_safe.py per un esempio. Il nome non garantisce sicurezza.
