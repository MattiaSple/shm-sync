// =====================================================================
//  SHM-Sync nodo — ANALISI DELLA FINESTRA (5,12 s)
//  A ogni lettura (100 al secondo): vibrazione dei 3 assi, picco, tempo sopra soglia,
//  le 4 bande con filtri digitali. Ogni 4 letture: un valore dell'asse X (i 64 della
//  seconda meta' della finestra vanno alla FFT).
//  A finestra piena: il riassunto (RMS, picco, frequenza, inclinazione, bande, % sopra soglia).
// =====================================================================
#pragma once

// Il riassunto di una finestra
struct Finestra {
  float   rms;          // vibrazione efficace dei 3 assi insieme, m/s^2
  float   picco;        // la scossa piu' forte della finestra, m/s^2
  float   freq;         // la frequenza piu' forte (asse X), Hz
  float   roll, pitch;  // inclinazione, gradi
  float   banda[4];     // vibrazione nelle 4 bande (asse X), m/s^2: lenta, media, veloce, molto veloce
  uint8_t sopraPct;     // percentuale di letture sopra la soglia di evento
  bool    errori;       // il sensore non ha passato il controllo di fine finestra (lo scrive il file principale)
};

float sogliaEvento = SOGLIA_MINIMA;   // la aggiorna campanello.h dopo ogni finestra

// ===================== I VALORI PER LA FFT =====================
// La libreria arduinoFFT vuole due elenchi: parte reale (i valori) e parte immaginaria (zeri).
// Con tutti i 128 valori servirebbero 2 x 128 float = 1024 byte: troppi per la UNO (2048 in tutto).
// Usiamo gli ultimi 64 valori (2,56 s): 2 x 64 float = 512 byte. Si perde un po' di finezza
// (una casella ogni 0,39 Hz invece di 0,195), ma la parabola della libreria la recupera.

const uint8_t N_FFT = N_VALORI / 2;    // 64
float vReale[N_FFT];                   // i valori (dopo la FFT: l'intensita' di ogni frequenza)
float vImmag[N_FFT];                   // parte immaginaria: zeri prima della FFT
ArduinoFFT<float> FFT(vReale, vImmag, N_FFT, FREQ_CAMP);

uint8_t nValori = 0;                   // valori gia' nella finestra
uint8_t nMedia  = 0;                   // letture sommate per il valore in corso
float   sommaX4 = 0;                   // somma delle letture dell'asse X per il valore in corso

// ===================== LE SOMME SULLE LETTURE A 100 AL SECONDO =====================
// Lavoriamo sulla differenza dalla media della finestra precedente (il "riferimento"):
// numeri piccoli = calcoli piu' precisi con i float.

float    riferimento[3] = {0, 0, 0};
bool     primaLettura   = true;
float    somma[3]       = {0, 0, 0};   // somma delle differenze, per asse
float    sommaQuad[3]   = {0, 0, 0};   // somma dei quadrati delle differenze, per asse
float    piccoMax       = 0;
uint16_t nLetture = 0, nSopra = 0;

// ===================== I 4 FILTRI DELLE BANDE (asse X) =====================
// Filtri digitali "biquad" di 2° ordine. Coefficienti calcolati con le formule standard
// (R. Bristow-Johnson) per 100 letture al secondo: passa-banda centrati su radice(f1 x f2)
// con Q = centro / (f2 - f1), e un passa-alto a 25 Hz per l'ultima banda.
// I bordi sono "morbidi": le bande si sovrappongono un po', ma per l'impronta bastano.

// I coefficienti non cambiano mai: stanno nella memoria del programma (PROGMEM), non nella RAM.
//                                    b0          b1          b2           a1          a2
const float COEFFICIENTI[4][5] PROGMEM = {
                                  {0.0727539f,  0.0f,       -0.0727539f, -1.8490040f, 0.8544922f},   // lenta        0,5-3 Hz
                                  {0.1773584f,  0.0f,       -0.1773584f, -1.5488112f, 0.6452831f},   // media        3-10 Hz
                                  {0.2844159f,  0.0f,       -0.2844159f, -0.7811243f, 0.4311682f},   // veloce       10-25 Hz
                                  {0.2928932f, -0.5857864f,  0.2928932f,  0.0f,       0.1715729f} }; // molto veloce 25-50 Hz

float memoriaFiltro[4][2];             // la "memoria" di ogni filtro: cambia a ogni lettura
float sommaQuadBanda[4] = {0, 0, 0, 0};

// Una lettura in ingresso, una lettura filtrata in uscita ("forma diretta II trasposta")
float filtra(uint8_t b, float x) {
  float b0 = pgm_read_float(&COEFFICIENTI[b][0]), b1 = pgm_read_float(&COEFFICIENTI[b][1]);
  float b2 = pgm_read_float(&COEFFICIENTI[b][2]), a1 = pgm_read_float(&COEFFICIENTI[b][3]);
  float a2 = pgm_read_float(&COEFFICIENTI[b][4]);
  float *s = memoriaFiltro[b];
  float y = b0 * x + s[0];
  s[0] = b1 * x - a1 * y + s[1];
  s[1] = b2 * x - a2 * y;
  return y;
}

// ===================== A OGNI LETTURA =====================

// Aggiunge una lettura (m/s^2). Restituisce true quando la finestra e' piena.
bool analisiAggiungi(const float acc[3]) {
  if (primaLettura) {                          // la primissima lettura fa da riferimento
    for (uint8_t i = 0; i < 3; i++) riferimento[i] = acc[i];
    primaLettura = false;
  }

  float distanza2 = 0;                         // quanto la lettura si allontana dal riferimento (al quadrato)
  for (uint8_t i = 0; i < 3; i++) {
    float d = acc[i] - riferimento[i];
    somma[i]     += d;
    sommaQuad[i] += d * d;
    distanza2    += d * d;
  }
  float distanza = sqrt(distanza2);
  if (distanza > piccoMax) piccoMax = distanza;
  if (distanza > sogliaEvento) nSopra++;
  nLetture++;

  for (uint8_t b = 0; b < 4; b++) {            // le 4 bande sull'asse X (quello in cui oscilla il telaio)
    float y = filtra(b, acc[0]);
    sommaQuadBanda[b] += y * y;
  }

  sommaX4 += acc[0];                           // media di 4 letture -> un valore per la FFT
  nMedia++;
  if (nMedia < MEDIA_DI) return false;
  float valore = sommaX4 / MEDIA_DI;
  sommaX4 = 0;
  nMedia  = 0;
  if (nValori >= N_FFT) vReale[nValori - N_FFT] = valore;   // seconda meta' della finestra -> FFT
  nValori++;
  return nValori >= N_VALORI;
}

// ===================== LA FREQUENZA PROPRIA =====================

// Tutto con le funzioni della libreria arduinoFFT, nell'ordine dei suoi esempi
float trovaFrequenza() {
  for (uint8_t i = 0; i < N_FFT; i++) vImmag[i] = 0;        // la FFT vuole la parte immaginaria a zero
  FFT.dcRemoval();                                         // 1. toglie la media (la gravita')
  FFT.windowing(FFTWindow::Hann, FFTDirection::Forward);   // 2. finestra di Hann: "ammorbidisce" i bordi
  FFT.compute(FFTDirection::Forward);                      // 3. la FFT
  FFT.complexToMagnitude();                                // 4. l'intensita' di ogni frequenza (in vReale)
  // 5. la frequenza piu' forte; la parabola tra le 3 caselle intorno al massimo trova il picco "tra" le
  //    caselle. (Non majorPeak(): divide per 63 invece che per 64 e sbaglierebbe dell'1,6%.)
  return FFT.majorPeakParabola();
}

// ===================== A FINESTRA PIENA =====================

void analisiCalcola(Finestra &f) {
  // 1. Medie dei 3 assi e vibrazione (RMS) dei 3 assi insieme
  float media[3];
  float varianza = 0;
  for (uint8_t i = 0; i < 3; i++) {
    float m = somma[i] / nLetture;             // media delle differenze
    media[i] = riferimento[i] + m;             // media vera dell'asse
    varianza += sommaQuad[i] / nLetture - m * m;
  }
  f.rms      = sqrt(varianza > 0 ? varianza : 0);
  f.picco    = piccoMax;
  f.sopraPct = (uint8_t)((nSopra * 100UL) / nLetture);
  for (uint8_t b = 0; b < 4; b++) f.banda[b] = sqrt(sommaQuadBanda[b] / nLetture);

  // 2. Inclinazione dalla gravita': da fermo l'accelerometro misura solo g, divisa tra i 3 assi
  f.roll  = atan2(media[1], media[2]) * 180.0 / PI;
  f.pitch = atan2(-media[0], sqrt(media[1] * media[1] + media[2] * media[2])) * 180.0 / PI;

  // 3. Frequenza propria
  f.freq = trovaFrequenza();

  // 4. Si riparte: la media di questa finestra fa da riferimento per la prossima
  for (uint8_t i = 0; i < 3; i++) {
    riferimento[i] = media[i];
    somma[i] = 0;
    sommaQuad[i] = 0;
  }
  for (uint8_t b = 0; b < 4; b++) sommaQuadBanda[b] = 0;
  piccoMax = 0;
  nLetture = nSopra = 0;
  nValori = nMedia = 0;
  sommaX4 = 0;
}
