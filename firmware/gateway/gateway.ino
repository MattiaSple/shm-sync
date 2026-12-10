/*
  SHM-Sync — GATEWAY (solo Arduino UNO R4 WiFi)
  ============================================

  Cosa fa:
    1. riceve via LoRa i pacchetti dei nodi (contratto A, 32 byte) e controlla che siano integri;
    2. si collega al Wi-Fi e prende l'ora esatta da Internet;
    3. pubblica ogni misura sul broker MQTT come JSON (contratto B), su "shm/nodi/<id>/misure";
    4. se manca Internet conserva fino a 100 misure e le pubblica quando torna;
    5. ogni minuto pubblica il proprio stato su "shm/gateway/stato"; se si spegne,
       il broker pubblica da solo {"online":false} (testamento MQTT, "Last Will");
    6. riceve i comandi per i nodi da "shm/comandi/<id>" e li trasmette via radio
       subito dopo il prossimo messaggio del nodo; l'esito va su "shm/esiti/<id>".

  File del programma (le "schede" in alto in Arduino IDE):
    config.h           tutte le impostazioni
    arduino_secrets.h  Wi-Fi e broker (da compilare, NON condividere)
    pacchetto.h        contratti A e D: formato dei 32 byte e del comando, CRC
    radio.h            modulo LoRa: ricezione dei pacchetti, invio dei comandi
    rete.h             Wi-Fi, ora esatta (NTP), MQTT, coda, messaggi JSON
    comandi.h          comandi verso i nodi

  Collegamenti modulo LoRa A: RXD->1, TXD->0, AUX->2, M0->7, M1->6, VCC->5V, GND->GND
  Librerie da installare: ArduinoMqttClient, EByte LoRa E220, NTPClient, ArduinoJson
  (WiFiS3 e' gia' dentro la scheda R4)
  Serial Monitor: 115200 baud
*/

#ifndef ARDUINO_UNOWIFIR4
#error "Questo programma funziona solo su Arduino UNO R4 WiFi: selezionatela in alto."
#endif

#include "config.h"
#include "arduino_secrets.h"
#include "pacchetto.h"
#include "radio.h"
#include "rete.h"
#include "comandi.h"

// Ultimo numero progressivo visto per ogni nodo (per contare i pacchetti persi).
// 256 posti = tutti i numeri di nodo possibili (un byte): cosi' non serve controllare il numero.
uint16_t ultimoSeq[256];
bool     seqVisto[256];

uint32_t ultimoStato = 0;

// Chiamata per ogni pacchetto completo arrivato dalla radio.
void gestorePacchetto(const uint8_t *dati, int16_t rssiDbm) {
  MisuraNodo m;
  uint8_t esito = decodificaPacchetto(dati, m);
  if (esito != 0) {
    pacchettiScartati++;
    Serial.println(esito == 1 ? F("Pacchetto scartato: codice di controllo errato (rovinato per strada).")
                              : F("Pacchetto scartato: versione del formato sconosciuta."));
    return;
  }
  pacchettiRicevuti++;

  // Pacchetti persi: se il numero progressivo salta, qualcosa si e' perso per strada
  uint16_t persi = 0;
  if (seqVisto[m.nodo]) {
    persi = (uint16_t)(m.seq - ultimoSeq[m.nodo] - 1);
    if (persi > 1000) {                          // salto enorme: il nodo si e' riavviato
      Serial.print(F("Nodo ")); Serial.print(m.nodo); Serial.println(F(": numerazione ripartita (nodo riavviato)."));
      persi = 0;
    }
  }
  seqVisto[m.nodo]  = true;
  ultimoSeq[m.nodo] = m.seq;

  MisuraInCoda c;
  memcpy(c.dati, dati, PACCHETTO_LUNGHEZZA);
  c.ricezioneMs = millis();
  c.rssi        = rssiDbm;
  c.persi       = persi;
  codaAggiungi(c);

  Serial.print(F("[RADIO] "));
  Serial.print(F("nodo ")); Serial.print(m.nodo);
  Serial.print(F(" - ")); Serial.print(nomeTipo(m.tipo));
  Serial.print(F(" - n.")); Serial.print(m.seq);
  Serial.print(F(" - RMS ")); Serial.print(m.rms, 3);
  Serial.print(F(" - RSSI ")); Serial.print(rssiDbm);
  if (persi > 0) { Serial.print(F(" - PERSI ")); Serial.print(persi); }
  Serial.print(F(" - in coda: ")); Serial.println(codaNumero);

  comandiDopoPacchetto(m);   // il nodo ha appena parlato: se c'e' un comando per lui, ora ascolta
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}
  avvioMs = millis();
  randomSeed(analogRead(A0) ^ micros());
  // Dopo un riavvio i comandi non devono ripartire sempre dallo stesso numero: il nodo scambierebbe il primo
  // comando nuovo per una copia dell'ultimo che ha ricevuto. Questo numero "a caso" e' solo la RISERVA:
  // su questa R4 esce sempre 128 (prova del 29/11). Il numero vero si sceglie in loop(), appena arriva l'ora
  // esatta da Internet (vedi numeroDaOraEsatta)
  prossimoNumeroComando = random(256);

  Serial.println(F("=== SHM-Sync GATEWAY ==="));
  radioInizia();
}

// Il numero di partenza dei comandi, preso dall'ora esatta (correzione 1, rifatta il 30/11).
// Alla PRIMA ora valida dopo l'accensione: i secondi dell'ora, tenendo solo gli ultimi 0-255.
// Ogni accensione avviene in un secondo diverso, quindi il numero cambia (prima era sempre 128).
// Si fa prima di collegarsi al broker: i comandi arrivano solo dal broker, quindi il primo ha gia' il numero nuovo.
bool numeroDaOraFatto = false;

void numeroDaOraEsatta() {
  if (numeroDaOraFatto || !oraValida) return;
  numeroDaOraFatto = true;
  prossimoNumeroComando = (uint8_t)(oraEpochBase % 256);
  Serial.print(F("Comandi: si parte dal numero ")); Serial.print(prossimoNumeroComando);
  Serial.println(F(" (dai secondi dell'ora esatta)"));
}

void loop() {
  radioControlla();                                    // 1. pacchetti dalla radio
  gestisciWifi();                                      // 2. Wi-Fi (e riconnessione)
  gestisciOra();                                       // 3. ora esatta
  numeroDaOraEsatta();                                 //    ...e alla prima ora esatta, il numero dei comandi
  gestisciMqtt();                                      // 4. broker (e riconnessione)
  svuotaCoda();                                        // 5. pubblica le misure in attesa
  comandiControlla();                                  // 6. comandi scaduti, esiti da pubblicare

  if (millis() - ultimoStato >= STATO_OGNI_MS) {       // 7. stato del gateway ogni minuto
    ultimoStato = millis();
    pubblicaStato();
  }
}
