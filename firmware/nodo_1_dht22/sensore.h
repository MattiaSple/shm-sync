// =====================================================================
//  SHM-Sync nodo — SENSORE MPU-6050 (scheda GY-521)
//  Usa la libreria "MPU6050" di Electronic Cats (la continuazione della storica I2Cdevlib).
//  Scelta per la memoria: la libreria Adafruit, provata prima, lasciava troppa poca RAM alla UNO
//  (2 KB in tutto) e il nodo si riavviava; questa ne usa molta meno.
//  Libreria da installare: MPU6050 (di Electronic Cats).
// =====================================================================
#pragma once
#include <MPU6050.h>

MPU6050 mpu;                          // l'oggetto che rappresenta il sensore (indirizzo 0x68)

const float LSB_PER_G = 8192.0;       // con portata +-4 g, il numero 8192 vale 1 g (dal manuale del sensore)
const float G         = 9.81;         // 1 g in m/s^2

// Il sensore c'e' ("ci sei? sei un MPU-6050?") e ha la portata +-4 g?
// Se e' staccato o si e' riavviato da solo (calo di tensione) la risposta e' no -> false.
bool sensoreImpostazioniOk() {
  return mpu.testConnection() && mpu.getFullScaleAccelRange() == MPU6050_ACCEL_FS_4;
}

// Prepara i fili SDA/SCL (libreria Wire), accende il sensore e gli da' le nostre 3 impostazioni.
// Restituisce true se il sensore risponde e ha tenuto la portata giusta.
bool sensoreAvvia() {
  Wire.begin();
  Wire.setClock(400000);              // I2C veloce: la lettura dura meno
  Wire.setWireTimeout(3000, true);    // se i fili si bloccano, dopo 3 ms Wire si arrende e si sblocca da sola
  mpu.initialize();                               // sveglia il sensore
  mpu.setRate(9);                                 // 1000 / (1 + 9) = 100 misure al secondo
  mpu.setDLPFMode(MPU6050_DLPF_BW_42);            // filtro interno: taglia sopra i ~44 Hz
  mpu.setFullScaleAccelRange(MPU6050_ACCEL_FS_4); // portata +-4 g
  bool ok = sensoreImpostazioniOk();              // ricontrollo: risponde e ha salvato la portata?
  Serial.println(ok ? F("Sensore: impostato (100 misure/s, filtro 44 Hz, +-4 g).")
                    : F("Sensore: NON risponde (controlla i fili SDA/SCL)."));
  return ok;
}

// Legge X, Y, Z e li converte in m/s^2.
// La libreria non dice se la lettura e' fallita: un sensore staccato lo scopre
// sensoreImpostazioniOk() a fine finestra (file principale).
void sensoreLeggi(float acc[3]) {
  int16_t x, y, z;                    // numeri "grezzi" del sensore
  mpu.getAcceleration(&x, &y, &z);
  acc[0] = x / LSB_PER_G * G;         // grezzo -> g -> m/s^2
  acc[1] = y / LSB_PER_G * G;
  acc[2] = z / LSB_PER_G * G;
}

// Spegne il collegamento e rifa' tutto come all'accensione (se non va, si riprova alla prossima finestra)
void sensoreRiavvia(const __FlashStringHelper *motivo) {
  Serial.print(F("ATTENZIONE: ")); Serial.print(motivo); Serial.println(F(". Riavvio il sensore."));
  Wire.end();
  sensoreAvvia();
}
