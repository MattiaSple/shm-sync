// =====================================================================
//  SHM-Sync — PACCHETTO LoRa (contratti A e D, vedi INTERFACCE.md)
//  Messaggio di 32 byte dal nodo al gateway: codifica, decodifica, CRC.
//  Comando di 8 byte dal gateway al nodo: codifica, decodifica.
//  Questo file e' IDENTICO sul nodo e sul gateway: e' il "contratto" in codice.
// =====================================================================
#pragma once
#include <Arduino.h>

const uint8_t PACCHETTO_LUNGHEZZA = 32;
const uint8_t PACCHETTO_VERSIONE  = 1;

// Tipo di messaggio (byte 1)
enum TipoMessaggio : uint8_t {
  PERIODICO        = 1,
  INIZIO_EVENTO    = 2,
  AGGIORNAMENTO    = 3,
  FINE_EVENTO      = 4,
  RISPOSTA_COMANDO = 5    // il nodo conferma di aver ricevuto un comando (byte 26-27: numero e codice del comando)
};

// Segnali di stato (byte 28): ogni bit e' un si'/no
const uint8_t STATO_FREQ_NON_AFFIDABILE = 0x01;   // bit 0
const uint8_t STATO_ERRORE_SENSORE      = 0x02;   // bit 1
const uint8_t STATO_TEMP_NON_VALIDA     = 0x04;   // bit 2
const uint8_t STATO_EVENTO_IN_CORSO     = 0x08;   // bit 3
const uint8_t STATO_RINFORZATO          = 0x10;   // bit 4: sorveglianza rinforzata attiva

// Le misure "umane", con la virgola, prima di diventare byte
struct MisuraNodo {
  uint8_t  tipo;
  uint8_t  nodo;
  uint16_t seq;              // numero progressivo
  float    rms;              // m/s^2
  float    picco;            // m/s^2
  float    freq;             // Hz
  float    roll;             // gradi
  float    pitch;            // gradi
  float    temp;             // gradi C
  float    banda[4];         // m/s^2: lenta, media, veloce, molto veloce
  uint8_t  sopraSogliaPct;   // 0-100 %
  uint16_t durataS;          // secondi (solo fine evento); nella risposta a un comando: numero * 256 + codice
  uint8_t  stato;            // bit di stato
  float    attesaS;          // attesa casuale prima dell'invio, secondi
};

// I nomi stanno nella memoria del programma (F), non nella RAM: sulla UNO del nodo ogni byte conta
inline const __FlashStringHelper *nomeTipo(uint8_t tipo) {
  switch (tipo) {
    case PERIODICO:        return F("periodico");
    case INIZIO_EVENTO:    return F("inizio_evento");
    case AGGIORNAMENTO:    return F("aggiornamento");
    case FINE_EVENTO:      return F("fine_evento");
    case RISPOSTA_COMANDO: return F("risposta_comando");
    default:               return F("sconosciuto");
  }
}

// Codice di controllo CRC-16/CCITT-FALSE (polinomio 0x1021, partenza 0xFFFF).
// Se anche un solo bit cambia per strada, il CRC non torna piu'.
inline uint16_t crc16(const uint8_t *dati, uint8_t n) {
  uint16_t crc = 0xFFFF;
  for (uint8_t i = 0; i < n; i++) {
    crc ^= (uint16_t)dati[i] << 8;
    for (uint8_t b = 0; b < 8; b++) {
      crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
    }
  }
  return crc;
}

// "Trucco del per 100": da numero con la virgola a intero, arrotondando e
// restando dentro i limiti della casella.
inline uint16_t versoU16(float valore, float scala) {
  float x = valore * scala + 0.5f;
  if (x < 0) x = 0;
  if (x > 65535) x = 65535;
  return (uint16_t)x;
}

inline int16_t versoS16(float valore, float scala) {
  float x = valore * scala;
  x += (x >= 0) ? 0.5f : -0.5f;
  if (x < -32768) x = -32768;
  if (x > 32767) x = 32767;
  return (int16_t)x;
}

// Numero da 2 byte: prima il byte alto, poi il basso (valore = alto * 256 + basso)
inline void scrivi16(uint8_t *p, uint8_t pos, uint16_t v) {
  p[pos]     = v >> 8;
  p[pos + 1] = v & 0xFF;
}

inline uint16_t leggi16(const uint8_t *p, uint8_t pos) {
  return ((uint16_t)p[pos] << 8) | p[pos + 1];
}

// Dalle misure ai 32 byte (lo fa il nodo, prima di trasmettere)
inline void codificaPacchetto(const MisuraNodo &m, uint8_t *p) {
  p[0] = PACCHETTO_VERSIONE;
  p[1] = m.tipo;
  p[2] = m.nodo;
  scrivi16(p, 3,  m.seq);
  scrivi16(p, 5,  versoU16(m.rms,   1000));
  scrivi16(p, 7,  versoU16(m.picco, 1000));
  scrivi16(p, 9,  versoU16(m.freq,  100));
  scrivi16(p, 11, (uint16_t)versoS16(m.roll,  100));
  scrivi16(p, 13, (uint16_t)versoS16(m.pitch, 100));
  scrivi16(p, 15, (uint16_t)versoS16(m.temp,  100));
  for (uint8_t i = 0; i < 4; i++) scrivi16(p, 17 + 2 * i, versoU16(m.banda[i], 1000));
  p[25] = (m.sopraSogliaPct > 100) ? 100 : m.sopraSogliaPct;
  scrivi16(p, 26, m.durataS);
  p[28] = m.stato;
  float attesa = m.attesaS * 10 + 0.5f;
  p[29] = (attesa < 0) ? 0 : (attesa > 255) ? 255 : (uint8_t)attesa;
  scrivi16(p, 30, crc16(p, 30));
}

// Dai 32 byte alle misure.
// Restituisce: 0 = tutto ok, 1 = codice di controllo errato, 2 = versione sconosciuta
inline uint8_t decodificaPacchetto(const uint8_t *p, MisuraNodo &m) {
  if (crc16(p, 30) != leggi16(p, 30)) return 1;
  if (p[0] != PACCHETTO_VERSIONE) return 2;

  m.tipo  = p[1];
  m.nodo  = p[2];
  m.seq   = leggi16(p, 3);
  m.rms   = leggi16(p, 5) / 1000.0f;
  m.picco = leggi16(p, 7) / 1000.0f;
  m.freq  = leggi16(p, 9) / 100.0f;
  m.roll  = (int16_t)leggi16(p, 11) / 100.0f;
  m.pitch = (int16_t)leggi16(p, 13) / 100.0f;
  m.temp  = (int16_t)leggi16(p, 15) / 100.0f;
  for (uint8_t i = 0; i < 4; i++) m.banda[i] = leggi16(p, 17 + 2 * i) / 1000.0f;
  m.sopraSogliaPct = p[25];
  m.durataS = leggi16(p, 26);
  m.stato   = p[28];
  m.attesaS = p[29] / 10.0f;
  return 0;
}

// =====================================================================
//  Contratto D: il comando dal gateway al nodo (8 byte)
//    byte 0   versione (= 1)
//    byte 1   marcatore 0xC0: dice "questo e' un comando, non una misura"
//    byte 2   nodo a cui e' destinato (gli altri lo ignorano)
//    byte 3   codice del comando: 1 normale, 2 rinforzato, 3 stato
//    byte 4   minuti (solo per "rinforzato", da 1 a 30; altrimenti 0)
//    byte 5   numero del comando (0-255): il nodo lo rimanda nella conferma
//    byte 6-7 CRC-16 sui byte 0-5, come nel pacchetto di misura
// =====================================================================

const uint8_t COMANDO_LUNGHEZZA  = 8;
const uint8_t COMANDO_MARCATORE  = 0xC0;
const uint8_t RINFORZATO_MAX_MIN = 30;    // la sorveglianza rinforzata dura al massimo 30 minuti

enum CodiceComando : uint8_t {
  CMD_NORMALE    = 1,    // torna al modo normale
  CMD_RINFORZATO = 2,    // sorveglianza rinforzata per N minuti
  CMD_STATO      = 3     // "come stai?": il nodo risponde subito con le sue misure
};

struct Comando {
  uint8_t nodo;
  uint8_t codice;
  uint8_t minuti;
  uint8_t numero;
};

inline const __FlashStringHelper *nomeComando(uint8_t codice) {
  switch (codice) {
    case CMD_NORMALE:    return F("normale");
    case CMD_RINFORZATO: return F("rinforzato");
    case CMD_STATO:      return F("stato");
    default:             return F("sconosciuto");
  }
}

// Dal comando agli 8 byte (lo fa il gateway)
inline void codificaComando(const Comando &c, uint8_t *p) {
  p[0] = PACCHETTO_VERSIONE;
  p[1] = COMANDO_MARCATORE;
  p[2] = c.nodo;
  p[3] = c.codice;
  p[4] = (c.codice == CMD_RINFORZATO) ? c.minuti : 0;
  p[5] = c.numero;
  scrivi16(p, 6, crc16(p, 6));
}

// Dagli 8 byte al comando (lo fa il nodo). Restituisce false se il comando e' rovinato
// o non valido: in quel caso il nodo lo ignora.
inline bool decodificaComando(const uint8_t *p, Comando &c) {
  if (crc16(p, 6) != leggi16(p, 6)) return false;
  if (p[0] != PACCHETTO_VERSIONE || p[1] != COMANDO_MARCATORE) return false;
  if (p[3] < CMD_NORMALE || p[3] > CMD_STATO) return false;
  if (p[3] == CMD_RINFORZATO && (p[4] < 1 || p[4] > RINFORZATO_MAX_MIN)) return false;
  c.nodo   = p[2];
  c.codice = p[3];
  c.minuti = p[4];
  c.numero = p[5];
  return true;
}
