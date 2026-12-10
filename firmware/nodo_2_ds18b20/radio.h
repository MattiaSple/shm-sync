// =====================================================================
//  SHM-Sync nodo — RADIO (modulo LoRa E220 su una seriale software, pin 8 e 9)
//  1. I messaggi aspettano in coda (2 posti) un tempo casuale di 0-2 s, poi partono.
//  2. Il "salvadanaio" del tempo in aria impedisce di superare l'1% (regola europea).
//  3. Dopo ogni invio la radio resta 2 s in ascolto: e' il momento in cui il gateway
//     puo' mandare un comando (contratto D).
//  Usa la libreria "EByte LoRa E220" (la stessa del laboratorio LoRa del corso): invia, riceve
//  e controlla il pin AUX, cosi' qui resta solo la logica (coda, 1%, ascolto).
//  Nota: a ogni invio la libreria aspetta il modulo per circa 20 ms; in quel tempo il sensore
//  salta 1-2 letture, che vengono recuperate subito dopo.
// =====================================================================
#pragma once
#include <LoRa_E220.h>

SoftwareSerial lora(PIN_LORA_RX, PIN_LORA_TX);   // la seriale sui pin 8 e 9 (libreria SoftwareSerial)
LoRa_E220 e220(&lora, PIN_AUX);                  // il modulo radio: parla da quella seriale e guarda AUX

void comandoRicevuto(const Comando &c);   // in campanello.h: cosa fare quando arriva un comando

// ===================== LA CODA DI INVIO =====================

struct Invio {
  bool     usato;
  uint8_t  dati[PACCHETTO_LUNGHEZZA];      // il messaggio gia' trasformato in 32 byte
  uint32_t creatoMs;                       // quando e' stato preparato (fine della finestra)
  uint16_t attesaMs;                       // attesa casuale prima di trasmetterlo (0-2 s)
};
Invio invii[2];

// Due stati: libera (puo' trasmettere) o in ascolto (per 2 s dopo ogni invio)
enum StatoRadio : uint8_t { RADIO_LIBERA, RADIO_ASCOLTA };
StatoRadio statoRadio = RADIO_LIBERA;
uint32_t   radioDaMs  = 0;                 // da quando la radio e' in questo stato

// Durante l'ascolto non si legge la temperatura: le librerie dei sensori di temperatura spengono
// gli interrupt mentre leggono, e si perderebbero i byte del comando
// (DHT22 sul nodo 1: ~5 ms tutti di fila; sonda DS18B20 sul nodo 2: a piccoli tratti)
bool radioInAscolto() { return statoRadio == RADIO_ASCOLTA; }

// ===================== IL SALVADANAIO DELL'1% =====================
// Ogni 100 ms di tempo che passa si guadagna 1 ms di trasmissione (= 1%), fino a 36 s.
// Ogni messaggio costa 300 ms. Se il salvadanaio non basta, il messaggio aspetta.

uint32_t creditoMs           = CREDITO_INIZIO_MS;
uint32_t creditoAggiornatoMs = 0;
bool     creditoAvvisato     = false;

// ===================== L'ASCOLTO DEI COMANDI =====================

void radioInizia() {
  e220.begin();                            // apre la seriale a 9600 baud (la velocita' impostata nel modulo) e prepara AUX
  delay(200);                              // il modulo finisce di accendersi
  Serial.println(digitalRead(PIN_AUX) == HIGH ? F("Radio: modulo pronto.")
                                              : F("Radio: AUX = 0, il modulo non sembra pronto (controlla i fili)."));
}

// Mette un messaggio in coda: partira' dopo un'attesa casuale (cosi' due nodi difficilmente parlano insieme)
bool radioProgramma(const MisuraNodo &m) {
  for (uint8_t i = 0; i < 2; i++) {
    if (invii[i].usato) continue;
    codificaPacchetto(m, invii[i].dati);
    invii[i].creatoMs = millis();
    invii[i].attesaMs = random(0, ATTESA_MAX_MS + 1);
    invii[i].usato    = true;
    return true;
  }
  Serial.println(F("Radio: coda piena, messaggio perso."));
  return false;
}

// Consegna i 32 byte al modulo, che li trasmette via radio
void trasmetti(Invio &x) {
  // Byte 29 = attesa tra la misura e l'invio, in decimi di secondo: il gateway la usa per
  // ricostruire l'ora dell'evento. Va scritto adesso, e quindi va ricalcolato il codice di controllo.
  uint32_t decimi = (millis() - x.creatoMs + 50) / 100;
  x.dati[29] = (decimi > 255) ? 255 : (uint8_t)decimi;
  scrivi16(x.dati, 30, crc16(x.dati, 30));

  // La libreria consegna i 32 byte al modulo e aspetta che AUX torni a 1 (modulo pronto)
  ResponseStatus rs = e220.sendMessage(x.dati, PACCHETTO_LUNGHEZZA);
  if (rs.code != E220_SUCCESS) {
    Serial.print(F("Radio: invio NON riuscito, codice ")); Serial.println(rs.code);   // i codici sono nella libreria (StatesNaming.h)
  }
  creditoMs -= TEMPO_IN_ARIA_MS;
  statoRadio = RADIO_ASCOLTA;              // il modulo e' gia' pronto (l'ha aspettato la libreria): si ascolta subito
  radioDaMs  = millis();

  Serial.print(F("Radio: inviato ")); Serial.print(nomeTipo(x.dati[1]));
  Serial.print(F(" n.")); Serial.print(leggi16(x.dati, 3));
  Serial.print(F(" (attesa ")); Serial.print(x.dati[29] / 10.0, 1); Serial.println(F(" s)"));
}

// Da chiamare continuamente in loop()
void radioAggiorna() {
  uint32_t adesso = millis();

  // 1. Il salvadanaio si riempie con il tempo
  uint32_t trascorsi = adesso - creditoAggiornatoMs;
  if (trascorsi >= 100) {
    creditoMs += trascorsi / 100;
    creditoAggiornatoMs += (trascorsi / 100) * 100;
    if (creditoMs > CREDITO_MAX_MS) creditoMs = CREDITO_MAX_MS;
  }

  switch (statoRadio) {
    case RADIO_ASCOLTA:
      // Un comando sono 8 byte + 1 byte di RSSI (la forza del segnale) che il modulo aggiunge in coda.
      // Lo leggiamo solo quando sono arrivati tutti e 9: cosi' la libreria non resta ad aspettare.
      if (e220.available() >= COMANDO_LUNGHEZZA + 1) {
        ResponseStructContainer rc = e220.receiveMessageRSSI(COMANDO_LUNGHEZZA);
        Comando c;
        if (rc.status.code == E220_SUCCESS && decodificaComando((const uint8_t *)rc.data, c) && c.nodo == ID_NODO)
          comandoRicevuto(c);
        rc.close();                            // libera la memoria che la libreria ha preso per il messaggio
      }
      if (adesso - radioDaMs > ASCOLTO_MS) {   // finestra d'ascolto finita
        statoRadio = RADIO_LIBERA;
      }
      break;

    case RADIO_LIBERA: {
      while (lora.available()) lora.read();    // fuori dalla finestra d'ascolto non aspettiamo niente
      // Il messaggio piu' vecchio tra quelli il cui momento e' arrivato
      int8_t scelto = -1;
      for (uint8_t i = 0; i < 2; i++) {
        if (!invii[i].usato) continue;                                  // posto vuoto
        uint32_t eta = adesso - invii[i].creatoMs;                      // da quanto tempo aspetta
        if (eta < invii[i].attesaMs) continue;                          // l'attesa casuale non e' finita
        if (scelto < 0 || eta > adesso - invii[scelto].creatoMs) scelto = i;   // il piu' vecchio vince
      }
      if (scelto < 0) break;
      if (creditoMs < TEMPO_IN_ARIA_MS) {      // salvadanaio vuoto: il messaggio aspetta
        if (!creditoAvvisato) Serial.println(F("Radio: regola dell'1% raggiunta, il messaggio aspetta qualche secondo."));
        creditoAvvisato = true;
        break;
      }
      creditoAvvisato = false;
      trasmetti(invii[scelto]);
      invii[scelto].usato = false;
      break;
    }
  }
}
