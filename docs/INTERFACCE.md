# SHM-Sync — Contratti tra i moduli (interfacce)

Questo documento è la "legge" del sistema: ogni modulo deve rispettarlo, così i moduli
costruiti in momenti diversi si incastrano senza modifiche.
Versione 1 — 23/10/2026 — **valori di prova**, da confermare con le misure reali.
Versione 2 — 29/10/2026 — aggiunti i comandi verso i nodi (contratto D, tipo 5 e bit 4 nel contratto A,
argomenti `shm/comandi` e `shm/esiti` nel contratto B); C = database InfluxDB (fase 3), E = LLM (fase 5).
Versione 3 — 02/11/2026 — contratto C scritto (EMQX → InfluxDB attraverso HTTP); contratto F, il gemello digitale.
Versione 4 — 12/11/2026 — i comandi li mandano le regole fisse del rinforzo automatico e l'ingegnere, non l'LLM
(contratti D ed E); argomento `shm/virtuale/comandi` per l'edificio C.
Versione 4 — 06/11/2026 — contratto G, il classificatore del tipo di vibrazione (C4); tabella `classificazioni` (C.6);
`tipo_vibrazione` nel riassunto per l'LLM (E.2); `ultimo_evento.tipo_provvisorio` nel gemello (F.2).
Versione 5 — 12/11/2026 — il classificatore ha **un solo modello** e classifica una volta sola, a fine evento (G.1): tolti il tipo
provvisorio, `ultimo_evento.tipo_provvisorio` (F.2), `provvisorio` nella tabella `classificazioni` (C.6) e in `tipo_vibrazione` (E.2);
la spiegazione dell'LLM per l'evento comune parte a evento finito (E.1).
Versione 6 — 12/11/2026 — **LLM tolto**: il contratto E diventa "Avvisi su Telegram" (frasi fisse; per una vibrazione comune
Telegram parla solo per un terremoto confermato o un segno di danno).
Versione 7 — 29/11/2026 — il rilevatore di anomalie (la seconda AI, `python/anomalie.py`): tabella `anomalie` (C.7), parti
`anomalia` e `dopo_terremoto` del gemello (F.2), comando `/anomalie` (E.1). Non cambia il voto e non manda allarmi.
Versione 7.1 — 29/11/2026 — il rilevatore manda **da solo una segnalazione** su Telegram (E.1), con 3 regole; nel giudizio
`verso` (F.2); nella memoria del gemello `segnalazione` (F.2); in `[anomalie]` `avvisa`, `di_fila`, `pausa_avvisi_min`.

```
[1 Nodo] --A: pacchetto LoRa--> [2 Gateway] --B: MQTT/JSON--> [EMQX] --C--> [InfluxDB] --> [Grafana]
   ^                                |                           |
   +------ D: comando LoRa ---------+<-- D: shm/comandi --------+<-- [Python: analisi, classificatore] --E--> [Telegram]
```

---

## Contratto A — Nodo → Gateway (radio LoRa)

### A.1 Impostazioni radio (uguali su tutti i moduli E220)

| Parametro | Valore |
|---|---|
| Frequenza | canale 18 = 868,125 MHz |
| Potenza | 13 dBm (20 mW) |
| Velocità radio | 2,4 kbps |
| Seriale modulo | 9600 baud, 8N1 |
| Indirizzo / modo | 0x0000, trasmissione trasparente |
| Byte RSSI | attivo (il gateway riceve 1 byte in più con la potenza del segnale) |

### A.2 Quando il nodo trasmette

Il nodo analizza **ogni 5 secondi** (finestra), ma trasmette solo così:

| Tipo | Codice | Quando | Valori contenuti |
|---|---|---|---|
| periodico | 1 | ogni 10 minuti (con `MODO_PROVA`: ogni minuto); subito all'accensione | aggregato dall'ultimo messaggio |
| inizio evento | 2 | la finestra supera la soglia | valori della finestra che ha fatto scattare l'evento |
| aggiornamento | 3 | max 1 al minuto mentre l'evento continua | aggregato dall'ultimo messaggio (circa l'ultimo minuto) |
| fine evento | 4 | 30 s consecutivi sotto soglia | aggregato dell'intero evento + durata |
| risposta a comando | 5 | subito dopo aver ricevuto un comando (contratto D) | valori dell'ultima finestra; byte 26-27 = numero e codice del comando |

- **Sorveglianza rinforzata** (comando del contratto D): soglia × 0,6; periodico ogni minuto (prova: 40 s);
  aggiornamento ogni 40 s. Finisce da sola dopo i minuti indicati.
- **Soglia di evento (provvisoria):** RMS della finestra > 3 × rumore di fondo (media mobile
  dell'ultima ora), e comunque > 0,02 m/s².
- **Aggregato:** RMS = media · picco = massimo · frequenza = media delle finestre valide togliendo la più
  alta e la più bassa (la mediana richiederebbe troppa memoria sulla UNO) · bande = media ·
  % sopra soglia = media · roll/pitch = ultima finestra (cambiano lentissimamente) · temperatura = ultima
  lettura della sonda (una ogni 30 s).
- **Frequenza affidabile** solo se RMS della finestra > 2 × rumore di fondo (la struttura si muove davvero).
- **Bande** (asse X, filtri digitali di 2° ordine sulle letture a 100 al secondo): bordi "morbidi", le bande
  si sovrappongono un po'.
- **Regola dell'1%** controllata dal nodo con un "salvadanaio": 1 ms di trasmissione ogni 100 ms di tempo,
  massimo 36 s; ogni messaggio costa 300 ms; se non basta, il messaggio aspetta.
- **Attesa casuale:** prima di trasmettere il nodo aspetta un tempo casuale tra 0 e 2 s
  (evita che due nodi parlino insieme) e lo scrive nel byte 29.
- **Regola europea:** con questa politica un nodo trasmette ~0,07% del tempo (limite 1%).

### A.3 Formato del messaggio: 32 byte

- I numeri da 2 byte si scrivono **prima il byte alto, poi il basso**:
  valore = alto × 256 + basso.
- "con segno" = può essere negativo (complemento a due, da −32.768 a +32.767).

| Byte | Campo | Tipo | Conversione |
|---|---|---|---|
| 0 | versione | 1 byte | = 1 |
| 1 | tipo messaggio | 1 byte | 1 periodico · 2 inizio evento · 3 aggiornamento · 4 fine evento · 5 risposta a comando |
| 2 | id nodo | 1 byte | 1 = A, 2 = B, ... |
| 3-4 | numero progressivo | 2 byte | 0-65535, poi riparte da 0 |
| 5-6 | RMS vibrazione | 2 byte | ÷ 1000 → m/s² |
| 7-8 | picco | 2 byte | ÷ 1000 → m/s² |
| 9-10 | frequenza dominante | 2 byte | ÷ 100 → Hz |
| 11-12 | roll | 2 byte con segno | ÷ 100 → gradi |
| 13-14 | pitch | 2 byte con segno | ÷ 100 → gradi |
| 15-16 | temperatura | 2 byte con segno | ÷ 100 → °C |
| 17-18 | banda lenta 0,5-3 Hz | 2 byte | ÷ 1000 → m/s² (RMS nella banda) |
| 19-20 | banda media 3-10 Hz | 2 byte | ÷ 1000 → m/s² |
| 21-22 | banda veloce 10-25 Hz | 2 byte | ÷ 1000 → m/s² |
| 23-24 | banda molto veloce 25-50 Hz | 2 byte | ÷ 1000 → m/s² |
| 25 | tempo sopra soglia | 1 byte | 0-100 % |
| 26-27 | durata evento | 2 byte | secondi (solo tipo 4, altrimenti 0). **Tipo 5:** byte 26 = numero del comando, byte 27 = codice del comando |
| 28 | segnali di stato | 1 byte (bit) | vedi A.4 |
| 29 | attesa casuale | 1 byte | ÷ 10 → secondi |
| 30-31 | CRC-16 | 2 byte | CRC-16/CCITT-FALSE sui byte 0-29 |

### A.4 Segnali di stato (byte 28)

| Bit | Significato se = 1 |
|---|---|
| 0 | frequenza non affidabile (struttura ferma, vibrazione troppo debole) |
| 1 | errore del sensore di vibrazione |
| 2 | temperatura non valida (sonda assente o guasta) |
| 3 | evento in corso |
| 4 | sorveglianza rinforzata attiva |
| 5-7 | riservati (= 0) |

### A.5 Codice di controllo (CRC-16/CCITT-FALSE)
Polinomio 0x1021, valore iniziale 0xFFFF, calcolato sui byte 0-29.
Il gateway ricalcola il CRC: se non coincide con i byte 30-31, il messaggio è rovinato e
viene **scartato** (e contato).

---

## Contratto B — Gateway → Cloud (MQTT)

### B.1 Broker
- **EMQX Serverless** (cloud, gratuito; dal 29/10/2026 al posto di HiveMQ Cloud, che ha chiuso il piano gratuito),
  indirizzo `xxxxxxxx.ala.eu-central-1.emqxsl.com`, porta **8883**, collegamento cifrato (TLS), utente e password.
- Utenti: `shm-gateway` (pubblica, usato dalla R4) e `shm-python` (si iscrive a `shm/#`, usato dai programmi Python).
- Per le prime prove è ammesso il broker pubblico di prova `broker.hivemq.com` (porta 1883).

### B.2 Argomenti (topic)

| Topic | Chi pubblica | Contenuto | QoS | Retained |
|---|---|---|---|---|
| `shm/nodi/<id>/misure` | gateway | un messaggio per ogni pacchetto valido | 1 | no |
| `shm/gateway/stato` | gateway | stato ogni 60 s; "offline" automatico (testamento MQTT) se il gateway cade | 1 | sì |
| `shm/comandi/<id>` | `gemello.py` (rinforzo automatico e comandi dell'ingegnere da Telegram) o a mano dall'MQTT Client | un comando per il nodo `<id>` (contratto D) | 1 | no |
| `shm/virtuale/comandi/<id>` | `gemello.py` | un comando per il nodo virtuale (edificio C), eseguito da `nodo_virtuale.py` | 1 | no |
| `shm/esiti/<id>` | gateway | com'è andato ogni comando (contratto D) | 1 | no |

### B.3 Formato di `shm/nodi/<id>/misure` (JSON)

```json
{
  "v": 1,
  "tipo": "inizio_evento",
  "nodo": 1,
  "seq": 57,
  "ts_evento": "2026-10-23T15:42:08.4Z",
  "ts_ricezione": "2026-10-23T15:42:10.0Z",
  "rms": 0.215,
  "picco": 1.340,
  "freq": 5.71,
  "roll": 1.80,
  "pitch": 0.60,
  "temp": 21.40,
  "bande": { "lenta": 0.012, "media": 0.095, "veloce": 0.180, "molto_veloce": 0.008 },
  "sopra_soglia_pct": 25,
  "durata_s": 0,
  "stato": { "freq_non_affidabile": false, "errore_sensore": false, "temp_non_valida": false, "evento_in_corso": true },
  "rssi_dbm": -72,
  "persi": 0,
  "simulato": false
}
```

- `tipo`: `periodico` · `inizio_evento` · `aggiornamento` · `fine_evento` · `risposta_comando`.
- `stato.rinforzato` (dal 29/10): `true` se il nodo è in sorveglianza rinforzata (bit 4).
- Solo per `risposta_comando`: `"durata_s":0` e in più `"comando": {"numero": 3, "cmd": "rinforzato"}`.
- `ts_evento` = ricezione − attesa casuale − tempo in aria (~0,3 s), in ora UTC.
- `freq` = `null` se il bit 0 di stato è 1; `temp` = `null` se il bit 2 è 1.
- `persi` = pacchetti mancanti tra questo e il precedente dello stesso nodo (dal numero progressivo).
- `simulato` = `true` se la misura viene da un edificio virtuale di Python (`nodo_virtuale.py`, `scenari.py`);
  il gateway scrive sempre `false` (dal 16/11 non ha piu' il simulatore).

### B.4 Formato di `shm/gateway/stato` (JSON)

```json
{ "online": true, "ora": "2026-10-23T15:43:00Z", "uptime_s": 3600, "wifi_rssi_dbm": -58,
  "pacchetti_ricevuti": 120, "pacchetti_scartati": 2, "in_coda": 0, "comandi_in_attesa": 0 }
```
Testamento (pubblicato dal broker se il gateway si disconnette): `{ "online": false }`.

### B.5 Senza Internet (F15)
Il gateway conserva in memoria fino a 100 messaggi e li pubblica appena la connessione torna,
nell'ordine di arrivo.

---

## Contratto C — EMQX → Database InfluxDB (02/11/2026)

### C.1 Il percorso
EMQX Serverless **non ha** il collegamento diretto a InfluxDB (offre solo HTTP Server e Kafka). Si usa il
collegamento **HTTP Server**: per ogni messaggio una regola SQL prepara i numeri e un'azione li manda in una
richiesta `POST` all'indirizzo di scrittura di InfluxDB (API v2, compatibile con InfluxDB Cloud Serverless):

- connettore: URL `https://<indirizzo di InfluxDB>` (per esempio `https://eu-central-1-1.aws.cloud2.influxdata.com`),
  intestazione `Authorization: Token <chiave di sola scrittura>`;
- azione: metodo `POST`, percorso `/api/v2/write?bucket=shm&precision=ms`, corpo in **line protocol**
  (una riga: `tabella,etichette campi ora`). InfluxDB risponde 204 se ha salvato.
- Regole e corpi esatti: `cloud/regole_emqx.txt` (guida, K30).

### C.2 Tabella `misure` (da `shm/nodi/+/misure`, regola 1)
| Tipo | Nome | Da | Note |
|---|---|---|---|
| etichetta | `nodo` | `nodo` | "1", "2" |
| etichetta | `tipo` | `tipo` | periodico, inizio_evento, aggiornamento, fine_evento, risposta_comando |
| etichetta | `simulato` | `simulato` | "true" / "false" |
| campo | `seq`, `rms`, `picco`, `roll`, `pitch` | stessi nomi | numeri |
| campo | `freq` | `freq` | **assente** se `stato.freq_non_affidabile` |
| campo | `temp` | `temp` | **assente** se `stato.temp_non_valida` |
| campo | `banda_lenta`, `banda_media`, `banda_veloce`, `banda_molto_veloce` | `bande.*` | numeri |
| campo | `sopra_soglia_pct`, `durata_s`, `rssi_dbm`, `persi` | stessi nomi | numeri |
| campo | `rinforzato`, `errore_sensore`, `evento_in_corso` | `stato.*` | vero/falso |
| ora | — | `ts_evento` | in millisecondi |

Tutti i numeri sono salvati come numeri con la virgola (nessun suffisso `i`), così un valore intero e uno con
la virgola dello stesso campo non vanno in conflitto. I campi `null` non si possono scrivere in line protocol:
per questo `freq` e `temp` mancano quando non sono validi (la regola li toglie guardando i bit di stato).

### C.3 Tabella `gateway` (da `shm/gateway/stato`, regola 2: dal 04/11 acceso e sparito stanno in una regola sola)
- gateway acceso: `online=true` + `uptime_s`, `wifi_rssi_dbm`, `pacchetti_ricevuti`, `pacchetti_scartati`,
  `in_coda`, `comandi_in_attesa` (fino al 16/11 anche `simulazione`);
- testamento (gateway sparito): solo `online=false`.
L'ora è quella di arrivo a InfluxDB (il messaggio di stato non ha l'ora dell'evento).

### C.4 Tabella `esiti` (da `shm/esiti/+`, regola 4)
etichette `nodo`, `cmd`, `esito`; campi `minuti`, `numero`, `tentativi` (numeri) e `id` (testo). Ora di arrivo.

### C.5 Tabella `eventi` (C5, 04/11)
I risultati dell'analisi in Python. Python pubblica la riga su `shm/analisi/registra` e la regola 5 di EMQX la scrive,
così **solo EMQX scrive** nel database e Python usa la chiave di sola lettura. Una sola regola per tutte le tabelle di
Python, perché il piano gratuito ne ammette al massimo 4.
Etichetta `dati`; campi `tipo` (`comune`, `locale`, `non_confrontabile`), `edifici` (`"A,B"`), `ingv` (`in_attesa`,
`nessun_terremoto`, `terremoto`, `non_risponde`, `non_chiesto`), `luogo` (testo), `magnitudo`, `distanza_km` (numeri, 0 se non c'è
un terremoto: ci sono sempre, altrimenti Grafana darebbe errore). L'ora è quella dell'inizio dell'evento: la risposta dell'INGV riscrive la stessa riga.
Il classificatore (C4) **non** scrive qui: ha la sua tabella (C.6), perché l'ora di questa riga è quella del gruppo di edifici
e il tipo di vibrazione è di ogni edificio.

### C.6 Tabella `classificazioni` (C4, 06/11)
Il tipo di vibrazione di ogni evento, dal classificatore (contratto G). Stessa strada di C.5: Python pubblica la riga su
`shm/analisi/registra` e la **regola 5 già esistente** la scrive così com'è: **niente da cambiare in EMQX**.
```
classificazioni,edificio=A,dati=veri tipo="lavori",probabile="lavori",sicurezza=0.87,durata_s=60.0 1794323405200
```
Etichette `edificio`, `dati`; campi `tipo` (un'etichetta di G.1 oppure `non_riconosciuto`), `probabile` (l'etichetta più votata,
anche quando la sicurezza è bassa), `sicurezza` (0-1), `durata_s`.
**Una riga per evento**, scritta a fine evento. L'ora è quella dell'**inizio dell'evento** (`ultimo_evento.inizio`).
Dal 12/11/2026 il campo `provvisorio` non c'è più (G.1: un solo modello). Le righe scritte prima lo hanno ancora: per quelle valgono
solo le righe con `provvisorio = false` (quelle con `true` sono state riscritte a fine evento, stessa ora ed etichette).
Il cruscotto Grafana non usava questo campo. Per un pannello Grafana (proposta, non ancora nel cruscotto):
`SELECT time, edificio, tipo, sicurezza, durata_s FROM classificazioni WHERE dati = 'veri' ORDER BY time DESC LIMIT 20`.

### C.7 Tabella `anomalie` (29/11, il rilevatore di anomalie)
Il giudizio del rilevatore (`anomalie.py`) su ogni messaggio `periodico`. Stessa strada di C.5 e C.6: Python pubblica la riga su
`shm/analisi/registra` e la **regola 5 già esistente** la scrive: **niente da cambiare in EMQX**.
```
anomalie,edificio=C,dati=simulati stranezza=78,strana=true,valore="la frequenza" 1795946400000
```
Etichette `edificio`, `dati`; campi `stranezza` (0-100), `strana` (vero/falso: sotto la soglia calcolata per circa l'1% di falsi
allarmi), `valore` (il valore più lontano dal solito, a parole). L'ora è quella della **misura** (`ts_evento`), così il
rilevatore ritrova le misure già giudicate strane e non le usa per imparare. Il cruscotto ha due pannelli (stranezza nel tempo,
misure strane). Il rilevatore **legge** dal database (chiave di sola lettura): `misure` (solo `periodico`, senza `errore_sensore`
e `rinforzato`), `gemelli` (per usare solo i momenti con voto `sano`), `riparazioni` (dopo una riparazione riparte da zero),
`anomalie` (le strane dell'ultimo giorno). Il "normale" imparato va in `python/anomalie.joblib` (mai su GitHub).

## Contratto D — Comandi verso i nodi (29/10/2026)

**Chi manda i comandi (dal 12/11/2026):** le regole fisse di `python/rinforzo.py` (rinforzo automatico dopo un possibile
danno o alla fine di una vibrazione comune, `id` che inizia con `auto-`) e l'ingegnere da Telegram (`/rinforza A 10`,
`/normale A`, `/misura A`, `id` che inizia con `ing-`). Per l'edificio virtuale C il comando va su
`shm/virtuale/comandi/<id>` (lo esegue `nodo_virtuale.py`, che risponde su `shm/esiti/<id>` come il gateway): su
`shm/comandi/` il gateway lo terrebbe in attesa per un nodo radio che non esiste.

### D.1 Il comando in MQTT: `shm/comandi/<id>` (QoS 1, non retained)
```json
{ "cmd": "rinforzato", "minuti": 10, "id": "c42" }
```
- `cmd`: `normale` (torna al modo normale) · `rinforzato` (sorveglianza rinforzata, `minuti` obbligatorio,
  da 1 a 30) · `stato` (il nodo risponde subito con le sue misure).
- `id`: facoltativo, fino a 16 caratteri (lettere, numeri, `-`, `_`, `.`): torna uguale negli esiti, serve a chi
  manda il comando per riconoscerli.
- Il gateway accetta solo questi comandi (il JSON lo legge da solo, senza librerie). Un solo comando in attesa
  per nodo: un comando nuovo sostituisce il vecchio.

### D.2 Gli esiti: `shm/esiti/<id>` (QoS 1, non retained)
```json
{ "id": "c42", "nodo": 1, "cmd": "rinforzato", "minuti": 10, "numero": 3, "esito": "consegnato",
  "tentativi": 1, "ora": "2026-10-29T11:40:12.3Z" }
```
`esito`: `in_attesa` (accettato, aspetta il prossimo messaggio del nodo) · `inviato` (trasmesso via radio,
aspetta la conferma) · `consegnato` (il nodo ha confermato) · `scaduto` (3 tentativi senza conferma, o
15 minuti) · `rifiutato` (fuori lista, con `"motivo"`) · `sostituito` (arrivato un comando più nuovo).

### D.3 Il comando via radio: 8 byte, dal gateway al nodo
| Byte | Campo | Valore |
|---|---|---|
| 0 | versione | 1 |
| 1 | marcatore | 0xC0 ("questo è un comando") |
| 2 | nodo destinatario | 1-8 (gli altri nodi lo ignorano) |
| 3 | codice | 1 normale · 2 rinforzato · 3 stato |
| 4 | minuti | 1-30 per "rinforzato", altrimenti 0 |
| 5 | numero del comando | 0-255, assegnato dal gateway |
| 6-7 | CRC-16/CCITT-FALSE | sui byte 0-5, come nel contratto A |

Il modulo del nodo aggiunge 1 byte RSSI (come per il gateway).

### D.4 Quando si trasmette (la "classe A" di LoRaWAN fatta a mano)
1. Il nodo, dopo **ogni** invio, resta in ascolto per **2 s**.
2. Il gateway, se ha un comando per quel nodo, aspetta **100 ms** dalla fine del messaggio e lo trasmette.
3. Il nodo esegue il comando (se ha lo stesso numero di quello di prima non lo ripete) e risponde con un
   messaggio di **tipo 5**, dopo la solita attesa casuale; il gateway pubblica `consegnato`.
4. Senza conferma il gateway riprova al messaggio successivo del nodo, al massimo **3 volte**, entro **15 minuti**.
- La sorveglianza rinforzata ha sempre una durata: se il comando "normale" si perdesse, il nodo torna normale da solo.

## Contratto E — Analisi → Avvisi su Telegram (12/11/2026; prima: l'LLM, tolto)

Fino al 12/11/2026 qui c'era l'LLM (OpenAI) che spiegava gli avvisi a parole. **Tolto il 12/11/2026** (decisione di Mattia e
Francesco): non era richiesto dal prof e le spiegazioni si fanno meglio con frasi fisse. `llm.py` e la sezione `[llm]` delle
impostazioni non ci sono più.

### E.1 Quando Telegram parla
Principio: **una vibrazione, da sola, non è un problema; il problema è il danno.**
| Cosa succede | Su Telegram |
|---|---|
| Voto cambiato (dal 02/12 il voto parla **solo del danno**: frequenza e inclinazione, 3 misure di fila) | sì, **subito** (dal 02/12 niente più attesa `attesa_voto_s`): "ATTENZIONE", "ALLARME" o "Di nuovo SANO", con "Cosa vuol dire" e "Cosa controllare" (E.2). **Ma** un "attenzione" che viene **solo dalla frequenza**, mentre c'è un rinforzo automatico in corso per quell'edificio, aspetta il verdetto (`rinforzo.aspetta_il_verdetto`); quello dell'inclinazione parte subito (02/12) |
| Voto **allarme** | sì, subito, sempre (anche con il gateway spento) |
| **Problema tecnico** (02/12): nodo muto, sensore in errore (3 messaggi di fila), troppi messaggi persi (`persi_attenzione` in 24 h) | sì: "⚙️ Problema tecnico · <edificio>" con cosa controllare e «Non è un segno di danno»; "✅ Problema tecnico risolto" quando passa (`avvisi.testo_tecnico`). Nodo muto e sensore rendono il voto `sconosciuto`, non giallo; i messaggi persi non cambiano il voto |
| Gateway spento / acceso | un messaggio solo per tutti: "⚙️ Problema tecnico · Gateway SPENTO" / "✅ … Gateway di nuovo acceso"; i nodi muti si dicono al ritorno del gateway. Conta solo per gli edifici veri: quelli virtuali (sensore "simulato") non passano dal gateway |
| Un colpo forte su un edificio (picco alto) | **no** (dal 02/12): non è un danno; resta nel database e in Grafana. Se ha fatto danni lo dicono frequenza e inclinazione |
| Il rilevatore di anomalie (29/11): `[anomalie] di_fila` (demo 3) misure «sto bene» strane **di fila** | sì: "Segnalazione" (da quanto, il valore più lontano e se è sotto o sopra il solito, il voto che resta); **non è un allarme**; al massimo una ogni `pausa_avvisi_min` (60) minuti per edificio, poi "Ancora insolito" se resta; "Tornato normale" dopo altrettante normali di fila; `avvisa = 0` la spegne |
| Vibrazione locale (un solo edificio) | no (solo database) |
| Vibrazione comune, l'INGV **conferma un terremoto** | sì: "TERREMOTO · sentito da …", poi "Rinforzo dopo il terremoto" con il tipo, poi il verdetto |
| Vibrazione comune **senza terremoto** (camion, traffico, lavori, "non riconosciuto"), o INGV muto | no: il rinforzo parte lo stesso, **in silenzio** |
| Verdetto dopo una vibrazione comune | solo se c'è stato un terremoto o un edificio ha un **segno di danno** (`rinforzo.verdetto_da_mandare`) |
| Possibile danno (regola 1): inizio del rinforzo | **no** (dal 13/11: niente più "Rinforzo automatico") |
| Verdetto dopo un possibile danno (regola 1, solo frequenza dal 02/12) | solo se c'è un danno **non ancora detto**: diventa "ATTENZIONE … Confermata dopo N minuti di misure più fitte"; un allarme già partito non si ripete; rientrato = silenzio. Il rinforzo a mano (`/rinforza`) non ha verdetto |
| `/riparato A si` finito | sì: "Nuova normalità", con il confronto con la fotografia di prima |

Comandi del bot (13/11; `/anomalie` dal 29/11: cosa dice il rilevatore, in ogni momento): `/edifici` (una riga per edificio: voto, motivo corto, "in rinforzo", "in taratura", "nodo muto"), `/stato`, `/ultimi`,
`/rinforza`, `/normale`, `/misura`, `/riparato A` (chiede conferma) e `/riparato A si`: l'edificio va **in taratura** (voto `sconosciuto`,
motivo "in taratura dalle …"; su Telegram passano solo i problemi tecnici), e quando arrivano `[salute] misure_minime` periodici dopo il comando `gemello.py` rifa' la
fotografia di quell'edificio solo con quelli (`normalita.json`: la vecchia resta in `precedente`), scrive una riga `riparazioni` nel database
(campi `misure`, `pitch_prima`, `pitch_dopo`, `roll_prima`, `roll_dopo`) e manda "Nuova normalità". Niente misure fitte durante la taratura.

Il classificatore (contratto G) **non decide gli avvisi**: dà il tipo per il database, `/stato` e `/ultimi`. Se sbaglia (chiama
"camion" una cosa grave), il verdetto dopo le misure fitte avvisa lo stesso.

### E.2 Le frasi fisse (`avvisi.py`, `SPIEGAZIONI`)
Per ogni motivo del voto: la parola che lo riconosce, "cosa vuol dire", "cosa controllare". Vince la prima parola trovata.
| Parola | Cosa vuol dire | Cosa controllare |
|---|---|---|
| frequenza | la struttura è diventata più «morbida» | viti, giunti e appoggi; crepe nuove |
| inclinazione | l'edificio si è piegato rispetto alla sua posizione normale | fondazioni e appoggi; il nodo non urtato |
| nodo tace | non sappiamo più com'è l'edificio | alimentazione, cavi e radio del nodo |
| sensore | il sensore non misura bene | cavi del sensore; riavviare il nodo |
| messaggi persi | la radio perde messaggi | distanza e antenna tra nodo e gateway |
| gateway spento | non arriva nessun dato | alimentazione e Wi-Fi del gateway |

Le frasi compaiono solo per `attenzione` e `allarme`; un motivo che non è in tabella non aggiunge righe. Dal 02/12 i problemi tecnici hanno
le loro frasi in `avvisi.PROBLEMI` (muto, sensore, persi: cosa è successo, cosa vuol dire risolto, cosa controllare); la riga "scossa forte" è tolta.

## Contratto F — Il gemello digitale di ogni edificio (02/11/2026)

### F.1 Dove sta e chi lo scrive
| Topic | Chi pubblica | Contenuto | QoS | Retained |
|---|---|---|---|---|
| `shm/gemelli/<edificio>` (`A`, `B`) | Python (utente `shm-python`, K41) | lo stato completo dell'edificio, a ogni misura | 1 | **sì** |
| `shm/analisi/stato` | Python | `{"online":true,"ora":"…"}`; testamento `{"online":false}` | 1 | sì |
| `shm/analisi/registra` | Python | `{"riga":"…"}`: una riga già pronta nel formato di InfluxDB, che la regola 5 scrive così com'è (04/11) | 1 | no |

Edificio A = nodo 1 (DHT22), edificio B = nodo 2 (sonda DS18B20), edificio C = nodo 3, virtuale (`python/nodo_virtuale.py`: messaggi `periodico`, `inizio_evento` e `fine_evento` nel formato B.3, con `simulato: true`; dalla sua finestra si cambiano frequenza, inclinazione, temperatura, eventi e guasti; dal 12/11 riceve anche i comandi, su `shm/virtuale/comandi/3`). Il gemello è **conservato** dal broker
(nel cloud): chi si collega lo riceve subito. La sua storia va in InfluxDB, tabella `gemelli` (via `shm/analisi/registra` e regola 5: etichette `edificio`, `dati`; campi `salute`,
`modo` (testo), `nodo_online`, `evento_in_corso` (vero/falso)). Dal 12/11 la riga si scrive **solo quando uno di questi quattro
campi cambia**, e comunque ogni 10 minuti (`STORIA_ALMENO_OGNI_S` in `gemello.py`), non più a ogni novità del gemello: il
cruscotto legge solo l'ultima riga, e così "Aggiornato" dice ancora se `gemello.py` è acceso (al massimo 10 minuti di ritardo).
All'avvio il programma riprende i gemelli conservati nel broker, così non ripartono da zero.

### F.2 Formato (JSON)
```json
{
  "v": 1,
  "edificio": "A",
  "nome": "Telaio A",
  "nodo": 1,
  "posizione": { "lat": 44.6297, "lon": 10.9483 },
  "sensore_temperatura": "DHT22",
  "dati": "simulati",
  "aggiornato": "2026-11-02T10:00:05Z",
  "collegamento": { "nodo_online": true, "ultimo_messaggio": "2026-11-02T10:00:04.1Z", "rssi_dbm": -42,
                    "persi_24h": 0, "sensore_ok": true, "gateway_online": true },
  "adesso": { "rms": 0.004, "picco": 0.012, "freq": 5.27, "temp": 21.4, "roll": 0.5, "pitch": -0.3,
              "modo": "normale", "evento_in_corso": false },
  "salute": { "stato": "attenzione", "freq_normale": 6.08, "scostamento_freq_pct": -0.6,
              "variazione_incl_gradi": { "roll": 0.18, "pitch": -0.01 },
              "fotografia": "2026-11-03T18:00:00Z",
              "livelli": { "frequenza": "sano", "inclinazione": "attenzione" },
              "motivo": "inclinazione spostata di 0.42 gradi dal normale (oltre 0.3 per 3 misure di fila)" },
  "ultimo_evento": { "inizio": "2026-11-02T09:41:12.0Z", "durata_s": 36, "tipo": "lavori", "sicurezza": 0.87,
                     "altri_edifici": ["B"], "ingv": null },
  "ultimo_comando": { "cmd": "rinforzato", "minuti": 10, "esito": "consegnato", "id": "prova1", "ora": "2026-11-02T09:41:40Z" },
  "memoria": { "fotografia": "2026-11-03T18:00:00Z", "scost_freq": [-0.4, -0.6, -0.6], "spost_incl": [0.18, 0.17, 0.18],
               "livelli": { "frequenza": "sano", "inclinazione": "attenzione" },
               "voto_comunicato": "attenzione", "nodo_comunicato": "ok" }
}
```
- `nome`, `posizione`, `sensore_temperatura`: dalle impostazioni (`impostazioni.ini`); la posizione serve per chiedere
  all'INGV i terremoti vicini.
- `dati`: `simulati`, `veri` o `misti` (impostazione `[dati] quali`): con `simulati` o `veri` i gemelli degli edifici virtuali di Python e dei nodi veri non si mescolano; `misti` (03/11) li usa tutti insieme (dal 16/11: nodi veri A e B + edificio virtuale C; il gateway non ha piu' nodi finti).
- `collegamento.sensore_ok`: `false` se gli ultimi 3 messaggi di fila avevano il bit "errore sensore", di nuovo `true` dopo 3 senza (02/12; prima bastava l'ultimo).
- `collegamento.persi_24h`: dal database, aggiornato ogni 10 minuti (`null` finché non arriva).
- `collegamento.nodo_online`: `false` se il nodo tace da più di 2,5 periodi (`[dati] periodico_s`). Dal 02/12 il silenzio si conta al massimo dall'avvio di `gemello.py`: subito dopo un riavvio un ultimo messaggio vecchio non rende muto il nodo.
- `adesso.freq` / `adesso.temp`: l'ultimo valore valido (`null` se non ce n'è ancora uno).
- `salute` (C3, `normalita.py`, 03/11): il voto rispetto alla **fotografia da sano** (`normalita.json`, fatta con `normalita.py impara`).
  - `stato`: `sano` · `attenzione` · `allarme` · `sconosciuto` (manca la fotografia o non c'e' niente da giudicare).
    Dal 02/12/2026 il voto parla **solo del danno**. Ogni grandezza (frequenza, inclinazione) ha il suo colore, che cambia solo
    quando le ultime `di_fila` (3) misure dicono **tutte** la stessa cosa, in salita e in discesa: **allarme** se tutte oltre
    `freq_allarme_pct` / `incl_allarme_gradi`; **attenzione** se tutte oltre le soglie `*_attenzione_*`; dall'allarme si scende solo con
    3 misure sotto la soglia d'allarme; **sano** con 3 misure sotto la soglia d'attenzione; misure miste = resta com'era
    (`normalita.Salute.nuovo_livello`). Lo `stato` è il colore più grave. **sconosciuto** anche quando non si può giudicare per un
    **problema tecnico**: nodo muto, sensore in errore (3 messaggi di fila), gateway spento (solo edifici veri); il motivo ricorda
    l'ultimo voto dalle misure. Tolti il 02/12: "una sola misura oltre la soglia" dà attenzione, la scossa forte (`picco_attenzione`,
    `ore_dopo_scossa`) e i guasti come attenzione. Numeri in `impostazioni.ini`, sezione `[salute]`.
  - `livelli` (02/12): il colore di ogni grandezza, `{"frequenza": …, "inclinazione": …}`; `null` in taratura o senza fotografia.
  - `freq_normale`: la frequenza attesa dall'edificio sano **alla temperatura attuale** (retta di Huber della fotografia); `scostamento_freq_pct`:
    l'ultima frequenza valida rispetto a quella attesa, in %.
  - `variazione_incl_gradi`: roll e pitch meno quelli della fotografia (`null` se l'inclinazione non e' giudicata).
  - `tendenze`: tolto il 24/11/2026 con la tendenza (decisione di Mattia: sui banchi non si vede mai, gli allarmi li danno le soglie).
    Un gemello conservato da un programma piu' vecchio puo' ancora averlo: si ignora.
  - `fotografia`: quando e' stata fatta (`null` = manca); `motivo`: tutti i motivi in italiano, separati da `;`, piu' tra parentesi
    quello che non e' stato giudicato.
- `ultimo_evento.tipo`, `.sicurezza` (C4, contratto G): l'etichetta del classificatore (o `non_riconosciuto`) e la sua
  sicurezza da 0 a 1, decise **al `fine_evento`**: durante l'evento sono `null`. Dal 12/11/2026 non c'è più `tipo_provvisorio`;
  un gemello conservato da un programma più vecchio è accettato e il campo viene tolto alla ripresa.
  Tutti `null` se manca `classificatore.joblib`; `altri_edifici`: gli edifici con un evento entro ±5,5 s (C5; fino al 24/11 erano ±3 s); `ingv`: `null` (non chiesto o nessuna risposta),
  oppure `{"terremoto": true/false, "magnitudo": …, "distanza_km": …, "luogo": …, "ora": …}` (C5; senza terremoto gli altri campi sono `null`).
- `ultimo_comando`: dall'ultimo esito su `shm/esiti/<nodo>` (contratto D).
- `anomalia` (29/11, `anomalie.py`): l'ultimo giudizio del rilevatore su un `periodico`: `{"pronto": true, "stranezza": 0-100,
  "strana": vero/falso, "valore": "la frequenza", "verso": "sotto"/"sopra", "ora": …, "strane_ultima_ora": n, "misure_ultima_ora": n}`, oppure
  `{"pronto": false, "perche": "solo 91 misure buone (ne servono 100)"}`; `null` se non c'è il rilevatore o nessun giudizio.
  **Non cambia `salute`.**
- `dopo_terremoto` (29/11): dopo un terremoto confermato dall'INGV, passati `[anomalie] minuti_terremoto` minuti:
  `{"ora_evento", "minuti", "prima": [strane, tutte], "dopo": [strane, tutte], "cambiato": vero/falso/null}`.
- `memoria` (05/11): serve solo a `gemello.py`, per non dimenticare niente dopo un riavvio; il cruscotto non la usa. `scost_freq` e `spost_incl`: le ultime misure per il "di fila" (valgono solo se `fotografia` è ancora quella in uso); `livelli` (02/12): il colore di ogni grandezza, per non ripartire da sano dopo un riavvio (fino al 02/12 c'era `ultima_scossa`, ora ignorato); `voto_comunicato` e `nodo_comunicato`: l'ultima cosa detta su Telegram, per non ripeterla (`nodo_comunicato` dal 02/12: `ok`, `muto`, `sensore`, `persi` o `sensore+persi`; il vecchio `acceso` vale `ok`); `taratura_da` (13/11): ora d'inizio di una taratura `/riparato` in corso, null se non c'e' (cosi' continua dopo un riavvio); `segnalazione` (29/11): il conto del rilevatore (`strane_di_fila`, `normali_di_fila`, `strana_dal`, `in_corso`, `ultimo_messaggio`), per non ripetere la segnalazione dopo un riavvio. Un gemello senza questa parte (programma più vecchio) è accettato: voto e nodo si ricavano da `salute.stato` e `collegamento`.
- Se `aggiornato` è vecchio di qualche minuto, il programma è fermo: lo dice anche `shm/analisi/stato`.

## Contratto G — Il classificatore del tipo di vibrazione (06/11/2026)

### G.1 Che cosa risponde
Per ogni evento di ogni edificio: un'etichetta tra **`lavori` · `traffico` · `scossa`** (dal 24/11/2026, decisione di Mattia e
Francesco: `lavori` = martello o trapano, dentro il palazzo o in strada, senza distinguerli; `traffico` = auto e camion che passano;
`scossa` = il terreno che si muove forte, terremoto o camion fortissimo: il terremoto vero lo conferma l'INGV). Fino al 24/11 le
etichette erano sei (`normale`, `traffico`, `camion`, `lavori`, `colpo`, `terremoto`), da raccogliere a mano sui telai/banchi:
ridotte perché sui nostri sensori camion e terremoto si confondono per forza e alla demo bastano pochi casi fatti bene.
`non_riconosciuto` non è un'etichetta da allenare. Insieme all'etichetta c'è una **sicurezza** da 0 a 1 (la parte dei voti degli
alberi andata a quell'etichetta). Sotto `[classificatore] sicurezza_minima` (0,6) la risposta è **`non_riconosciuto`**: il programma
non tira a indovinare. **Un solo modello** (il "completo"), usato **una volta sola, al `fine_evento`**: guarda la prima finestra
(messaggio `inizio_evento`, se non si è perso) e il riassunto dell'evento intero con la durata.
Fino al 12/11/2026 c'era anche un modello **rapido** all'`inizio_evento` (solo la prima finestra di 5 s → tipo provvisorio): tolto
perché era il meno affidabile e due modelli raddoppiavano controlli e spiegazioni. Il tipo arriva quindi a evento finito: su Telegram
nel messaggio "Rinforzo dopo la vibrazione comune" (C8), non nell'avviso "EVENTO COMUNE" che parte prima.

Il tipo è un'informazione in più: **non cambia il voto alla salute** (C3) e non manda comandi. Il terremoto lo conferma l'INGV (C5),
non il classificatore.

### G.2 I numeri che guarda (solo quelli del messaggio del nodo, contratto A)
Per ognuno dei due messaggi (`i_` = `inizio_evento`, `f_` = `fine_evento`): `rms`, `picco`, `cresta` (= picco / RMS),
`sopra_soglia_pct`, `freq_valida` (0/1, dal bit 0 di stato), `quota_lenta`, `quota_media`, `quota_veloce`, `quota_molto_veloce`
(ogni banda divisa per la somma delle 4: l'impronta, che non dipende da quanto forte si colpisce). In più `f_durata_s` e
`f_rms_attivo` (RMS di fine evento senza le 6 finestre di calma che il nodo somma: `f_rms × (n + 6) / n`, con `n = durata / 5,12`).
Un messaggio perso (l'inizio) dà valori mancanti, che il Random Forest sa trattare.
**Non usati, apposta:** frequenza in Hz (è quella del telaio, non della sorgente: il modello imparerebbe "A o B"), temperatura,
roll/pitch, RSSI, numero del nodo, ora del giorno e giorno della settimana (gli esempi si fanno in poche sessioni: imparerebbe la sessione).
Le stesse funzioni (`classificatore.caratteristiche`) servono per addestrare (righe di InfluxDB) e per classificare (JSON di MQTT).

### G.3 I file (cartella `python/`)
| File | Chi lo scrive | Contenuto |
|---|---|---|
| `prove_telai.csv` | `esempi.py segna` durante le prove, o a mano | una riga per prova: `inizio;fine;edifici;etichetta;sessione;note`, ore del computer (o UTC con `Z`), edifici `A`, `B` o `A,B`. **È l'unica fonte delle etichette** |
| `esempi.csv` | `esempi.py raccogli` | un evento per riga: `evento`, `gruppo` (gli edifici scossi insieme, entro 5,5 s, hanno lo stesso), `etichetta`, `sessione`, `prova` (riga di prove_telai.csv), `edificio`, `nodo`, `inizio`, `durata_s`, `aggiornamenti`, `rinforzato`, `simulato`, e i campi grezzi `i_*`/`f_*` (rms, picco, freq, sopra_soglia_pct, durata_s, 4 bande). Separatore `;`. Conserva gli esempi anche dopo i 30 giorni di InfluxDB: **va su GitHub** |
| `classificatore.joblib` | `classificatore.py addestra` | il modello (`modello_completo`; un file vecchio con anche `modello_rapido` si carica lo stesso, il rapido non si usa), l'elenco dei numeri, quando e con quanti esempi, la valutazione. Si carica solo con la stessa versione di scikit-learn (`requirements.txt`). **Caricare solo un file fatto da noi** (joblib esegue il contenuto) |
| `classificatore_riepilogo.txt` | `classificatore.py addestra` | validazione incrociata, matrice di confusione, tabella della sicurezza minima, sessione tenuta da parte, importanze, confronto con altri modelli |

Un evento appartiene a una prova se è **cominciato** tra `inizio` e `fine` (±10 s) ed è di un edificio della riga. `esempi.py raccogli`
usa solo le misure vere (`simulato = false`); `esempi.py raccogli simulati` prende quelle degli edifici virtuali.

**Dal 24/11/2026 gli esempi vengono dall'edificio virtuale C** (scelta A di Mattia): `vibrazioni.py` inventa la vibrazione
(100 letture/s sui 3 assi; lavori = martello 2-5 colpi/s o trapano 25-45 Hz, dentro o in strada, 25-80 s; traffico = auto
4-10 Hz e camion 1,5-5 Hz, 20-60 s; scossa = 0,5-10 Hz forte con 2-5 botte, 6-20 s), la fa passare per un palazzo che risuona a
5,7 Hz e poi fa gli stessi conti del firmware (bande di `analisi.h`, FFT, soglia 3 × rumore, campanello). Il pulsante
"Allenamento" di `nodo_virtuale.py` (con `gemello.py` spento: gli eventi sono datati nel passato) crea 2 sessioni (`virtuale1`
forza 1, `virtuale2` forza 0,85; 15 eventi per tipo ciascuna, forza ±15%) e scrive `prove_telai.csv`. Primo allenamento (24/11):
84 esempi (lavori 24, traffico 30, scossa 30), accuratezza bilanciata 100% in validazione incrociata, 98% con una sessione
tenuta da parte; le 3 scosse vere del 18/11 (nodi 1 e 2) tutte "scossa" (83-99%). Sono vibrazioni simulate: all'orale si dice.
La scossa si prova anche dal vivo sui nodi veri A e B. Limite noto: i piccoli urti veri (colpetti, monete) vengono detti "lavori".
`prove_telai.csv`, `esempi.csv` e `classificatore_riepilogo.txt` vanno su GitHub (dati simulati, segnati come tali); il modello no.

### G.4 Proposta (NON in vigore): numeri in più dal nodo
Nei messaggi `inizio_evento` e `aggiornamento` i byte 26-27 (durata) valgono
sempre 0 e si potrebbero usare **senza allungare il pacchetto**: byte 26 = numero di colpi (salite sopra la soglia) nella finestra,
byte 27 = quota verticale (asse Z) dell'RMS in %. Da decidere dopo aver visto la matrice di confusione con gli esempi veri.
