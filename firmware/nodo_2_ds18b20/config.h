// =====================================================================
//  SHM-Sync NODO 2 (con sonda DS18B20) — IMPOSTAZIONI
//  Tutti i numeri che si possono cambiare stanno qui.
//  Il numero del nodo e' gia' giusto per questa cartella: non va cambiato.
//  Differenze con il nodo 1: questo file e sonda.h (qui la sonda DS18B20, li' il DHT22).
// =====================================================================
#pragma once

// ---------- Chi sono ----------
const uint8_t ID_NODO = 2;                 // questo e' il nodo 2

// ---------- Prove o uso vero ----------
// true  = un periodico ogni minuto: prove e DIMOSTRAZIONE (impostazioni.ini: periodico_s = 60)
// false = un periodico ogni 10 minuti, come nel contratto A (uso vero su un edificio)
const bool MODO_PROVA = true;

// ---------- Piedini ----------
const uint8_t PIN_LORA_RX = 8;             // Arduino riceve qui    <- TXD del modulo LoRa
const uint8_t PIN_LORA_TX = 9;             // Arduino trasmette qui -> RXD del modulo (filo diretto, come sul gateway)
const uint8_t PIN_AUX     = 5;             // il modulo dice "pronto" (1) o "occupato" (0)
const uint8_t PIN_SONDA   = 4;             // filo giallo della DS18B20 (con la 4,7 kOhm verso il 5V)

// ---------- Misura ----------
const uint32_t PERIODO_LETTURA_US = 10000; // 10 ms tra due letture = 100 letture al secondo
const uint8_t  MEDIA_DI  = 4;              // 4 letture -> 1 valore: 25 valori al secondo
const uint8_t  N_VALORI  = 128;            // valori per finestra: 128 / 25 = 5,12 secondi
const float    FREQ_CAMP = 25.0;           // valori al secondo nella finestra
const uint16_t DURATA_FINESTRA_MS = 5120;
const float    FREQ_MIN  = 0.5;            // Hz: sotto e' una deriva lenta, non una vibrazione
const float    FREQ_MAX  = 12.0;           // Hz: poco sotto il massimo misurabile con 25 valori al secondo (12,5 Hz)

// ---------- Soglie (tarate con il rumore misurato a nodo fermo) ----------
const float    RUMORE_INIZIALE   = 0.03;   // m/s^2: stima del rumore del sensore prima di averlo misurato
const uint16_t FINESTRE_RUMORE   = 700;    // il rumore di fondo si aggiorna piano: ~700 finestre = 1 ora
const float    MOLTIPLICA_SOGLIA = 3.0;    // soglia di evento = 3 x rumore di fondo...
const float    SOGLIA_MINIMA     = 0.02;   // ...e comunque mai sotto 0,02 m/s^2 (contratto A)
const float    FATTORE_RINF      = 0.6;    // in sorveglianza rinforzata la soglia scende al 60%
const float    FREQ_RMS_MINIMO   = 2.0;    // la frequenza vale solo se RMS > 2 x rumore (struttura in movimento)

// ---------- Quando parlare (contratto A) ----------
// Passo diverso per ogni nodo: ogni nodo aspetta una finestra (5,12 s) in piu' per ogni numero
// dopo l'1. Nodo 1: +0 s, nodo 2: +5,12 s. Cosi' due nodi che ripartono insieme (dopo un comando o
// una vibrazione comune) non restano "in coppia" e i loro messaggi non si scontrano in aria.
const uint32_t PASSO_IN_PIU_MS     = (uint32_t)(ID_NODO - 1) * DURATA_FINESTRA_MS;
const uint32_t PERIODICO_MS        = (MODO_PROVA ? 60000UL : 600000UL) + PASSO_IN_PIU_MS;  // "sto bene": 1 min (prove) o 10 min
const uint32_t PERIODICO_RINF_MS   = (MODO_PROVA ? 40000UL : 60000UL) + PASSO_IN_PIU_MS;   // in sorveglianza rinforzata
const uint32_t AGGIORNAMENTO_MS    = 60000UL + PASSO_IN_PIU_MS;   // durante un evento lungo: al massimo uno al minuto
const uint32_t AGGIORNAMENTO_RINF_MS = 40000UL + PASSO_IN_PIU_MS; // in sorveglianza rinforzata
const uint32_t CALMA_FINE_MS       = 30000UL;   // 30 s sotto soglia = evento finito
const uint16_t ATTESA_MAX_MS       = 2000;      // attesa casuale prima di trasmettere (0-2 s)
const uint32_t ASCOLTO_MS          = 2000;      // dopo ogni invio: 2 s in ascolto di un comando

// ---------- Regola europea dell'1% (il "salvadanaio" del tempo in aria) ----------
const uint16_t TEMPO_IN_ARIA_MS = 300;          // un messaggio resta in aria circa 0,3 s
const uint32_t CREDITO_MAX_MS   = 36000UL;      // l'1% di un'ora = 36 s di trasmissione
const uint32_t CREDITO_INIZIO_MS = 6000UL;      // all'accensione: 20 messaggi

// ---------- Temperatura (sonda DS18B20) ----------
const uint32_t TEMP_OGNI_MS    = 300000UL;      // una misura ogni 5 minuti (la temperatura cambia piano)
const uint16_t ATTESA_SONDA_MS = 750;           // la sonda impiega fino a 750 ms per misurare (a 12 bit)
