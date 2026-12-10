# Rifare SHM-Sync da zero

Questa guida rimette in piedi tutto il sistema partendo da niente: hardware, cloud e programmi. Segui i passi in ordine: ognuno usa qualcosa del passo prima.

**Tempo:** circa mezza giornata. **Costo dei servizi cloud:** zero, sono tutti piani gratuiti.

---

## 0. Cosa serve

**Componenti** (per due edifici):

| Pezzo | Quanti | A cosa serve |
|---|---|---|
| Arduino UNO R3 | 2 | un nodo per edificio |
| Arduino UNO R4 WiFi | 1 | il gateway |
| Accelerometro MPU-6050 | 2 | vibrazioni e inclinazione |
| Sensore DHT22 (su schedina) | 1 | temperatura del nodo 1 |
| Sonda DS18B20 + resistenza da 4,7 kΩ | 1 | temperatura del nodo 2 |
| Modulo radio LoRa Ebyte E220-900T22D con antenna | 3 | uno per nodo e uno per il gateway |
| Cavetti, breadboard, cavi USB, powerbank | | collegamenti e alimentazione |

**Account gratuiti:** [EMQX Cloud](https://www.emqx.com/en/cloud), [InfluxDB Cloud](https://cloud2.influxdata.com), [Grafana Cloud](https://grafana.com), un account Telegram.

**Sul computer:** [Arduino IDE 2](https://www.arduino.cc/en/software), [Python 3.11 o più recente](https://www.python.org/downloads/), e questo repository scaricato.

---

## 1. InfluxDB: il database

1. Crea un account su **InfluxDB Cloud Serverless** e scegli la regione **EU Central (Frankfurt)**.
2. Annota l'**indirizzo** della tua istanza, per esempio `https://eu-central-1-1.aws.cloud2.influxdata.com`.
3. **Load Data → Buckets → Create bucket**: nome **`shm`**.
4. **Load Data → API Tokens → Generate API Token → Custom API Token**: crea **due chiavi** e copiale subito, perché si vedono una volta sola:
   - **`emqx-scrive`**: solo **Write** sul bucket `shm`. La userà il broker;
   - **`lettura`**: solo **Read** sul bucket `shm`. La useranno Grafana e Python.

---

## 2. EMQX: il broker MQTT

1. Crea un deployment **Serverless** gratuito nella regione **Frankfurt**.
2. Dalla pagina **Overview** annota l'**indirizzo** (tipo `xxxxxxxx.ala.eu-central-1.emqxsl.com`) e la porta **8883** (MQTT su TLS).
3. **Access Control → Authentication → Add**: crea **due utenti**, con password diverse:
   - **`shm-gateway`**: lo usa il gateway;
   - **`shm-python`**: lo usano i programmi sul computer.
4. **Data Integration → HTTP Server → New Connector**:
   - URL: l'indirizzo di InfluxDB del passo 1;
   - header `Authorization` = `Token <chiave emqx-scrive>`;
   - header `content-type` = `text/plain; charset=utf-8`;
   - **Enable TLS** acceso.
5. Crea **4 regole**, tutte con questo connettore. Le trovi già pronte in [`cloud/regole_emqx.txt`](../cloud/regole_emqx.txt): per ognuna copia l'**SQL** nel *SQL Editor* della regola e il **corpo** nel campo *Body* dell'azione. Nell'azione: metodo **POST**, percorso **`/api/v2/write?bucket=shm&precision=ms`**.

   | Regola | Legge da | Scrive nella tabella |
   |---|---|---|
   | 1 | `shm/nodi/+/misure` | `misure` |
   | 2 | `shm/gateway/stato` | `gateway` |
   | 4 | `shm/esiti/+` | `esiti` |
   | 5 | `shm/analisi/registra` | `gemelli`, `eventi`, `classificazioni`, `anomalie`, `riparazioni` |

6. Prova ogni regola con **Try It Out**: in fondo a `cloud/regole_emqx.txt` ci sono i messaggi di prova e il risultato atteso.

---

## 3. Grafana: il cruscotto

1. Crea uno stack gratuito su **Grafana Cloud**.
2. **Connections → Data sources → Add → InfluxDB**:
   - Query language: **SQL**;
   - URL: l'indirizzo di InfluxDB;
   - Database: **`shm`**;
   - Token: la chiave **`lettura`**;
   - **Save & test**.
3. **Dashboards → New → Import**: carica [`cloud/cruscotto_grafana.json`](../cloud/cruscotto_grafana.json) e, quando lo chiede, scegli la sorgente dati appena creata.

---

## 4. Telegram: il bot

1. Su Telegram scrivi a **@BotFather**, manda `/newbot` e scegli nome e username.
2. Copia il **token** che ti dà. È una password: non condividerlo.

---

## 5. Le radio LoRa

Ogni modulo E220 va configurato **una volta**, con il gateway (UNO R4 WiFi). Le impostazioni restano salvate nel modulo anche da spento.

1. **Avvita sempre l'antenna prima di dare corrente al modulo.**
2. Collega il modulo alla UNO R4 WiFi:

   ![Collegamenti del gateway](schemi/gateway_breadboard.svg)


   | E220 | UNO R4 WiFi |
   |---|---|
   | VCC | 5V |
   | GND | GND |
   | RXD | pin 1 (TX) |
   | TXD | pin 0 (RX) |
   | AUX | pin 2 |
   | M0 | pin 7 |
   | M1 | pin 6 |

3. In Arduino IDE apri [`firmware/lora_configura/lora_configura.ino`](../firmware/lora_configura), scegli la scheda **Arduino UNO R4 WiFi** e carica.
4. Apri il **Monitor seriale a 115200 baud**: deve dire che le impostazioni sono salvate (canale 18 = 868,125 MHz, 13 dBm, 2,4 kbps).
5. **Ripeti con tutti e tre i moduli.**

---

## 6. Il firmware dei nodi

**Librerie** (Arduino IDE → Strumenti → Gestisci librerie): **arduinoFFT**, **MPU6050** di Electronic Cats, **EByte LoRa E220** di Renzo Mischianti, **DHTNEW** di Rob Tillaart (nodo 1), **OneWire** e **DallasTemperature** (nodo 2).

**Collegamenti** (uguali per i due nodi, tranne la temperatura):

![Collegamenti del nodo 1](schemi/nodo_1_breadboard.svg)

![Collegamenti del nodo 2](schemi/nodo_2_breadboard.svg)


| Pezzo | Collegamento |
|---|---|
| MPU-6050 | VCC → 5V, GND → GND, SCL → SCL, SDA → SDA |
| E220 | VCC → 5V, GND → GND, **M0 e M1 → GND**, TXD → pin 8, RXD → pin 9, AUX → pin 5 |
| DHT22 (nodo 1) | + → 5V, − → GND, out → pin 4 |
| DS18B20 (nodo 2) | rosso → 5V, nero → GND, giallo → pin 4, resistenza da 4,7 kΩ tra giallo e 5V |

**Caricamento:**
1. Scheda **Arduino Uno**.
2. Nodo 1: carica [`firmware/nodo_1_dht22`](../firmware/nodo_1_dht22). Nodo 2: carica [`firmware/nodo_2_ds18b20`](../firmware/nodo_2_ds18b20). Il numero del nodo è già scritto nel codice.
3. In `config.h`, **`MODO_PROVA = true`** manda un «sto bene» ogni minuto, comodo per provare. Con **`false`** ne manda uno ogni 10 minuti, come nell'uso vero.
4. **Monitor seriale a 115200 baud**: devi leggere «Sensore: impostato», «Sonda: trovata», «Radio: modulo pronto», e poi una riga ogni 5 secondi.

---

## 7. Il firmware del gateway

**Librerie:** **ArduinoMqttClient**, **EByte LoRa E220**, **NTPClient**, **ArduinoJson**. Serve anche il pacchetto della scheda **Arduino UNO R4 Boards** (Strumenti → Scheda → Gestore schede).

1. Collega il modulo E220 alla UNO R4 WiFi con gli stessi fili della tabella del passo 5.
2. Nella cartella [`firmware/gateway`](../firmware/gateway) copia `arduino_secrets_esempio.h` in **`arduino_secrets.h`** e scrivi:
   - nome e password del **Wi-Fi**;
   - **indirizzo** del broker EMQX, porta **8883**;
   - utente **`shm-gateway`** e la sua password.
3. Scheda **Arduino UNO R4 WiFi**, carica.
4. **Monitor seriale a 115200 baud**: deve collegarsi al Wi-Fi, prendere l'ora, collegarsi a MQTT, e poi stampare un messaggio pubblicato per ogni pacchetto dei nodi.

**Controllo:** in Grafana, nel pannello **Gateway** deve comparire **ACCESO**, e nel pannello **I nodi nelle ultime 24 ore** i nodi 1 e 2.

---

## 8. I programmi Python

1. Installa:

   macOS / Linux:
   ```bash
   cd python
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

   Windows:
   ```bat
   cd python
   py -3.11 -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```

2. Copia `impostazioni_esempio.ini` in **`impostazioni.ini`** e scrivi:
   - `[emqx]`: indirizzo del broker, utente **`shm-python`** e la sua password;
   - `[influxdb]`: indirizzo di InfluxDB e la chiave **`lettura`**;
   - `[telegram]`: il token del bot;
   - `[edificio A]`, `[edificio B]`: nome e coordinate dei tuoi edifici. Le coordinate servono per chiedere all'INGV i terremoti vicini;
   - `[dati] periodico_s`: **60** se i nodi sono in `MODO_PROVA = true`, **600** se sono in `false`.

3. Allena il classificatore con gli esempi già pronti:
   ```bash
   .venv/bin/python classificatore.py addestra
   ```

Nei comandi qui sotto, su Windows scrivi `.venv\Scripts\python` al posto di `.venv/bin/python`.

---

## 9. Accendere tutto

1. **Accendi gateway e nodi**, e lasciali fermi.
2. **Avvia il gemello digitale**, e lascialo acceso:
   ```bash
   .venv/bin/python gemello.py
   ```
3. Su Telegram scrivi **`/start`** al tuo bot: da ora gli avvisi arrivano a te. Per farli arrivare a più persone, aggiungi il bot a un gruppo e scrivi `/start` nel gruppo.
4. **Fai la fotografia da sano**: dopo almeno **15 minuti** di misure con gli edifici fermi, in un'altra finestra:
   ```bash
   .venv/bin/python normalita.py impara
   ```
   Il gemello la usa subito. Da qui in poi ogni edificio ha il suo voto: sano, attenzione o allarme.
5. **Il rilevatore di anomalie** impara da solo, ogni 30 minuti, dai messaggi «sto bene». Diventa pronto dopo circa un'ora di misure.
6. **L'edificio virtuale C** (facoltativo), per mostrare un danno senza toccare un edificio vero:
   ```bash
   .venv/bin/python nodo_virtuale.py
   ```

**Comandi utili su Telegram:** `/stato`, `/edifici`, `/ultimi`, `/rinforza A 5`, `/normale A`, `/misura A`, `/riparato A`, `/anomalie`, `/aiuto`.

---

## 10. Controllare che funzioni

| Prova | Cosa deve succedere |
|---|---|
| Scuoti il tavolo di **un** nodo per qualche secondo | nel pannello **Eventi** compaiono inizio e fine evento. Il classificatore dice il tipo di vibrazione. Su Telegram niente: è un evento locale |
| Scuoti **A e B insieme**, 10–15 secondi | evento comune: il sistema chiede all'INGV, e i nodi misurano più spesso per qualche minuto |
| Metti **due monete sotto un nodo** | dopo circa 3 minuti, su Telegram «ATTENZIONE» o «ALLARME» per inclinazione. Togliendole, «Di nuovo SANO» |
| **Stacca il gateway** | dopo circa un minuto, su Telegram «Problema tecnico». Riattaccandolo, «risolto» |

---

## Se qualcosa non va

| Problema | Cosa controllare |
|---|---|
| Il gateway non riceve un nodo | antenna avvitata; fili della radio, soprattutto **pin 9 → RXD** e **M0/M1 a GND**; modulo configurato con `lora_configura`. Stacca e riattacca la corrente: il tasto reset riavvia l'Arduino ma non la radio |
| Il gateway non si collega a MQTT | indirizzo, porta 8883, utente e password in `arduino_secrets.h` |
| Grafana è vuoto | le regole EMQX sono attive? Prova *Try It Out*. Il connettore ha la chiave `emqx-scrive` giusta? |
| Telegram non scrive | token in `impostazioni.ini`, e hai scritto `/start` al bot |
| «frequenza non giudicata» | normale con gli edifici fermi: per sentire la nota l'edificio deve vibrare almeno un po' |
| Il computer non vede l'Arduino | il cavo USB deve portare anche i dati, non solo la corrente |
