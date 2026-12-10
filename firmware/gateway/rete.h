// =====================================================================
//  SHM-Sync gateway — RETE (Wi-Fi, ora esatta, MQTT, coda)
// =====================================================================
#pragma once
#include <WiFiS3.h>
#include <ArduinoMqttClient.h>
#include <NTPClient.h>
#include <time.h>

WiFiSSLClient clientRete;     // collegamento cifrato (TLS) verso il broker EMQX, porta 8883
MqttClient mqtt(clientRete);

// ===================== CODA (senza Internet non si perde niente) =====================

// Conserviamo il pacchetto originale (32 byte) e non il JSON (~500 byte): occupa 15 volte meno.
struct MisuraInCoda {
  uint8_t  dati[PACCHETTO_LUNGHEZZA];
  uint32_t ricezioneMs;     // millis() al momento della ricezione
  int16_t  rssi;            // dBm
  uint16_t persi;           // pacchetti mancanti prima di questo
};

MisuraInCoda coda[CODA_MAX];
uint8_t  codaTesta  = 0;    // posizione del piu' vecchio
uint8_t  codaNumero = 0;    // quanti ce ne sono
uint32_t codaButtati = 0;   // persi perche' la coda era piena

void codaAggiungi(const MisuraInCoda &m) {
  if (codaNumero == CODA_MAX) {             // piena: butto il piu' vecchio
    codaTesta = (codaTesta + 1) % CODA_MAX;
    codaNumero--;
    codaButtati++;
  }
  coda[(codaTesta + codaNumero) % CODA_MAX] = m;
  codaNumero++;
}

// ===================== ORA ESATTA =====================

// Teniamo l'ora cosi': "a millis() = oraMillisBase, l'ora era oraEpochBase".
// L'ora si conta in secondi dal 1/1/1970 (formato "epoch", standard in informatica).
// La chiediamo a un server NTP (pool.ntp.org) con la libreria NTPClient.
// (WiFi.getTime() del chip Wi-Fi su questa R4 risponde sempre 0, anche con il firmware 0.6.0.)
WiFiUDP   udpOra;
NTPClient ntp(udpOra, "pool.ntp.org");

uint32_t oraEpochBase  = 0;
uint32_t oraMillisBase = 0;
bool     oraValida     = false;
uint32_t ultimaSincronizzazione = 0;
uint32_t ultimoTentativoOra     = 0;

const uint32_t ORA_MINIMA = 1700000000UL;     // un'ora prima del 2023 e' per forza sbagliata

void sincronizzaOra() {
  ultimoTentativoOra = millis();
  ntp.begin();                                 // apre la porta UDP
  bool ok = ntp.forceUpdate();                 // chiede l'ora al server (aspetta al massimo 1 s)
  uint32_t adesso = ntp.getEpochTime();
  ntp.end();                                   // chiude la porta: la riapriamo alla prossima richiesta
  if (!ok || adesso < ORA_MINIMA) {
    Serial.println(F("Ora: non riuscita (server NTP). Riprovo tra 30 s."));
    return;
  }
  oraEpochBase  = adesso;
  oraMillisBase = millis();
  oraValida     = true;
  ultimaSincronizzazione = millis();
  Serial.print(F("Ora: sincronizzata da server NTP pool.ntp.org (epoch ")); Serial.print(adesso); Serial.println(F(")"));
}

// L'ora di adesso, in millisecondi dal 1970: l'ora data dal server + quanto tempo e' passato da allora
uint64_t oraAdessoMs() {
  return (uint64_t)oraEpochBase * 1000ULL + (millis() - oraMillisBase);
}

// Scrive l'ora nel formato ISO 8601 in UTC, es. "2026-10-23T15:42:10.4Z".
// gmtime_r() e' la funzione standard del C che trasforma "secondi dal 1970" in anno, mese, giorno...
void formattaOra(uint64_t epochMs, char *testo, size_t lunghezza) {
  time_t secondi = (time_t)(epochMs / 1000ULL);
  struct tm d;
  gmtime_r(&secondi, &d);
  int decimi = (int)((epochMs % 1000ULL) / 100ULL);
  snprintf(testo, lunghezza, "%04d-%02d-%02dT%02d:%02d:%02d.%dZ",
           d.tm_year + 1900, d.tm_mon + 1, d.tm_mday, d.tm_hour, d.tm_min, d.tm_sec, decimi);
}

void gestisciOra() {
  if (WiFi.status() != WL_CONNECTED) return;
  if (!oraValida || millis() - ultimaSincronizzazione > SINCRONIZZA_ORA_OGNI_MS) {
    // non insistere: un tentativo puo' durare qualche secondo, e intanto la radio aspetta
    if (millis() - ultimoTentativoOra < RIPROVA_ORA_MS) return;
    sincronizzaOra();
  }
}

// ===================== WI-FI =====================

bool     wifiTentato = false;
uint32_t wifiUltimoTentativo = 0;

void gestisciWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  if (wifiTentato && millis() - wifiUltimoTentativo < RICONNESSIONE_OGNI_MS) return;
  wifiTentato = true;

  Serial.print(F("Wi-Fi: collegamento a \"")); Serial.print(SECRET_SSID); Serial.println(F("\"..."));
  int esito = WiFi.begin(SECRET_SSID, SECRET_PASS);   // attende qualche secondo
  wifiUltimoTentativo = millis();

  if (esito == WL_CONNECTED) {
    Serial.print(F("Wi-Fi: collegato, indirizzo ")); Serial.print(WiFi.localIP());
    Serial.print(F(", segnale ")); Serial.print(WiFi.RSSI()); Serial.println(F(" dBm"));
    sincronizzaOra();
  } else {
    Serial.println(F("Wi-Fi: collegamento non riuscito, riprovo tra 10 s."));
  }
}

// ===================== MQTT =====================

bool     mqttTentato = false;
uint32_t mqttUltimoTentativo = 0;
uint32_t avvioMs = 0;           // per calcolare da quanto tempo e' acceso il gateway

void pubblicaStato();
void comandiIscriviti();        // in comandi.h
uint8_t comandiInAttesa();      // in comandi.h

void gestisciMqtt() {
  if (WiFi.status() != WL_CONNECTED) return;
  if (mqtt.connected()) {
    mqtt.poll();                // mantiene vivo il collegamento
    return;
  }
  if (mqttTentato && millis() - mqttUltimoTentativo < RICONNESSIONE_OGNI_MS) return;
  mqttTentato = true;
  mqttUltimoTentativo = millis();

  // Nome con cui il gateway si presenta al broker (deve essere unico)
  static char idClient[32];
  snprintf(idClient, sizeof(idClient), "shm-gateway-%04lX", (unsigned long)random(0x10000));
  mqtt.setId(idClient);
  mqtt.setUsernamePassword(SECRET_MQTT_USER, SECRET_MQTT_PASS);   // EMQX vuole sempre utente e password
  mqtt.setKeepAliveInterval(30000);
  mqtt.setTxPayloadSize(1024);  // i nostri JSON superano i 256 byte previsti di base

  // "Testamento": se il gateway sparisce, il broker pubblica questo al posto suo
  mqtt.beginWill(TOPIC_STATO, true, 1);
  mqtt.print(F("{\"online\":false}"));
  mqtt.endWill();

  Serial.print(F("MQTT: collegamento a ")); Serial.print(SECRET_MQTT_HOST);
  Serial.print(':'); Serial.print(SECRET_MQTT_PORT); Serial.println(F("..."));
  if (mqtt.connect(SECRET_MQTT_HOST, SECRET_MQTT_PORT)) {
    Serial.println(F("MQTT: collegato al broker."));
    pubblicaStato();
    comandiIscriviti();         // a ogni collegamento: il broker dimentica le iscrizioni vecchie
  } else {
    Serial.print(F("MQTT: collegamento non riuscito (codice "));
    Serial.print(mqtt.connectError());
    Serial.println(F("), riprovo tra 10 s."));
  }
}

// ===================== MESSAGGI JSON (contratto B) =====================

// Scrive il JSON di una misura su "uscita": puo' essere il broker o il Serial Monitor.
void scriviJsonMisura(Print &uscita, const MisuraInCoda &c, const MisuraNodo &m) {
  uint64_t ricezione = oraAdessoMs() - (millis() - c.ricezioneMs);   // adesso, meno il tempo passato in coda
  uint64_t evento    = ricezione - (uint64_t)(m.attesaS * 1000.0f) - TEMPO_IN_ARIA_MS;
  char oraEvento[32], oraRicezione[32];
  formattaOra(evento, oraEvento, sizeof(oraEvento));
  formattaOra(ricezione, oraRicezione, sizeof(oraRicezione));

  uscita.print(F("{\"v\":1,\"tipo\":\""));   uscita.print(nomeTipo(m.tipo));
  uscita.print(F("\",\"nodo\":"));           uscita.print(m.nodo);
  uscita.print(F(",\"seq\":"));              uscita.print(m.seq);
  uscita.print(F(",\"ts_evento\":\""));      uscita.print(oraEvento);
  uscita.print(F("\",\"ts_ricezione\":\"")); uscita.print(oraRicezione);
  uscita.print(F("\",\"rms\":"));            uscita.print(m.rms, 3);
  uscita.print(F(",\"picco\":"));            uscita.print(m.picco, 3);
  uscita.print(F(",\"freq\":"));
  if (m.stato & STATO_FREQ_NON_AFFIDABILE) uscita.print(F("null")); else uscita.print(m.freq, 2);
  uscita.print(F(",\"roll\":"));             uscita.print(m.roll, 2);
  uscita.print(F(",\"pitch\":"));            uscita.print(m.pitch, 2);
  uscita.print(F(",\"temp\":"));
  if (m.stato & STATO_TEMP_NON_VALIDA) uscita.print(F("null")); else uscita.print(m.temp, 2);
  uscita.print(F(",\"bande\":{\"lenta\":")); uscita.print(m.banda[0], 3);
  uscita.print(F(",\"media\":"));            uscita.print(m.banda[1], 3);
  uscita.print(F(",\"veloce\":"));           uscita.print(m.banda[2], 3);
  uscita.print(F(",\"molto_veloce\":"));     uscita.print(m.banda[3], 3);
  uscita.print(F("},\"sopra_soglia_pct\":")); uscita.print(m.sopraSogliaPct);
  if (m.tipo == RISPOSTA_COMANDO) {          // byte 26-27 = numero e codice del comando confermato
    uscita.print(F(",\"durata_s\":0,\"comando\":{\"numero\":")); uscita.print(m.durataS >> 8);
    uscita.print(F(",\"cmd\":\""));          uscita.print(nomeComando(m.durataS & 0xFF));
    uscita.print(F("\"}"));
  } else {
    uscita.print(F(",\"durata_s\":"));       uscita.print(m.durataS);
  }
  uscita.print(F(",\"stato\":{\"freq_non_affidabile\":")); uscita.print((m.stato & STATO_FREQ_NON_AFFIDABILE) ? F("true") : F("false"));
  uscita.print(F(",\"errore_sensore\":"));   uscita.print((m.stato & STATO_ERRORE_SENSORE) ? F("true") : F("false"));
  uscita.print(F(",\"temp_non_valida\":"));  uscita.print((m.stato & STATO_TEMP_NON_VALIDA) ? F("true") : F("false"));
  uscita.print(F(",\"evento_in_corso\":"));  uscita.print((m.stato & STATO_EVENTO_IN_CORSO) ? F("true") : F("false"));
  uscita.print(F(",\"rinforzato\":"));       uscita.print((m.stato & STATO_RINFORZATO) ? F("true") : F("false"));
  uscita.print(F("},\"rssi_dbm\":"));        uscita.print(c.rssi);
  uscita.print(F(",\"persi\":"));            uscita.print(c.persi);
  uscita.print(F(",\"simulato\":false"));   // contratto B: i nodi finti ora li fa nodo_virtuale.py (true)
  uscita.print('}');
}

void scriviJsonStato(Print &uscita) {
  uscita.print(F("{\"online\":true,\"ora\":"));
  if (oraValida) {
    char adesso[32];
    formattaOra(oraAdessoMs(), adesso, sizeof(adesso));
    uscita.print('"'); uscita.print(adesso); uscita.print('"');
  } else {
    uscita.print(F("null"));
  }
  uscita.print(F(",\"uptime_s\":"));           uscita.print((millis() - avvioMs) / 1000UL);
  uscita.print(F(",\"wifi_rssi_dbm\":"));      uscita.print(WiFi.RSSI());
  uscita.print(F(",\"pacchetti_ricevuti\":")); uscita.print(pacchettiRicevuti);
  uscita.print(F(",\"pacchetti_scartati\":")); uscita.print(pacchettiScartati);
  uscita.print(F(",\"in_coda\":"));            uscita.print(codaNumero);
  uscita.print(F(",\"comandi_in_attesa\":"));  uscita.print(comandiInAttesa());
  uscita.print('}');
}

void pubblicaStato() {
  if (!mqtt.connected()) return;
  mqtt.beginMessage(TOPIC_STATO, true, 1);    // retained: chi si abbona dopo lo vede subito
  scriviJsonStato(mqtt);
  bool ok = mqtt.endMessage();
  Serial.print(F("MQTT: stato del gateway pubblicato")); Serial.println(ok ? F("") : F(" - ERRORE"));
}

// Pubblica le misure in coda (al massimo 5 per giro, per non bloccare la radio)
void svuotaCoda() {
  if (!mqtt.connected() || !oraValida) return;   // senza ora non sapremmo datare i messaggi

  for (uint8_t giro = 0; giro < 5 && codaNumero > 0; giro++) {
    const MisuraInCoda &c = coda[codaTesta];
    MisuraNodo m;
    decodificaPacchetto(c.dati, m);              // gia' controllato all'arrivo

    char topic[48];
    snprintf(topic, sizeof(topic), "%s/nodi/%u/misure", TOPIC_RADICE, m.nodo);

    mqtt.beginMessage(topic, false, 1);
    scriviJsonMisura(mqtt, c, m);
    if (!mqtt.endMessage()) {
      Serial.println(F("MQTT: pubblicazione non riuscita, riprovo piu' tardi."));
      return;                                    // il messaggio resta in coda
    }

    Serial.print(F("MQTT: pubblicato su ")); Serial.println(topic);
    if (STAMPA_JSON) { Serial.print(F("   ")); scriviJsonMisura(Serial, c, m); Serial.println(); }

    codaTesta = (codaTesta + 1) % CODA_MAX;      // tolgo il messaggio dalla coda
    codaNumero--;
  }
}
