// =====================================================================
//  SHM-Sync nodo — IL "CAMPANELLO": QUANDO PARLARE (contratto A)
//  Dopo ogni finestra decide se mandare un messaggio:
//    periodico      ogni tanto, per dire "sto bene" (riassunto dall'ultimo messaggio)
//    inizio evento  appena la vibrazione supera la soglia
//    aggiornamento  durante un evento lungo, al massimo uno al minuto
//    fine evento    dopo 30 s di calma, con il riassunto e la durata dell'evento
//    risposta       quando arriva un comando dal gateway (contratto D)
//  La soglia segue il rumore di fondo: 3 volte il rumore, mai sotto 0,02 m/s^2.
//  In sorveglianza rinforzata la soglia scende e il nodo parla piu' spesso.
// =====================================================================
#pragma once

// ===================== IL RIASSUNTO DI PIU' FINESTRE =====================
// Per non tenere in memoria tutte le finestre si tengono solo le somme.
// Ne bastano due: "dall'ultimo messaggio" (per periodico e aggiornamento) ed "evento intero".

struct Aggregato {
  uint16_t n;                  // finestre sommate
  float    sommaRms, piccoMax;
  float    sommaBanda[4];
  uint32_t sommaSopra;         // 32 bit: con 16 un evento oltre i 56 minuti farebbe traboccare la somma
  uint8_t  nFreq;              // finestre con una frequenza affidabile
  float    sommaFreq;
  bool     errori;
};

Aggregato aggUltimo;           // dall'ultimo messaggio
Aggregato aggEvento;           // dall'inizio dell'evento in corso

void aggAzzera(Aggregato &a) {
  memset(&a, 0, sizeof(a));
}

void aggAggiungi(Aggregato &a, const Finestra &f, bool freqValida) {
  a.n++;
  a.sommaRms += f.rms;
  if (f.picco > a.piccoMax) a.piccoMax = f.picco;
  for (uint8_t b = 0; b < 4; b++) a.sommaBanda[b] += f.banda[b];
  a.sommaSopra += f.sopraPct;
  if (f.errori) a.errori = true;
  if (freqValida) {
    a.sommaFreq += f.freq;
    a.nFreq++;
  }
}

// Frequenza del riassunto: la media delle finestre con una frequenza affidabile.
// -1 = nessuna finestra affidabile.
float aggFrequenza(const Aggregato &a) {
  if (a.nFreq == 0) return -1;
  return a.sommaFreq / a.nFreq;
}

// ===================== LO STATO DEL NODO =====================

float    rumoreFondo    = RUMORE_INIZIALE;  // vibrazione tipica a riposo (m/s^2)
uint32_t finestreQuiete = 0;                // finestre tranquille viste finora
uint32_t nFinestre      = 0;
uint16_t seq            = 0;                // numero progressivo dei messaggi

bool     inEvento = false;
uint32_t inizioEventoMs = 0, ultimoSopraMs = 0, ultimoAggiornamentoMs = 0, ultimoPeriodicoMs = 0;

bool     rinforzato = false;                // sorveglianza rinforzata
uint32_t rinforzatoDaMs = 0;                // quando e' cominciata la sorveglianza rinforzata
uint32_t rinforzatoPerMs = 0;               // quanto deve durare

int16_t  ultimoNumeroComando = -1;          // numero dell'ultimo comando ricevuto (-1 = nessuno finora)
uint8_t  ultimoCodice = 0, ultimiMinuti = 0; // tipo e minuti dell'ultimo comando ricevuto

Finestra ultimaFinestra;                    // la finestra piu' recente (inclinazione, risposta ai comandi)

float sogliaAttuale() {
  float s = MOLTIPLICA_SOGLIA * rumoreFondo;
  if (s < SOGLIA_MINIMA) s = SOGLIA_MINIMA;
  return rinforzato ? s * FATTORE_RINF : s;
}

// ===================== PREPARARE UN MESSAGGIO =====================

void invia(uint8_t tipo, const Aggregato &a, uint16_t durata) {
  MisuraNodo m = {};
  m.tipo = tipo;
  m.nodo = ID_NODO;
  m.seq  = seq++;
  if (a.n > 0) {
    m.rms   = a.sommaRms / a.n;
    m.picco = a.piccoMax;
    for (uint8_t b = 0; b < 4; b++) m.banda[b] = a.sommaBanda[b] / a.n;
    m.sopraSogliaPct = a.sommaSopra / a.n;
  }
  float f = aggFrequenza(a);
  m.freq  = (f > 0) ? f : 0;
  m.roll  = ultimaFinestra.roll;            // l'inclinazione cambia lentissimamente: basta l'ultima
  m.pitch = ultimaFinestra.pitch;
  m.temp  = temperaturaValida ? temperatura : 0;
  m.durataS = durata;
  m.attesaS = 0;                            // la scrive radio.h al momento dell'invio

  m.stato = 0;
  if (f <= 0)                             m.stato |= STATO_FREQ_NON_AFFIDABILE;
  if (a.errori)                           m.stato |= STATO_ERRORE_SENSORE;
  if (!temperaturaValida)                 m.stato |= STATO_TEMP_NON_VALIDA;
  if (inEvento && tipo != FINE_EVENTO)    m.stato |= STATO_EVENTO_IN_CORSO;
  if (rinforzato)                         m.stato |= STATO_RINFORZATO;

  radioProgramma(m);

  Serial.print(F(">> messaggio ")); Serial.print(nomeTipo(tipo));
  Serial.print(F(" n.")); Serial.print(m.seq);
  Serial.print(F(": RMS ")); Serial.print(m.rms, 3);
  Serial.print(F(" freq "));
  if (f > 0) Serial.print(f, 2); else Serial.print(F("--"));
  if (tipo == FINE_EVENTO) { Serial.print(F(" durata ")); Serial.print(durata); Serial.print(F(" s")); }
  Serial.println();
}

// Un messaggio fatto da una sola finestra (inizio evento, risposta a un comando)
void inviaFinestra(uint8_t tipo, const Finestra &f, bool freqValida, uint16_t durata) {
  Aggregato a;
  aggAzzera(a);
  aggAggiungi(a, f, freqValida);
  invia(tipo, a, durata);
}

// ===================== I COMANDI DAL GATEWAY =====================

void comandoRicevuto(const Comando &c) {
  // Se la conferma si e' persa, il gateway rimanda lo stesso comando: lo eseguiamo una volta sola.
  // Una copia vera e' uguale in tutto (numero, tipo, minuti): se cambia anche solo una cosa
  // e' un comando nuovo (per esempio dopo un riavvio del gateway) e va eseguito
  bool ripetuto = (c.numero == ultimoNumeroComando) && (c.codice == ultimoCodice) && (c.minuti == ultimiMinuti);
  ultimoNumeroComando = c.numero;
  ultimoCodice = c.codice;
  ultimiMinuti = c.minuti;

  Serial.print(F("COMANDO ricevuto: ")); Serial.print(nomeComando(c.codice));
  if (c.codice == CMD_RINFORZATO) { Serial.print(' '); Serial.print(c.minuti); Serial.print(F(" min")); }
  Serial.print(F(" (n.")); Serial.print(c.numero); Serial.println(ripetuto ? F(", ripetuto)") : F(")"));

  if (!ripetuto) {
    if (c.codice == CMD_RINFORZATO) {
      rinforzato = true;
      rinforzatoDaMs  = millis();
      rinforzatoPerMs = c.minuti * 60000UL;
    } else if (c.codice == CMD_NORMALE) {
      rinforzato = false;
    }
    // CMD_STATO: non cambia niente, basta la risposta qui sotto
  }

  // Conferma: un messaggio "risposta_comando" con le misure della finestra piu' recente e, nei
  // byte 26-27, numero e codice del comando (cosi' il gateway sa quale comando e' arrivato).
  // Una finestra c'e' sempre: il nodo ascolta i comandi solo dopo aver spedito un messaggio,
  // e il primo messaggio parte alla fine della prima finestra.
  uint16_t numeroECodice = ((uint16_t)c.numero << 8) | c.codice;
  inviaFinestra(RISPOSTA_COMANDO, ultimaFinestra, false, numeroECodice);
}

// ===================== DOPO OGNI FINESTRA =====================

void campanelloNuovaFinestra(const Finestra &f) {
  uint32_t adesso = millis();
  nFinestre++;
  ultimaFinestra = f;

  // La sorveglianza rinforzata finisce da sola: se il comando "normale" si perde, nessun danno
  if (rinforzato && adesso - rinforzatoDaMs >= rinforzatoPerMs) {
    rinforzato = false;
    Serial.println(F("Sorveglianza rinforzata finita: torno al modo normale."));
  }

  float soglia = sogliaAttuale();
  bool  sopra  = f.rms > soglia;
  // Frequenza affidabile: la struttura si muove davvero (RMS > 2 x rumore) e il picco e' tra 0,5 e 12 Hz
  // (sotto e' una deriva lenta, non una vibrazione)
  bool  freqValida = !f.errori && f.rms > FREQ_RMS_MINIMO * rumoreFondo && f.freq >= FREQ_MIN && f.freq <= FREQ_MAX;

  // Rumore di fondo: si impara solo dalle finestre tranquille. All'inizio e' una media semplice,
  // poi una media "che dimentica piano" (circa un'ora di memoria).
  if (!inEvento && !sopra && !f.errori) {
    finestreQuiete++;
    uint32_t peso = (finestreQuiete < FINESTRE_RUMORE) ? finestreQuiete : FINESTRE_RUMORE;
    rumoreFondo += (f.rms - rumoreFondo) / peso;
  }

  if (!inEvento) {
    if (sopra) {                                           // comincia un evento
      inEvento = true;
      inizioEventoMs = adesso - DURATA_FINESTRA_MS;        // l'evento e' cominciato durante questa finestra
      ultimoSopraMs = adesso;
      ultimoAggiornamentoMs = adesso;
      aggAzzera(aggEvento);
      aggAggiungi(aggEvento, f, freqValida);
      aggAzzera(aggUltimo);                                // da qui conta "dall'inizio evento"
      inviaFinestra(INIZIO_EVENTO, f, freqValida, 0);
    } else {
      aggAggiungi(aggUltimo, f, freqValida);
      uint32_t periodo = rinforzato ? PERIODICO_RINF_MS : PERIODICO_MS;
      if (nFinestre == 1 || adesso - ultimoPeriodicoMs >= periodo) {   // "sto bene" (e subito all'accensione)
        invia(PERIODICO, aggUltimo, 0);
        aggAzzera(aggUltimo);
        ultimoPeriodicoMs = adesso;
      }
    }
  } else {
    aggAggiungi(aggEvento, f, freqValida);
    aggAggiungi(aggUltimo, f, freqValida);
    if (sopra) ultimoSopraMs = adesso;

    if (adesso - ultimoSopraMs >= CALMA_FINE_MS) {         // 30 s di calma: evento finito
      uint16_t durata = (ultimoSopraMs - inizioEventoMs + 500) / 1000;
      inEvento = false;
      invia(FINE_EVENTO, aggEvento, durata);
      aggAzzera(aggUltimo);
      ultimoPeriodicoMs = adesso;                          // il prossimo periodico tra un periodo
    } else {
      uint32_t periodo = rinforzato ? AGGIORNAMENTO_RINF_MS : AGGIORNAMENTO_MS;
      if (adesso - ultimoAggiornamentoMs >= periodo) {     // evento lungo: aggiornamento
        invia(AGGIORNAMENTO, aggUltimo, 0);
        aggAzzera(aggUltimo);
        ultimoAggiornamentoMs = adesso;
      }
    }
  }

  sogliaEvento = sogliaAttuale();                          // per contare il tempo sopra soglia nella prossima finestra
  digitalWrite(LED_BUILTIN, inEvento ? HIGH : LOW);        // LED acceso = evento in corso

  // Una riga per finestra sul Serial Monitor
  Serial.print('['); Serial.print(nFinestre); Serial.print(F("] RMS ")); Serial.print(f.rms, 3);
  Serial.print(F(" picco ")); Serial.print(f.picco, 3);
  Serial.print(F(" freq "));
  if (freqValida) { Serial.print(f.freq, 2); Serial.print(F(" Hz")); } else Serial.print(F("--"));
  Serial.print(F(" sopra ")); Serial.print(f.sopraPct); Serial.print('%');
  Serial.print(F(" | soglia ")); Serial.print(soglia, 3);
  Serial.print(F(" rumore ")); Serial.print(rumoreFondo, 3);
  Serial.print(F(" | T "));
  if (temperaturaValida) Serial.print(temperatura, 1); else Serial.print(F("--"));
  Serial.print(F(" | ")); Serial.print(inEvento ? F("EVENTO ") : F(""));
  Serial.println(rinforzato ? F("rinforzato") : F("normale"));
}
