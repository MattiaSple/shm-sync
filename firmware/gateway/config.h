// =====================================================================
//  SHM-Sync gateway — IMPOSTAZIONI
//  Tutti i numeri che si possono cambiare stanno qui.
//  Le credenziali (Wi-Fi, broker) stanno in arduino_secrets.h.
// =====================================================================
#pragma once

// true = stampa sul Serial Monitor ogni messaggio JSON pubblicato
const bool STAMPA_JSON = true;

// ---------- Argomenti MQTT (contratto B) ----------
#define TOPIC_RADICE "shm"
#define TOPIC_STATO  TOPIC_RADICE "/gateway/stato"

// ---------- Tempi ----------
const uint32_t STATO_OGNI_MS          = 60000UL;     // stato del gateway ogni minuto
const uint32_t RICONNESSIONE_OGNI_MS  = 10000UL;     // riprova Wi-Fi / broker ogni 10 s
const uint32_t SINCRONIZZA_ORA_OGNI_MS = 3600000UL;  // riprende l'ora da Internet ogni ora
const uint32_t RIPROVA_ORA_MS         = 30000UL;     // se l'ora non arriva, riprova ogni 30 s
const uint32_t TEMPO_IN_ARIA_MS       = 300;         // durata di un messaggio LoRa (misurata: ~300 ms)

// ---------- Comandi verso i nodi (contratto D) ----------
#define TOPIC_COMANDI TOPIC_RADICE "/comandi/+"      // il gateway ascolta qui ("+" = qualunque nodo)
#define TOPIC_ESITI   TOPIC_RADICE "/esiti"          // e risponde qui, aggiungendo "/<nodo>"
const uint8_t  NODI_MAX              = 8;            // numeri di nodo accettati: da 1 a 8
const uint32_t COMANDO_SCADENZA_MS   = 900000UL;     // dopo 15 minuti senza conferma il comando scade
const uint8_t  COMANDO_TENTATIVI_MAX = 3;            // trasmissioni al massimo per ogni comando
const uint32_t COMANDO_RITARDO_MS    = 100;          // pausa dopo il messaggio del nodo: lascia che si metta in ascolto

// ---------- Coda per quando manca Internet ----------
const uint8_t CODA_MAX = 100;                        // misure conservate al massimo

// ---------- Modulo LoRa (modulo A, sulla seriale Serial1: pin 0 e 1) ----------
const uint8_t  PIN_AUX = 2;            // il modulo dice "pronto" (1) o "occupato" (0)
const uint8_t  PIN_M0  = 7;            // M0 e M1 scelgono la modalita'
const uint8_t  PIN_M1  = 6;
