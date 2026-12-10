/*
  SHM-Sync — NODO 2, con sonda DS18B20 (solo Arduino UNO R3)
  ==========================================================

  Cosa fa:
    1. legge l'MPU-6050 100 volte al secondo e riempie una finestra di 5,12 secondi;
    2. a finestra piena ne fa il riassunto: vibrazione (RMS e picco), frequenza propria
       con la FFT, 4 bande con filtri digitali, tempo sopra soglia, inclinazione;
    3. all'accensione e poi ogni 5 minuti legge la temperatura dalla sonda DS18B20;
    4. decide quando parlare (il "campanello"): periodico, inizio evento, aggiornamento,
       fine evento; spedisce i 32 byte del contratto A, rispettando l'1% del tempo in aria;
    5. dopo ogni invio ascolta per 2 s: se il gateway ha un comando (contratto D) lo esegue
       (normale, sorveglianza rinforzata per N minuti, stato) e conferma.

  File del programma (le "schede" in alto in Arduino IDE):
    config.h       tutte le impostazioni (numero del nodo e sensore gia' fissati)
    pacchetto.h    contratti A e D: IDENTICO a quello del gateway
    sensore.h      l'MPU-6050
    analisi.h      il riassunto della finestra (FFT, bande)
    radio.h        invio, salvadanaio dell'1%, ascolto dei comandi
    sonda.h        la temperatura
    campanello.h   quando parlare, modo normale o rinforzato
  sensore.h, analisi.h, radio.h, campanello.h e pacchetto.h sono IDENTICI a quelli del nodo 1:
  cambiano solo questo file, config.h e sonda.h (qui la sonda DS18B20, li' il DHT22).

  Collegamenti:
    MPU-6050:  VCC -> 5V, GND -> GND, SCL -> SCL, SDA -> SDA
    DS18B20:   rosso -> 5V, nero -> GND, giallo -> pin 4 (+ 4,7 kOhm tra giallo e 5V)
    E220:      VCC -> 5V, GND -> GND, M0 e M1 -> GND, TXD -> pin 8, AUX -> pin 5,
               RXD <- pin 9 (filo diretto)
  Librerie da installare: arduinoFFT, OneWire, DallasTemperature, MPU6050 (Electronic Cats), EByte LoRa E220
  (da Arduino IDE: Strumenti > Gestione librerie)
  Serial Monitor: 115200 baud
*/

#ifndef ARDUINO_AVR_UNO
#error "Questo programma e' per Arduino UNO R3: selezionate 'Arduino Uno' in alto."
#endif

#include "config.h"            // per primo: tutte le impostazioni

#include <Wire.h>
#include <SoftwareSerial.h>
#include <arduinoFFT.h>
#include <OneWire.h>            // il "filo unico" su cui parla la sonda
#include <DallasTemperature.h>  // i comandi della sonda DS18B20 (misura, leggi la temperatura)

#include "pacchetto.h"
#include "sensore.h"
#include "analisi.h"
#include "radio.h"
#include "sonda.h"             // dopo radio.h: usa radioInAscolto()
#include "campanello.h"

uint32_t ultimaLettura;        // quando ho letto il sensore l'ultima volta (microsecondi)

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  Serial.begin(115200);
  Serial.print(F("=== SHM-Sync NODO ")); Serial.print(ID_NODO); Serial.println(F(" ==="));
  Serial.println(MODO_PROVA ? F("Modo prova: un periodico ogni minuto.")
                            : F("Uso vero: un periodico ogni 10 minuti."));

  sensoreAvvia();              // se non risponde, il programma riprova da solo nel loop()
  sondaCerca();
  sondaScriviEsito();
  radioInizia();
  randomSeed(analogRead(A0) ^ micros());     // attese casuali diverse a ogni accensione

  Serial.println(F("Una riga ogni 5 secondi: RMS, picco, frequenza, % sopra soglia, soglia, rumore, temperatura, modo."));
  ultimaLettura = micros();
}

void loop() {
  radioAggiorna();             // invii in coda, ascolto dei comandi
  sondaAggiorna();             // temperatura, senza fermarsi

  // Sono passati 10 ms dall'ultima lettura? Se no, si torna all'inizio di loop().
  // ("quanto tempo e' passato" funziona anche quando micros() riparte da 0, dopo ~71 minuti)
  if (micros() - ultimaLettura < PERIODO_LETTURA_US) return;
  ultimaLettura += PERIODO_LETTURA_US;   // +10 ms esatti: i piccoli ritardi non si sommano

  float acc[3];
  sensoreLeggi(acc);

  if (analisiAggiungi(acc)) {  // finestra piena
    Finestra f;
    analisiCalcola(f);
    // Controllo del sensore, una volta per finestra: c'e' ancora e ha la portata giusta?
    // (la libreria non dice quando una lettura fallisce: un sensore staccato lo scopriamo qui)
    f.errori = !sensoreImpostazioniOk();
    if (f.errori) sensoreRiavvia(F("il sensore non risponde o ha perso le impostazioni"));
    campanelloNuovaFinestra(f);   // il messaggio parte con "errore sensore" se f.errori e' vero
    ultimaLettura = micros();     // i calcoli hanno preso qualche decina di ms: si riparte da adesso
  }
}
