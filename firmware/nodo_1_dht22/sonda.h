// =====================================================================
//  SHM-Sync NODO 1 — TEMPERATURA con il DHT22 (libreria DHTNEW)
//  Una lettura all'accensione e poi ogni 5 minuti (dura circa 5 ms).
//  Se una lettura fallisce si tiene l'ultima temperatura buona; dopo 3 fallimenti
//  di fila (15 minuti) la temperatura non e' piu' valida.
//  Il resto del programma vede solo "temperatura" e "temperaturaValida".
// =====================================================================
#pragma once

DHTNEW dht(PIN_SONDA);                   // il DHT22 e' sul pin 4

float    temperatura          = 0;       // ultima temperatura buona, gradi C
bool     temperaturaValida    = false;   // false = non ne abbiamo una (o e' troppo vecchia)
uint8_t  letturaFallitaDiFila = 0;       // letture fallite una dopo l'altra
uint32_t sondaUltimaMs        = 0;       // quando ho letto l'ultima volta

// Una lettura. Restituisce true se e' andata bene.
bool dhtLeggi() {
  if (dht.read() == DHTLIB_OK) {                  // il sensore ha risposto
    float t = dht.getTemperature();               // gradi C (l'umidita' non ci serve)
    if (t >= -40 && t <= 80) {                    // ed e' un valore credibile (scala del DHT22)
      temperatura = t;
      temperaturaValida = true;
      letturaFallitaDiFila = 0;
      return true;
    }
  }
  letturaFallitaDiFila++;                          // lettura fallita: tengo la temperatura vecchia
  if (letturaFallitaDiFila >= 3) temperaturaValida = false;   // ormai troppo vecchia: non vale piu'
  return false;
}

// All'accensione: la prima lettura
void sondaCerca() {
  dht.setType(22);                       // diciamo noi che e' un DHT22
  delay(AVVIO_DHT_MS);                   // il sensore vuole 2 s dopo l'accensione
  dhtLeggi();
  sondaUltimaMs = millis();
}

void sondaScriviEsito() {
  Serial.println(temperaturaValida ? F("DHT22: trovato.")
                                   : F("DHT22: NON risponde (\"out\" sul pin 4? \"+\" al 5V e \"-\" a GND?)."));
}

// Da chiamare continuamente in loop(): ogni 5 minuti una lettura
void sondaAggiorna() {
  if (millis() - sondaUltimaMs < TEMP_OGNI_MS) return;   // non sono ancora passati 5 minuti
  if (radioInAscolto()) return;          // la radio aspetta un comando: riprovo tra poco
  sondaUltimaMs = millis();
  dhtLeggi();
}
