// =====================================================================
//  SHM-Sync gateway — RADIO (modulo LoRa A, sulla seriale Serial1: pin 0 e 1)
//  Usa la libreria "EByte LoRa E220" (la stessa del laboratorio LoRa del prof) per
//  avviare il modulo e per trasmettere i comandi (con e220.sendMessage, in comandi.h).
//  I pacchetti in arrivo si leggono con Serial1.readBytes(): la funzione di ricezione della
//  libreria, dopo un pacchetto, butta via tutto il resto, e se due nodi parlano mentre il
//  gateway e' occupato (es. col Wi-Fi) il secondo pacchetto andrebbe perso.
//  Il modulo consegna: i 32 byte del pacchetto + 1 byte RSSI (forza del segnale).
// =====================================================================
#pragma once
#include <LoRa_E220.h>

LoRa_E220 e220(&Serial1, PIN_AUX, PIN_M0, PIN_M1);   // il modulo: seriale, AUX, M0, M1

// Cosa fare di un pacchetto completo: lo decide gateway.ino (la funzione e' scritta li')
void gestorePacchetto(const uint8_t *dati, int16_t rssiDbm);

// Contatori (finiscono nel messaggio di stato del gateway)
uint32_t pacchettiRicevuti = 0;   // validi
uint32_t pacchettiScartati = 0;   // rovinati o pezzi di messaggio

const uint8_t RADIO_PASSO = PACCHETTO_LUNGHEZZA + 1;   // 32 byte + 1 byte RSSI

int      radioByteVisti = 0;      // byte in attesa al giro precedente
uint32_t radioByteDaMs  = 0;      // da quando sono fermi a quel numero

// Avvia il modulo in modalita' normale (M0 = 0, M1 = 0): trasmette e riceve
void radioInizia() {
  bool pronto = e220.begin();     // apre Serial1 a 9600, imposta M0/M1, aspetta AUX
  Serial.println(pronto ? F("Radio: modulo LoRa pronto, in ascolto.")
                        : F("Radio: ATTENZIONE, il modulo non risponde (controllate VCC, GND, AUX)."));
}

// Da chiamare continuamente in loop(): consegna i pacchetti completi a gestorePacchetto().
void radioControlla() {
  // Un pacchetto completo sono 33 byte. Se il gateway era occupato ne possono essere
  // arrivati piu' di uno: si leggono uno alla volta.
  while (Serial1.available() >= RADIO_PASSO) {
    uint8_t p[RADIO_PASSO];
    Serial1.readBytes(p, RADIO_PASSO);
    int16_t rssi = -(256 - (int16_t)p[PACCHETTO_LUNGHEZZA]);   // formula del manuale del modulo
    gestorePacchetto(p, rssi);                                 // il controllo (CRC) lo fa gateway.ino
  }

  // Pezzi di messaggio (disturbi): se restano meno di 33 byte fermi per 1 secondo, si buttano
  int n = Serial1.available();
  if (n != radioByteVisti) {                 // e' arrivato qualcosa: si riparte a contare
    radioByteVisti = n;
    radioByteDaMs  = millis();
  } else if (n > 0 && millis() - radioByteDaMs > 1000) {
    while (Serial1.available()) Serial1.read();
    radioByteVisti = 0;
    pacchettiScartati++;
    Serial.print(F("Radio: scartato un pezzo di messaggio (")); Serial.print(n); Serial.println(F(" byte)"));
  }
}
