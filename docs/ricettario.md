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

## Modificare Maddog e Ro Cano che ritorna

Cerca nel file l'ID della regola che vedi in Grafana. Per cambiare una soglia
modifica il numero nell'`if` dentro `decide(bot)`. Mantieni l'ID, la rientranza
e l'ordine: in ogni gruppo vale la prima regola che scatta.
Ogni strategia definisce gli indicatori nella sezione `INDICATORI` dentro
`decide(bot)`. Per aggiungere una media, copia una riga vicina e cambia nome,
periodo e minuti. Ad esempio:

```python
m.sma300_55m = bot.sma(300, minutes_ago=55)
m.change_55m_pct = bot.percent_change(m.sma300, m.sma300_55m)
```

La media richiede 355 candele chiuse (300 + 55), meno delle 1.170 attuali.
Il runner richiede più storico se necessario. Usa il nuovo nome nella
condizione. Prima di eliminare una definizione, controlla se è usata in
altre formule o regole. Il motore registra i valori letti dalla condizione.
Per una nuova regola usa un ID univoco nella motivazione, ad esempio
`reason="B9001 | descrizione"`.

## Guida rapida alle formule

Ogni candela dura un minuto. Ro Cano decide alla chiusura e simula lo scambio
all'apertura della candela successiva, quando questa si chiude. Se manca un
minuto la strategia aspetta. Senza una percentuale esplicita, `bot.buy()`
usa `default_buy_percentage` del denaro disponibile (50% di default) e
`bot.sell()` usa `default_sell_percentage` delle unità possedute (100%).
Configura questi valori in `etc/runners.toml`. La percentuale scritta nella
regola ha la precedenza: deve essere maggiore di 0 e al massimo 100.
`hold()` o `None` significa attendere.

Una SMA a 450 minuti calcolata 720 minuti fa richiede 1.170 chiusure.
Il runner richiede automaticamente le candele mancanti. Se non sono
disponibili, aspetta senza creare ordini. Non serve impostare il numero
nel file della strategia o in `runners.toml`. In **Latest decisions** trovi
strategia, sessione, percentuale richiesta e motivo. Una richiesta non è
un ordine eseguito.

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

## Altre formule nella versione 0.2

| Formula | Significato |
|---|---|
| bot.wilder_rsi(14) | RSI con media di Wilder sullo storico disponibile; bot.rsi conserva la formula semplice |
| bot.vwap(60) | Prezzo tipico medio ponderato per volume, approssimato dalle candele; errore se il volume totale è zero |
| bot.obv(60) | Somma del volume con segno su 60 variazioni, partendo da zero |
| bot.highest(hours=4), bot.lowest(hours=4), bot.average(hours=4) | Massimo, minimo e media delle chiusure |
| bot.change_percentage(hours=4) | Variazione percentuale rispetto a quattro ore fa |
| bot.month.mean | Media di 30 giorni (servono 43200 minuti) |
| bot.fee | Commissione proporzionale simulata |
| bot.profit_percentage, bot.unrealized_profit | Rendimento e profitto stimati sulla posizione corrente al netto della commissione di vendita |

Il calcolo usa solo candele già chiuse.

## Confrontare gli algoritmi (0.3)

```sh
./bin/ro-cano backtest-compare my_first_algo,boring_but_safe --minutes 300 --capital 1000 --slippage-bps 10
```

Confronta rendimento netto, perdita massima (drawdown), commissioni e operazioni
simulate sullo stesso periodo. Lo slippage di 10 punti base corrisponde allo
0,10% del prezzo per operazione e peggiora il prezzo di esecuzione. Il risultato
non garantisce guadagni futuri. La simulazione non considera la coda degli
ordini o esecuzioni parziali.

bot.slippage_bps indica lo slippage simulato, bot.fees_paid le commissioni
accumulate e bot.realized_profit il profitto realizzato. Il prezzo di pareggio
e il profitto della posizione includono commissione e slippage della vendita.

## Limiti di rischio (0.4)

Il sistema controlla il valore stimato della posizione e della liquidità,
inclusi i costi della vendita. Se supera la perdita massima configurata,
sospende la strategia. La posizione rimane aperta. Il registro ordini in
Grafana mostra le operazioni simulate, quelle rifiutate e quelle scadute.
Il backtest usa gli stessi limiti. Una sospensione per rischio richiede
l'intervento dell'amministratore. Non inserire mai le credenziali reali
nella strategia.

## Confrontare due revisioni (0.7)

Con la strategia predefinita puoi provare:

```sh
./bin/update --compare --strategy boring_but_safe --minutes 300
```

Per confrontare una nuova versione dello stesso algoritmo, pubblica il commit
su ro-cano-algos e lancia `./bin/update --compare` sul server. I due test usano
le stesse candele, senza cambiare la strategia attiva. Nel rapporto, `delta`
è la differenza tra la nuova versione e quella attuale. Controlla anche le
commissioni, il drawdown e le sospensioni. Il risultato non è una garanzia.

Se il rapporto indica `promotable: true`, puoi scegliere di attivare la nuova
versione **solo in simulazione** con `./bin/update --promote ID`, sostituendo
ID con il codice completo del rapporto. Se il controllo fallisce, verifica
che la cartella algo sia pulita e che ci siano abbastanza candele consecutive.
Se la versione attiva è cambiata, ripeti il confronto.

## Verifica manuale degli ordini Kraken (0.8)

Il runner continua a operare solo in simulazione. La procedura separata per
gli ordini limite spot BTC/EUR è disattivata per impostazione predefinita.
Con `enabled = false`, `./bin/execution preview buy QUANTITÀ PREZZO` chiede
a Kraken di verificare i dati senza eseguire l'ordine. Sostituisci QUANTITÀ
con il numero di BTC e PREZZO con il prezzo in euro. Per una vendita
usa `sell`. Per la configurazione e il recupero consulta la [guida](execution.md).
Se manca la conferma di un ordine reale, non ripetere l'invio.

## Due strategie in simulazione (0.10)

Copia `etc/runners.example.toml` in `etc/runners.toml` solo se il file non
esiste già. Verifica le strategie con `./bin/ro-cano check --all` e riavvia
i servizi come indicato nella [guida](runners.md). Ogni strategia ha un
portafoglio simulato indipendente. `./bin/ro-cano pause my_first_algo`
sospende solo quella strategia. Controlla entrambe con `./bin/ro-cano status`.
