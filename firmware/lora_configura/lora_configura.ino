/*
  SHM-Sync — Configurazione del modulo LoRa E220 per il progetto (solo UNO R4 WiFi)
  ================================================================================

  Cosa fa:
    1. legge le impostazioni attuali del modulo e le stampa;
    2. se sono diverse da quelle del progetto, scrive quelle del progetto
       (in modo permanente: restano anche da spento);
    3. rilegge e controlla che siano state salvate;
    4. mette a zero la chiave segreta. Deve essere uguale su tutti i moduli, altrimenti non si
       capiscono. Non si puo' rileggere: per questo si scrive sempre.

  Impostazioni del progetto (regole europee per la banda 868 MHz):
    - canale 18  -> 868,125 MHz   (banda libera 868,0-868,6 MHz)
    - potenza 13 dBm (20 mW)      (limite di legge: 25 mW)
    - velocita' radio 2,4 kbps     (la piu' robusta, portata massima)
    - indirizzo 0x0000, trasmissione trasparente
    - byte RSSI attivo: dopo ogni messaggio ricevuto il modulo aggiunge
      la potenza del segnale (serve al gateway per la diagnostica dei nodi)
    - ascolto prima di parlare (LBT) SPENTO. Il 15/11 e' stato provato acceso (il modulo
      controlla che il canale sia libero prima di trasmettere), ma con quello acceso le
      risposte dei nodi ai comandi si perdevano: rispento per verificare se e' lui la causa.

  Va eseguito UNA volta per OGNI modulo.
  Comandi del manuale Ebyte, senza librerie:
    lettura   C1 00 06            -> risposta C1 00 06 + 6 byte
    scrittura C0 00 06 + 6 byte   -> risposta C1 00 06 + 6 byte
    chiave    C0 06 02 00 00      -> risposta C1 06 02 00 00

  Collegamenti:
    E220 VCC -> 5V      E220 GND -> GND
    E220 RXD -> pin 1 (TX)     E220 TXD -> pin 0 (RX)
    E220 AUX -> pin 2   E220 M0 -> pin 7   E220 M1 -> pin 6
  Antenna sempre avvitata prima di dare corrente!
  Serial Monitor: 115200 baud
*/

#ifndef ARDUINO_UNOWIFIR4
#error "Questo programma funziona solo su Arduino UNO R4 WiFi: selezionatela in alto."
#endif

// ===================== PIEDINI =====================

const uint8_t PIN_AUX = 2;   // il modulo dice "sono pronto" (1) o "sono occupato" (0)
const uint8_t PIN_M0  = 7;   // M0 e M1 scelgono la modalita' del modulo
const uint8_t PIN_M1  = 6;

#define LORA Serial1         // pin 0 e 1 (Serial e' l'USB verso il computer)

// ===================== IMPOSTAZIONI DEL PROGETTO =====================
// I 6 registri del modulo, nell'ordine del manuale (indirizzi 00..05).

const uint8_t CONFIG_PROGETTO[6] = {
  0x00,   // 00 ADDH: indirizzo, byte alto
  0x00,   // 01 ADDL: indirizzo, byte basso
  0x62,   // 02 REG0: seriale 9600 baud 8N1 (011 00) + radio 2,4 kbps (010)
  0x02,   // 03 REG1: pacchetti da 200 byte (00), misura rumore spenta (0), potenza 13 dBm (10)
  18,     // 04 REG2: canale 18 -> 850,125 + 18 = 868,125 MHz
  0x80    // 05 REG3: byte RSSI attivo (1), trasparente (0), ascolto prima di parlare spento (bit 4 = 0)
          //          15/11: provato acceso (0x90), ma le risposte ai comandi si perdevano: rispento per verificare
};

// ===================== FUNZIONI DI BASE =====================

// Aspetta che il modulo sia pronto (AUX = 1), al massimo "attesaMax" ms.
bool aspettaPronto(uint32_t attesaMax) {
  uint32_t inizio = millis();
  while (digitalRead(PIN_AUX) == LOW) {
    if (millis() - inizio > attesaMax) return false;
  }
  delay(2);   // il manuale consiglia 2 ms dopo che AUX torna a 1
  return true;
}

// Sceglie la modalita': 0 = normale (trasmette e riceve), 3 = configurazione
void impostaModalita(uint8_t modo) {
  aspettaPronto(1000);
  digitalWrite(PIN_M0, (modo == 1 || modo == 3) ? HIGH : LOW);
  digitalWrite(PIN_M1, (modo == 2 || modo == 3) ? HIGH : LOW);
  delay(10);
  aspettaPronto(1000);
}

void svuotaRicezione() {
  while (LORA.available()) LORA.read();
}

// Aspetta la risposta "C1 00 06 + 6 byte" e la copia in "registri".
bool riceviRisposta(uint8_t *registri) {
  uint8_t risposta[9];
  uint8_t ricevuti = 0;
  uint32_t t0 = millis();
  while (ricevuti < 9 && millis() - t0 < 1000) {
    if (LORA.available()) risposta[ricevuti++] = LORA.read();
  }
  if (ricevuti < 9) {
    Serial.print(F("  ricevuti solo ")); Serial.print(ricevuti); Serial.println(F(" byte su 9"));
    return false;
  }
  if (risposta[0] == 0xFF) {
    Serial.println(F("  il modulo risponde 'comando non valido' (FF FF FF)"));
    return false;
  }
  if (risposta[0] != 0xC1 || risposta[1] != 0x00 || risposta[2] != 6) {
    Serial.println(F("  risposta con intestazione inattesa"));
    return false;
  }
  for (uint8_t i = 0; i < 6; i++) registri[i] = risposta[3 + i];
  return true;
}

// Legge i registri 00..05.
bool leggiConfig(uint8_t *registri) {
  svuotaRicezione();
  uint8_t comando[3] = {0xC1, 0x00, 6};
  LORA.write(comando, 3);
  return riceviRisposta(registri);
}

// Scrive i registri 00..05 in modo permanente (comando C0).
bool scriviConfig(const uint8_t *nuovi) {
  svuotaRicezione();
  uint8_t comando[9] = {0xC0, 0x00, 6};
  for (uint8_t i = 0; i < 6; i++) comando[3 + i] = nuovi[i];
  LORA.write(comando, 9);
  uint8_t eco[6];
  if (!riceviRisposta(eco)) return false;
  aspettaPronto(1000);   // il modulo salva in memoria: aspettiamo che finisca
  return true;
}

// Mette a zero la chiave segreta (registri 06 e 07, in modo permanente).
bool scriviChiaveZero() {
  svuotaRicezione();
  uint8_t comando[5] = {0xC0, 0x06, 2, 0x00, 0x00};
  LORA.write(comando, 5);

  uint8_t risposta[5];
  uint8_t ricevuti = 0;
  uint32_t t0 = millis();
  while (ricevuti < 5 && millis() - t0 < 1000) {
    if (LORA.available()) risposta[ricevuti++] = LORA.read();
  }
  aspettaPronto(1000);   // il modulo salva in memoria: aspettiamo che finisca
  return ricevuti == 5 && risposta[0] == 0xC1 && risposta[1] == 0x06 && risposta[2] == 2;
}

bool configUguale(const uint8_t *a, const uint8_t *b) {
  for (uint8_t i = 0; i < 6; i++) if (a[i] != b[i]) return false;
  return true;
}

// ===================== STAMPA DELLE IMPOSTAZIONI =====================

void stampaImpostazioni(const uint8_t *r) {
  const uint32_t baud[8]      = {1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200};
  const float velocitaAria[8] = {2.4, 2.4, 2.4, 4.8, 9.6, 19.2, 38.4, 62.5};
  const uint8_t potenza[4]    = {22, 17, 13, 10};

  Serial.print(F("  Registri grezzi:        "));
  for (uint8_t i = 0; i < 6; i++) {
    if (r[i] < 0x10) Serial.print('0');
    Serial.print(r[i], HEX); Serial.print(' ');
  }
  Serial.println();
  Serial.print(F("  Indirizzo:              0x")); Serial.println((r[0] << 8) | r[1], HEX);
  Serial.print(F("  Velocita' seriale:      ")); Serial.print(baud[r[2] >> 5]); Serial.println(F(" baud"));
  Serial.print(F("  Velocita' radio:        ")); Serial.print(velocitaAria[r[2] & 0x07], 1); Serial.println(F(" kbps"));
  Serial.print(F("  Potenza:                ")); Serial.print(potenza[r[3] & 0x03]); Serial.println(F(" dBm"));
  Serial.print(F("  Canale:                 ")); Serial.print(r[4]);
  Serial.print(F(" -> ")); Serial.print(850.125 + r[4], 3); Serial.println(F(" MHz"));
  Serial.print(F("  Byte RSSI:              ")); Serial.println((r[5] & 0x80) ? F("attivo") : F("spento"));
  Serial.print(F("  Trasmissione:           ")); Serial.println((r[5] & 0x40) ? F("fissa") : F("trasparente"));
  Serial.print(F("  Ascolto prima di parlare: ")); Serial.println((r[5] & 0x10) ? F("acceso") : F("spento"));

  float frequenza = 850.125 + r[4];
  bool bandaOk   = (frequenza >= 868.0 && frequenza <= 868.6);
  bool potenzaOk = (potenza[r[3] & 0x03] <= 14);
  Serial.print(F("  Regole europee:         "));
  if (bandaOk && potenzaOk) Serial.println(F("rispettate"));
  else {
    if (!bandaOk)   Serial.print(F("frequenza fuori banda 868,0-868,6 MHz  "));
    if (!potenzaOk) Serial.print(F("potenza oltre 25 mW"));
    Serial.println();
  }
}

// ===================== PROGRAMMA PRINCIPALE =====================

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}

  pinMode(PIN_AUX, INPUT);
  pinMode(PIN_M0, OUTPUT);
  pinMode(PIN_M1, OUTPUT);
  LORA.begin(9600);   // in configurazione il modulo parla sempre a 9600 baud, 8N1

  Serial.println(F("=== Configurazione modulo LoRa E220 per SHM-Sync ==="));

  Serial.print(F("Attendo che il modulo sia pronto (AUX)... "));
  Serial.println(aspettaPronto(2000) ? F("ok") : F("NO: controllate VCC, GND e il filo AUX (pin 2)"));

  impostaModalita(3);

  // 1. Lettura delle impostazioni attuali
  uint8_t attuali[6];
  Serial.println(F("1) Impostazioni ATTUALI:"));
  if (!leggiConfig(attuali)) {
    Serial.println(F("ERRORE: il modulo non risponde. Controllate:"));
    Serial.println(F("  - RXD sul pin 1 (TX) e TXD sul pin 0 (RX): incrociati?"));
    Serial.println(F("  - M0 sul pin 7, M1 sul pin 6, VCC su 5V, GND su GND"));
    impostaModalita(0);
    return;
  }
  stampaImpostazioni(attuali);

  // 2. Scrittura, solo se serve
  if (configUguale(attuali, CONFIG_PROGETTO)) {
    Serial.println(F("2) Il modulo ha gia' le impostazioni del progetto: non scrivo niente."));
  } else {
    Serial.println(F("2) Scrivo le impostazioni del PROGETTO..."));
    if (!scriviConfig(CONFIG_PROGETTO)) {
      Serial.println(F("ERRORE: scrittura non confermata dal modulo."));
      impostaModalita(0);
      return;
    }

    // 3. Rilettura di controllo
    uint8_t verifica[6];
    Serial.println(F("3) Rileggo per controllo:"));
    if (leggiConfig(verifica) && configUguale(verifica, CONFIG_PROGETTO)) {
      stampaImpostazioni(verifica);
      Serial.println(F("Impostazioni salvate correttamente."));
    } else {
      Serial.println(F("ERRORE: le impostazioni rilette non corrispondono."));
    }
  }

  // 4. Chiave segreta: uguale su tutti i moduli
  Serial.println(scriviChiaveZero() ? F("Chiave segreta: a zero.")
                                    : F("ERRORE: la chiave segreta non e' stata confermata dal modulo."));

  impostaModalita(0);
  Serial.println(F("Modulo rimesso in modalita' normale. Fine."));
}

void loop() {
  // Niente da fare: la configurazione avviene una volta sola. Per ripeterla premete RESET.
}
