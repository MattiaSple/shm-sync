"""SHM-Sync - Il simulatore fisico delle vibrazioni dell'edificio virtuale C.

A che cosa serve: l'edificio C non ha un sensore. Invece di mandare numeri gia' pronti, fa come un nodo vero:
  1. INVENTA LA VIBRAZIONE, 100 letture al secondo sui 3 assi, in m/s2: il rumore del sensore sempre, piu' quello che
     succede intorno al palazzo (lavori, traffico, scossa, una vibrazione strana). Il palazzo la "filtra": risponde di piu'
     alla sua frequenza propria (5,7 Hz da sano), come una struttura vera;
  2. LA ANALIZZA CON GLI STESSI CONTI DEL NODO (firmware/nodo_1_dht22/analisi.h): finestre di 512 letture (5,12 s), RMS dei
     3 assi, picco, % del tempo sopra la soglia, le 4 bande con gli STESSI filtri (stessi coefficienti), la frequenza con la
     FFT sui 64 valori a 25 al secondo, la finestra di Hann e la parabola;
  3. DECIDE I MESSAGGI COME IL CAMPANELLO DEL NODO (campanello.h): soglia = 3 x rumore di fondo (mai sotto 0,02), inizio
     evento alla prima finestra sopra soglia, aggiornamento al massimo uno al minuto, fine dopo 30 s di calma con la media
     di tutte le finestre dell'evento e la durata.
Cosi' i numeri che arrivano al gemello e al classificatore nascono da una vibrazione, non da una tabella.

I tipi: lavori (martello o trapano, dentro il palazzo o in strada: per il classificatore sono tutti
"lavori"), traffico (auto e camion che passano), scossa (il terreno che si muove, forte e irregolare), strana (una
vibrazione che non somiglia a nessun tipo: deve dare "non riconosciuto"). Ogni evento e' diverso: forza, durata, ritmo e
frequenze cambiano a caso dentro limiti ragionevoli.

Niente rete e niente finestra: si usa da nodo_virtuale.py e si prova da solo (python vibrazioni.py stampa qualche evento).
"""
import math

import numpy as np

LETTURE_AL_SECONDO = 100
LETTURE_FINESTRA = 512                      # 5,12 s, come il nodo
DURATA_FINESTRA_S = LETTURE_FINESTRA / LETTURE_AL_SECONDO
MEDIA_DI = 4                                # 4 letture -> 1 valore per la FFT (25 al secondo)
N_FFT = 64                                  # la FFT guarda la seconda meta' della finestra
FREQ_FFT = LETTURE_AL_SECONDO / MEDIA_DI
FREQ_MIN, FREQ_MAX = 0.5, 12.0              # come config.h
MOLTIPLICA_SOGLIA, SOGLIA_MINIMA, FATTORE_RINF = 3.0, 0.02, 0.6
FREQ_RMS_MINIMO = 2.0
FINESTRE_RUMORE = 700
CALMA_FINE_S = 30.0
AGGIORNAMENTO_S = 60.0
RUMORE_ASSE = 0.02                          # rumore del sensore per asse (m/s2): RMS dei 3 assi ~0,035, come i nodi veri

# I filtri delle 4 bande: gli stessi coefficienti di analisi.h (b0, b1, b2, a1, a2)
COEFFICIENTI = ((0.0727539, 0.0, -0.0727539, -1.8490040, 0.8544922),     # lenta        0,5-3 Hz
                (0.1773584, 0.0, -0.1773584, -1.5488112, 0.6452831),     # media        3-10 Hz
                (0.2844159, 0.0, -0.2844159, -0.7811243, 0.4311682),     # veloce       10-25 Hz
                (0.2928932, -0.5857864, 0.2928932, 0.0, 0.1715729))      # molto veloce 25-50 Hz
NOMI_BANDE = ("lenta", "media", "veloce", "molto_veloce")

TIPI = ("lavori", "traffico", "scossa", "strana")
DURATE = {"lavori": (25, 80), "traffico": (20, 60), "scossa": (6, 20), "strana": (15, 40)}   # secondi, a caso


# ===================== 1. LA VIBRAZIONE =====================

def _filtro(b, a, x, stato=None):
    """Un filtro digitale (forma diretta II trasposta, come filtra() del nodo). stato: la sua memoria (si aggiorna)."""
    from scipy.signal import lfilter
    if stato is None:
        return lfilter(b, a, x)
    y, stato[:] = lfilter(b, a, x, zi=stato)
    return y


def _passa_banda(f1, f2, x):
    """Rumore o segnale tenuto solo tra f1 e f2 Hz (per inventare le vibrazioni, non per misurarle)."""
    from scipy.signal import butter, sosfilt
    f2 = min(f2, 0.45 * LETTURE_AL_SECONDO)
    sos = butter(2, [f1, f2], btype="bandpass", fs=LETTURE_AL_SECONDO, output="sos")
    return sosfilt(sos, x)


def _normalizza(x, rms):
    attuale = float(np.sqrt(np.mean(x ** 2))) or 1.0
    return x * (rms / attuale)


def _inviluppo(n, salita_s, discesa_s):
    """Quanto e' forte la vibrazione nel tempo: sale, resta, scende (valori da 0 a 1)."""
    t = np.arange(n) / LETTURE_AL_SECONDO
    durata = n / LETTURE_AL_SECONDO
    e = np.ones(n)
    e = np.minimum(e, t / max(salita_s, 0.01))
    e = np.minimum(e, (durata - t) / max(discesa_s, 0.01))
    return np.clip(e, 0, 1)


def _lavori(n, caso):
    """Martello (colpi regolari, 2-5 al secondo) o trapano (ronzio veloce, 25-45 Hz). Dentro: forte e pieno di frequenze
    alte; in strada: piu' debole, e il terreno smorza le frequenze piu' alte."""
    t = np.arange(n) / LETTURE_AL_SECONDO
    x = np.zeros(n)
    if caso.random() < 0.5:                                        # martello
        ritmo = caso.uniform(2.0, 5.0)
        f_colpo, smorza = caso.uniform(18, 40), caso.uniform(0.025, 0.06)
        k = np.arange(int(0.25 * LETTURE_AL_SECONDO))
        colpo = np.sin(2 * math.pi * f_colpo * k / LETTURE_AL_SECONDO) * np.exp(-k / (smorza * LETTURE_AL_SECONDO))
        quando = 0.0
        while quando < t[-1]:
            i = int(quando * LETTURE_AL_SECONDO)
            pezzo = colpo[: n - i] * caso.uniform(0.7, 1.3)
            x[i: i + len(pezzo)] += pezzo
            quando += (1 / ritmo) * caso.uniform(0.92, 1.08)       # regolare, ma una mano non e' un metronomo
    else:                                                          # trapano
        f = caso.uniform(25, 45)
        fase = 2 * math.pi * np.cumsum(f * (1 + 0.04 * np.sin(2 * math.pi * caso.uniform(0.2, 0.6) * t))) / LETTURE_AL_SECONDO
        x = np.sin(fase) * (1 + 0.3 * np.sin(2 * math.pi * caso.uniform(1, 3) * t))
        x += 0.4 * _passa_banda(15, 45, caso.normal(0, 1, n))
    interno = caso.random() < 0.5
    if not interno:
        from scipy.signal import butter, sosfilt
        x = sosfilt(butter(2, caso.uniform(22, 32), fs=LETTURE_AL_SECONDO, output="sos"), x)   # il terreno smorza
    rms = caso.uniform(0.18, 0.55) if interno else caso.uniform(0.11, 0.22)
    return _normalizza(x, rms) * _inviluppo(n, 0.3, 0.3), {"variante": ("dentro" if interno else "in strada")}


def _traffico(n, caso):
    """Veicoli che passano: ognuno fa salire e scendere una vibrazione lenta (auto 4-10 Hz, camion 1,5-5 Hz)."""
    x = np.zeros(n)
    durata = n / LETTURE_AL_SECONDO
    passaggi = max(2, int(durata / caso.uniform(5, 9)))
    for _ in range(passaggi):
        camion = caso.random() < 0.4
        lungo = int(caso.uniform(4, 10) * LETTURE_AL_SECONDO)
        f1, f2 = (1.5, 5.0) if camion else (4.0, 10.0)
        v = _passa_banda(f1, f2, caso.normal(0, 1, lungo)) * np.hanning(lungo)
        v = _normalizza(v, caso.uniform(0.20, 0.40) if camion else caso.uniform(0.10, 0.20))
        i = int(caso.uniform(0, max(1, n - lungo)))
        x[i: i + lungo] += v[: n - i]
    x += _normalizza(_passa_banda(1.0, 8.0, caso.normal(0, 1, n)), 0.04)       # il rombo di fondo della strada
    return x * _inviluppo(n, 1.0, 1.0), {}


def _scossa(n, caso):
    """Il terreno si muove: forte, irregolare, soprattutto lento (0,5-10 Hz), con un po' di frequenze alte (urti)."""
    base = _passa_banda(0.6, 10.0, caso.normal(0, 1, n))
    alte = _passa_banda(10.0, 40.0, caso.normal(0, 1, n))
    x = _normalizza(base, 1.0) + caso.uniform(0.25, 0.45) * _normalizza(alte, 1.0)
    rms = caso.uniform(0.7, 1.8)
    x = _normalizza(x, rms)
    for _ in range(int(caso.integers(2, 6))):                      # qualche botta piu' forte, come nelle scosse vere
        i = int(caso.uniform(0, max(1, n - 30)))
        k = np.arange(min(30, n - i))
        x[i: i + len(k)] += caso.uniform(2.0, 3.5) * rms * np.sin(2 * math.pi * caso.uniform(8, 20) * k / LETTURE_AL_SECONDO) * np.exp(-k / 6)
    return x * _inviluppo(n, caso.uniform(0.3, 1.0), caso.uniform(1.0, 3.0)), {}


def _strana(n, caso):
    """Una vibrazione che non somiglia a nessun tipo: un tono puro che scivola piano dalle frequenze basse a quelle alte
    (una macchina che accelera, un altoparlante). Serve a far vedere "non riconosciuto"."""
    t = np.arange(n) / LETTURE_AL_SECONDO
    f0, f1 = caso.uniform(1.5, 4.0), caso.uniform(30, 45)
    durata = n / LETTURE_AL_SECONDO
    fase = 2 * math.pi * (f0 * t + (f1 - f0) * t ** 2 / (2 * durata))
    return _normalizza(np.sin(fase), caso.uniform(0.15, 0.35)) * _inviluppo(n, 0.5, 0.5), {}


GENERATORI = {"lavori": _lavori, "traffico": _traffico, "scossa": _scossa, "strana": _strana}


def eccitazione(tipo, caso, durata_s=None, forza=1.0, calma_iniziale=True):
    """La vibrazione di un evento sui 3 assi (n x 3, m/s2), prima di passare per il palazzo. Restituisce (segnale, info).
    forza: la "mano" di chi fa la prova (le sessioni non sono tutte uguali)."""
    durata_s = durata_s or caso.uniform(*DURATE[tipo])
    n = int(durata_s * LETTURE_AL_SECONDO)
    x, info = GENERATORI[tipo](n, caso)
    assi = []
    for peso in (1.0, caso.uniform(0.6, 0.9), caso.uniform(0.4, 0.8)):     # X (il piu' forte), Y, Z: vibrano insieme,
        ritardo = int(caso.integers(0, 3))                                 # con un piccolo ritardo e un po' di differenza
        altro = _normalizza(caso.normal(0, 1, n), 1.0) * float(np.sqrt(np.mean(x ** 2))) * 0.15
        assi.append((np.roll(x, ritardo) + altro * (np.abs(x) > 0)) * peso * forza)
    calma = int(caso.uniform(0, DURATA_FINESTRA_S) * LETTURE_AL_SECONDO) if calma_iniziale else 0   # di solito non comincia a inizio finestra
    segnale = np.concatenate([np.zeros((calma, 3)), np.stack(assi, axis=1)])
    info.update({"tipo": tipo, "durata_s": round(durata_s, 1)})
    return segnale, info


# ===================== 2. IL PALAZZO =====================

class Palazzo:
    """La struttura: lascia passare la vibrazione e in piu' "risuona" alla sua frequenza propria (smorzamento ~5%)."""

    def __init__(self):
        self.stato = None
        self.freq = None

    def filtra(self, x, freq_hz):
        from scipy.signal import iirpeak, lfilter_zi
        if self.stato is None or abs(freq_hz - self.freq) > 1e-6:
            self.freq = freq_hz
            self.b, self.a = iirpeak(freq_hz, Q=10.0, fs=LETTURE_AL_SECONDO)
            self.stato = [lfilter_zi(self.b, self.a) * 0 for _ in range(3)]
        y = np.empty_like(x)
        for k in range(3):
            risonanza = _filtro(self.b, self.a, x[:, k], self.stato[k])
            y[:, k] = 0.6 * x[:, k] + 3.0 * risonanza
        return y


# ===================== 3. LE MISURE DEL NODO (analisi.h) =====================

class Sensore:
    """Fa con 512 letture quello che fa analisi.h: stessi numeri, stesso ordine."""

    def __init__(self):
        self.memoria = [np.zeros(2) for _ in range(4)]
        self.riferimento = None

    def finestra(self, acc, soglia):
        """acc: 512 x 3 letture (m/s2, vibrazione intorno al riposo). Restituisce il riassunto della finestra."""
        if self.riferimento is None:
            self.riferimento = acc[0].copy()
        d = acc - self.riferimento
        m = d.mean(axis=0)
        rms = float(math.sqrt(max(0.0, float(np.sum(np.mean(d ** 2, axis=0) - m ** 2)))))
        distanza = np.sqrt(np.sum(d ** 2, axis=1))
        picco = float(distanza.max())
        sopra = int(np.sum(distanza > soglia) * 100 // len(distanza))
        bande = []
        for (b0, b1, b2, a1, a2), memoria in zip(COEFFICIENTI, self.memoria):
            y = _filtro((b0, b1, b2), (1.0, a1, a2), acc[:, 0], memoria)
            bande.append(float(math.sqrt(np.mean(y ** 2))))
        self.riferimento = self.riferimento + m                     # la media di questa finestra = riposo della prossima
        valori = acc[:, 0].reshape(-1, MEDIA_DI).mean(axis=1)[-N_FFT:]
        freq, spettro = frequenza(valori)
        return {"rms": rms, "picco": picco, "sopra_soglia_pct": sopra, "bande": dict(zip(NOMI_BANDE, bande)),
                "freq": freq, "spettro": spettro}


def frequenza(valori):
    """La FFT come trovaFrequenza(): toglie la media, finestra di Hann, intensita', la casella piu' alta e la parabola."""
    v = (valori - valori.mean()) * np.hanning(len(valori) + 1)[:-1]     # Hann "periodica", come arduinoFFT
    spettro = np.abs(np.fft.rfft(v))
    k = int(np.argmax(spettro[1: len(valori) // 2])) + 1
    a, b, c = spettro[k - 1], spettro[k], spettro[k + 1] if k + 1 < len(spettro) else 0.0
    denominatore = a - 2 * b + c
    delta = 0.5 * (a - c) / denominatore if denominatore else 0.0
    return float((k + delta) * FREQ_FFT / len(valori)), spettro


# ===================== 4. IL CAMPANELLO (campanello.h) =====================

class Campanello:
    """Decide dopo ogni finestra se mandare un messaggio di evento. I periodici ("sto bene") li manda nodo_virtuale.py."""

    def __init__(self):
        self.rumore = 0.035                    # il rumore di fondo di partenza (poi lo impara, come il nodo)
        self.quiete = 1
        self.in_evento = False
        self.rinforzato = False
        self.ultimo = None                     # ultimo riassunto di finestra (per il grafico e per la risposta ai comandi)

    def soglia(self):
        s = max(SOGLIA_MINIMA, MOLTIPLICA_SOGLIA * self.rumore)
        return s * FATTORE_RINF if self.rinforzato else s

    def _aggiungi(self, agg, f, valida):
        agg["n"] += 1
        agg["rms"] += f["rms"]
        agg["picco"] = max(agg["picco"], f["picco"])
        for b in NOMI_BANDE:
            agg["bande"][b] += f["bande"][b]
        agg["sopra"] += f["sopra_soglia_pct"]
        if valida:
            agg["nfreq"] += 1
            agg["freq"] += f["freq"]

    @staticmethod
    def _nuovo():
        return {"n": 0, "rms": 0.0, "picco": 0.0, "bande": {b: 0.0 for b in NOMI_BANDE}, "sopra": 0, "nfreq": 0, "freq": 0.0}

    @staticmethod
    def riassunto(agg, durata_s=0):
        n = max(1, agg["n"])
        return {"rms": agg["rms"] / n, "picco": agg["picco"], "bande": {b: v / n for b, v in agg["bande"].items()},
                "sopra_soglia_pct": agg["sopra"] // n, "durata_s": int(durata_s),
                "freq": (agg["freq"] / agg["nfreq"]) if agg["nfreq"] else None}

    def dopo_finestra(self, f, ora_s):
        """f: il riassunto della finestra appena finita; ora_s: i secondi alla fine della finestra.
        Restituisce una lista di (tipo di messaggio, riassunto) da mandare."""
        self.ultimo = f
        soglia = self.soglia()
        sopra = f["rms"] > soglia
        valida = f["rms"] > FREQ_RMS_MINIMO * self.rumore and FREQ_MIN <= f["freq"] <= FREQ_MAX
        f["freq_valida"] = valida
        if not self.in_evento and not sopra:
            peso = min(self.quiete, FINESTRE_RUMORE)
            self.rumore += (f["rms"] - self.rumore) / peso
            self.quiete += 1
        messaggi = []
        if not self.in_evento:
            if sopra:
                self.in_evento = True
                self.inizio_s = ora_s - DURATA_FINESTRA_S
                self.ultimo_sopra_s = self.ultimo_aggiornamento_s = ora_s
                self.evento, self.dall_ultimo = self._nuovo(), self._nuovo()
                self._aggiungi(self.evento, f, valida)
                uno = self._nuovo()
                self._aggiungi(uno, f, valida)
                messaggi.append(("inizio_evento", self.riassunto(uno)))
        else:
            self._aggiungi(self.evento, f, valida)
            self._aggiungi(self.dall_ultimo, f, valida)
            if sopra:
                self.ultimo_sopra_s = ora_s
            if ora_s - self.ultimo_sopra_s >= CALMA_FINE_S - 1e-6:
                self.in_evento = False
                durata = round(self.ultimo_sopra_s - self.inizio_s)
                messaggi.append(("fine_evento", self.riassunto(self.evento, durata)))
            elif ora_s - self.ultimo_aggiornamento_s >= AGGIORNAMENTO_S:
                messaggi.append(("aggiornamento", self.riassunto(self.dall_ultimo)))
                self.dall_ultimo = self._nuovo()
                self.ultimo_aggiornamento_s = ora_s
        return messaggi


# ===================== 5. TUTTO INSIEME: UN NODO SIMULATO =====================

class NodoSimulato:
    """Rumore + eventi -> palazzo -> sensore -> campanello. Una finestra alla volta (5,12 s)."""

    def __init__(self, caso=None):
        self.caso = caso if caso is not None else np.random.default_rng()
        self.palazzo = Palazzo()
        self.sensore = Sensore()
        self.campanello = Campanello()
        self.coda = np.zeros((0, 3))          # la vibrazione dell'evento ancora da "suonare"
        self.ora_s = 0.0

    def aggiungi_evento(self, tipo, durata_s=None, forza=1.0, calma_iniziale=True):
        segnale, info = eccitazione(tipo, self.caso, durata_s, forza, calma_iniziale)
        self.coda = np.concatenate([self.coda, segnale]) if len(self.coda) else segnale
        return info

    def occupato(self):
        return len(self.coda) > 0 or self.campanello.in_evento

    def prossima_finestra(self, freq_hz):
        """Le 512 letture della prossima finestra (gia' filtrate dal palazzo), la sua analisi e i messaggi da mandare."""
        n = LETTURE_FINESTRA
        x = self.caso.normal(0, RUMORE_ASSE * 0.5, (n, 3))          # micro-vibrazioni dell'ambiente
        if len(self.coda):
            pezzo = self.coda[:n]
            x[: len(pezzo)] += pezzo
            self.coda = self.coda[n:]
        acc = self.palazzo.filtra(x, freq_hz) + self.caso.normal(0, RUMORE_ASSE, (n, 3))   # + rumore del sensore
        f = self.sensore.finestra(acc, self.campanello.soglia())
        self.ora_s += DURATA_FINESTRA_S
        messaggi = self.campanello.dopo_finestra(f, self.ora_s)
        return acc, f, messaggi


def evento_completo(tipo, caso, freq_hz=5.7, durata_s=None, forza=1.0, finestre_prima=3):
    """Un evento intero, senza aspettare: i messaggi che il nodo manderebbe, con i secondi dall'inizio.
    Serve all'allenamento (nodo_virtuale.py) e alle prove. Restituisce (lista di (secondi, tipo, riassunto), info)."""
    nodo = NodoSimulato(caso)
    for _ in range(finestre_prima):                     # qualche finestra calma: il nodo impara il suo rumore
        nodo.prossima_finestra(freq_hz)
    info = nodo.aggiungi_evento(tipo, durata_s, forza)
    uscita = []
    for _ in range(400):
        _, _, messaggi = nodo.prossima_finestra(freq_hz)
        uscita += [(nodo.ora_s, t, r) for t, r in messaggi]
        if messaggi and messaggi[-1][0] == "fine_evento":
            break
    return uscita, info


if __name__ == "__main__":
    caso = np.random.default_rng(1)
    for tipo in TIPI:
        for _ in range(3):
            messaggi, info = evento_completo(tipo, caso)
            for s, t, r in messaggi:
                if t in ("inizio_evento", "fine_evento"):
                    b = r["bande"]
                    print(f"{tipo:9} {info.get('variante', ''):9} {t:13} rms {r['rms']:.3f} picco {r['picco']:.2f} "
                          f"sopra {r['sopra_soglia_pct']:3}% bande {b['lenta']:.3f} {b['media']:.3f} {b['veloce']:.3f} "
                          f"{b['molto_veloce']:.3f} freq {r['freq'] if r['freq'] is None else round(r['freq'], 2)} durata {r['durata_s']}")
