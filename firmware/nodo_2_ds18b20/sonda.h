// =====================================================================
//  SHM-Sync NODO 2 — TEMPERATURA con la sonda DS18B20 (librerie OneWire e DallasTemperature)
//  Una lettura all'accensione e poi ogni 5 minuti.
//  La sonda impiega 750 ms per misurare: non la aspettiamo fermi (perderemmo 75 letture
//  dell'accelerometro). Le diciamo "misura!" e 750 ms dopo ritiriamo il risultato.
//  Se una lettura fallisce si tiene l'ultima temperatura buona; dopo 3 fallimenti
//  di fila (15 minuti) la temperatura non e' piu' valida.
//  Il resto del programma vede solo "temperatura" e "temperaturaValida".
// =====================================================================
#pragma once

OneWire           filoSonda(PIN_SONDA);  // la sonda e' sul pin 4
DallasTemperature sonda(&filoSonda);

float    temperatura          = 0;       // ultima temperatura buona, gradi C
bool     temperaturaValida    = false;   // false = non ne abbiamo una (o e' troppo vecchia)
uint8_t  letturaFallitaDiFila = 0;       // letture fallite una dopo l'altra
uint32_t sondaUltimaMs        = 0;       // quando ho chiesto l'ultima misura
bool     sondaStaMisurando    = false;   // true = abbiamo detto "misura!" e aspettiamo i 750 ms

// Ritira il risultato della misura. Restituisce true se e' andata bene.
bool sondaLeggi() {
  float t = sonda.getTempCByIndex(0);    // la temperatura della prima (e unica) sonda sul filo, gradi C
  // Valore credibile? Fuori da -40..80 ci sono anche i due "codici" della libreria:
  // -127 = sonda staccata, 85 = la sonda si e' appena accesa e non ha ancora misurato
  if (t >= -40 && t <= 80) {
    temperatura = t;
    temperaturaValida = true;
    letturaFallitaDiFila = 0;
    return true;
  }
  letturaFallitaDiFila++;                          // lettura fallita: tengo la temperatura vecchia
  if (letturaFallitaDiFila >= 3) temperaturaValida = false;   // ormai troppo vecchia: non vale piu'
  sonda.begin();                                   // la cerco di nuovo sul filo (magari era staccata)
  return false;
}

// All'accensione: la prima lettura
void sondaCerca() {
  sonda.begin();                         // cerca la sonda sul filo
  sonda.requestTemperatures();           // "misura!" e qui aspetta i 750 ms (all'accensione si puo')
  sondaLeggi();
  sonda.setWaitForConversion(false);     // da ora in poi "misura!" torna subito: il risultato lo ritiriamo dopo
  sondaUltimaMs = millis();
}

void sondaScriviEsito() {
  Serial.println(temperaturaValida ? F("Sonda: trovata.")
                                   : F("Sonda: NON trovata (resistenza da 4,7 kOhm? filo giallo sul pin 4?)."));
}

// Da chiamare continuamente in loop(): ogni 5 minuti una misura, in due tempi
void sondaAggiorna() {
  if (radioInAscolto()) return;          // la radio aspetta un comando: riprovo tra poco

  // 1) Sono passati 5 minuti? "Misura!" (torna subito)
  if (!sondaStaMisurando && millis() - sondaUltimaMs >= TEMP_OGNI_MS) {
    sonda.requestTemperatures();
    sondaUltimaMs = millis();
    sondaStaMisurando = true;
  }

  // 2) Sono passati 750 ms dal "misura!"? Ritiro il risultato
  if (sondaStaMisurando && millis() - sondaUltimaMs >= ATTESA_SONDA_MS) {
    sondaLeggi();
    sondaStaMisurando = false;
  }
}
