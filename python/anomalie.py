"""SHM-Sync - Il rilevatore di anomalie: la seconda AI del progetto.

L'idea in una frase: per ogni edificio impara dallo storico del database com'e' "di solito" a riposo, e a ogni misura
nuova dice se e' NORMALE o STRANA. E' un'AI NON supervisionata: non servono esempi di danni, basta il normale.
(La prima AI, classificatore.py, e' supervisionata: impara da esempi con il nome giusto. Cosi' il progetto le ha tutte e due.)

Il metodo: LOCAL OUTLIER FACTOR, "i vicini" (scikit-learn, gia' installato). Ogni misura normale ha tanti vicini simili
nello storico; una misura strana e' lontana da tutti. Per ogni misura nuova si guardano le 20 misure dello storico
piu' simili e si confronta quanto e' "isolata" lei con quanto lo sono loro. Il voto di stranezza va da 0 a 100.
(Il 29/11 si era pensato a Isolation Forest: nelle prove con misure finte di C vedeva solo 29 cali di frequenza del 3%
su 50 e 3 inclinazioni di 0,05 gradi su 50; i vicini 50/50 e 47/50, con gli stessi falsi allarmi. Per questo i vicini.)

Prima di confrontare, ogni valore si misura in "oscillazioni normali" di quell'edificio (quanto oscilla di solito):
cosi' la temperatura in gradi e la vibrazione in m/s2 pesano allo stesso modo.

Tre parti:
  1. IMPARA   (ogni [anomalie] ogni_min minuti, lo fa gemello.py da solo; a mano:  anomalie.py impara).
     Per ogni edificio legge dal database i messaggi "sto bene" delle ultime ore, scelti con 4 filtri:
       - solo i "sto bene" (l'edificio a riposo: una scossa e' strana per definizione);
       - solo le misure affidabili (niente errore del sensore) e non prese durante un rinforzo (sarebbero troppe);
       - solo mentre il voto era "sano" (dalla storia del voto: le regole fanno da giudice esterno);
       - senza quelle gia' giudicate strane nell'ultimo giorno (un danno non deve diventare il nuovo normale).
     Dopo una riparazione segnata dall'ingegnere riparte da zero: guarda solo le misure successive.
     Servono almeno misure_minime misure E ore_minime ore (misure di un minuto l'una dall'altra sono quasi uguali e
     insegnano poco). La soglia "strana" si sceglie perche' sulle misure normali sbagli circa falsi_allarmi_pct volte su 100.
     Salva tutto in anomalie.joblib (MAI su GitHub, come classificatore.joblib).
  2. GIUDICA  (a ogni "sto bene", lo chiama gemello.py): stranezza 0-100, strana si'/no, il valore piu' lontano dal solito.
  3. CONFRONTA (dopo un terremoto confermato dall'INGV): quante misure strane prima e quante dopo.
  4. AVVISA   (dal 29/11): una SEGNALAZIONE su Telegram, da sola, con 3 regole: di_fila misure strane di fila, al massimo
     una ogni pausa_avvisi_min minuti per edificio, e "tornato normale" quando lo e' di nuovo. Si spegne con avvisa = 0.

Cosa NON fa: non cambia il voto, non manda ALLARMI (solo segnalazioni), non comanda i nodi.
Se anomalie.joblib manca, il resto funziona come prima.

Uso, dalla cartella python di SHM-Sync:
  .venv\\Scripts\\python anomalie.py impara      impara adesso, per tutti gli edifici (gemello.py se ne accorge da solo)
  .venv\\Scripts\\python anomalie.py mostra      cosa ha imparato, edificio per edificio
"""
import bisect
import os
import sys
from datetime import timedelta

from collegamenti import CARTELLA, adesso, chiedi_influxdb, leggi_edifici, leggi_impostazioni, ora_da_testo, ora_testo
from normalita import filtro_dati

FILE_MODELLO = CARTELLA / "anomalie.joblib"

# I valori che guarda, con il nome della tabella misure (contratto C.2) e come si dicono a parole.
VALORI = {
    "rms": "la vibrazione di fondo", "picco": "il picco di vibrazione",
    "banda_lenta": "la vibrazione lenta", "banda_media": "la vibrazione media",
    "banda_veloce": "la vibrazione veloce", "banda_molto_veloce": "la vibrazione molto veloce",
    "roll": "l'inclinazione (roll)", "pitch": "l'inclinazione (pitch)",
    "temp": "la temperatura", "freq": "la frequenza",
}

# I numeri di [anomalie] in impostazioni.ini; se una riga manca vale questo (i valori per la DEMO).
NUMERI_DEMO = {"ogni_min": 30, "ore_storico": 336, "misure_minime": 100, "ore_minime": 1.0,
               "falsi_allarmi_pct": 1.0, "vicini": 20, "minuti_terremoto": 10,
               "avvisa": 1, "di_fila": 3, "pausa_avvisi_min": 60}
INTERI = ("ogni_min", "ore_storico", "misure_minime", "vicini", "minuti_terremoto", "avvisa", "di_fila", "pausa_avvisi_min")


def leggi_numeri(imp):
    n = {k: imp.getfloat("anomalie", k, fallback=v) for k, v in NUMERI_DEMO.items()}
    for k in INTERI:
        n[k] = int(n[k])
    return n


def piatta(m):
    """Un messaggio del nodo (JSON del broker, con "bande": {...}) o una riga del database -> {valore: numero o None}."""
    bande = m.get("bande") or {}
    p = {}
    for v in VALORI:
        if v.startswith("banda_"):
            p[v] = m[v] if v in m else bande.get(v[len("banda_"):])
        else:
            p[v] = m.get(v)
    return p


# ===================== 1. IMPARA =====================

def da_quando(imp, edificio, quali, ore):
    """Da quando guardare: le ultime 'ore', ma mai prima dell'ultima riparazione segnata dall'ingegnere."""
    inizio = adesso() - timedelta(hours=ore)
    try:
        righe = chiedi_influxdb(imp, f"SELECT time FROM riparazioni WHERE edificio = '{edificio}' AND dati = '{quali}' "
                                     f"ORDER BY time DESC LIMIT 1")
    except Exception:                       # la tabella non c'e' ancora: nessuna riparazione
        righe = []
    if righe and righe[0]["time"] > inizio:
        return righe[0]["time"]
    return inizio


def storia_voto(imp, edificio, quali, inizio):
    """La storia del voto (tabella gemelli): (ore, voti), in ordine. La riga si scrive quando il voto cambia."""
    righe = chiedi_influxdb(imp, f"SELECT time, salute FROM gemelli WHERE edificio = '{edificio}' AND dati = '{quali}' "
                                 f"AND time >= '{ora_testo(inizio - timedelta(hours=1))}' ORDER BY time")
    return [r["time"] for r in righe], [r["salute"] for r in righe]


def era_sano(storia, quando):
    """Il voto in vigore in quel momento era "sano"? (l'ultima riga della storia prima di quel momento)"""
    ore, voti = storia
    i = bisect.bisect_right(ore, quando) - 1
    return i >= 0 and voti[i] == "sano"


def gia_strane(imp, edificio, quali):
    """Le ore delle misure gia' giudicate strane nell'ultimo giorno (tabella anomalie): non si usano per imparare."""
    try:
        righe = chiedi_influxdb(imp, f"SELECT time FROM anomalie WHERE edificio = '{edificio}' AND dati = '{quali}' "
                                     f"AND strana = true AND time >= now() - INTERVAL '1 day'")
    except Exception:                       # la tabella non c'e' ancora (il rilevatore non ha mai giudicato niente)
        righe = []
    return {r["time"] for r in righe}


def scegli_buone(righe, storia, strane):
    """I 4 filtri, sulle righe del database (gia' solo "sto bene")."""
    return [r for r in righe
            if not r.get("errore_sensore") and not r.get("rinforzato")     # affidabili, fuori dal rinforzo
            and era_sano(storia, r["time"])                                # mentre il voto era "sano"
            and r["time"] not in strane]                                   # non gia' strane


def misure_buone(imp, nodo, edificio, quali, n):
    """I "sto bene" da cui imparare, dal database, con i 4 filtri."""
    inizio = da_quando(imp, edificio, quali, n["ore_storico"])
    colonne = ", ".join(VALORI)
    righe = chiedi_influxdb(imp, f"SELECT time, {colonne}, rinforzato, errore_sensore FROM misure "
                                 f"WHERE nodo = '{nodo}' AND tipo = 'periodico' AND {filtro_dati(quali)}"
                                 f"time >= '{ora_testo(inizio)}' ORDER BY time")
    return scegli_buone(righe, storia_voto(imp, edificio, quali, inizio), gia_strane(imp, edificio, quali))


def impara_edificio(righe, n):
    """Dalle misure buone di un edificio al suo "normale". Restituisce (il dizionario da salvare, None)
    oppure (None, il perche' non e' pronto)."""
    import numpy as np
    from sklearn.neighbors import LocalOutlierFactor

    if len(righe) < n["misure_minime"]:
        return None, f"solo {len(righe)} misure buone (ne servono {n['misure_minime']})"
    ore = (righe[-1]["time"] - righe[0]["time"]).total_seconds() / 3600
    if ore < n["ore_minime"]:
        return None, f"misure di solo {ore:.1f} ore (ne servono {n['ore_minime']:g})"
    # Si usano i valori presenti in almeno meta' delle misure e che cambiano un poco
    # (sui banchi la frequenza a riposo manca quasi sempre: quell'edificio impara senza).
    colonne = []
    for v in VALORI:
        valori = [r[v] for r in righe if r.get(v) is not None]
        if len(valori) >= len(righe) / 2 and np.ptp(valori) > 0:
            colonne.append(v)
    if not colonne:
        return None, "nessun valore che cambia"
    X = np.array([[r[v] if r.get(v) is not None else np.nan for v in colonne] for r in righe], dtype=float)
    mediane = np.nanmedian(X, axis=0)
    X = np.where(np.isnan(X), mediane, X)                     # un valore mancante vale "come di solito"
    # quanto oscilla di solito ogni valore (robusto: non si fa ingannare da qualche misura strana)
    dispersioni = 1.4826 * np.median(np.abs(X - mediane), axis=0)
    dispersioni = np.where(dispersioni > 0, dispersioni, X.std(axis=0))
    dispersioni = np.where(dispersioni > 0, dispersioni, 1e-9)
    Z = (X - mediane) / dispersioni                           # ogni valore in "oscillazioni normali"
    vicini = min(n["vicini"], len(righe) - 1)
    modello = LocalOutlierFactor(n_neighbors=vicini, novelty=True).fit(Z)
    # quanto e' isolata ogni misura dello storico rispetto alle altre (piu' basso = piu' isolata):
    # la soglia e' il punto sotto cui cade circa falsi_allarmi_pct misure normali su 100
    soglia = float(np.percentile(modello.negative_outlier_factor_, n["falsi_allarmi_pct"]))
    return {"modello": modello, "colonne": colonne, "mediane": mediane.tolist(), "dispersioni": dispersioni.tolist(),
            "soglia": soglia, "misure": len(righe), "ore": round(ore, 1), "da": ora_testo(righe[0]["time"]),
            "a": ora_testo(righe[-1]["time"]), "creato": ora_testo()}, None


def salva(risultato, file=FILE_MODELLO):
    """Salva prima in un file a parte e poi lo mette al posto giusto in un colpo solo:
    il gemello non legge mai un file scritto a meta'."""
    import joblib
    provvisorio = file.with_suffix(".nuovo")
    joblib.dump(risultato, provvisorio)
    os.replace(provvisorio, file)


def impara(imp=None, stampa=True, file=FILE_MODELLO):
    """Impara il normale di tutti gli edifici e salva anomalie.joblib. Restituisce {edificio: "pronto" o il perche' no}."""
    imp = imp or leggi_impostazioni()
    n = leggi_numeri(imp)
    quali = imp.get("dati", "quali", fallback="simulati").strip()
    risultato, esito = {"v": 1, "dati": quali, "creato": ora_testo(), "edifici": {}, "non_pronti": {}}, {}
    for ed, info in leggi_edifici(imp).items():
        try:
            normale, perche = impara_edificio(misure_buone(imp, info["nodo"], ed, quali, n), n)
        except Exception as errore:                            # un edificio che non si legge non ferma gli altri
            normale, perche = None, f"non riuscito ({type(errore).__name__}: {errore})"[:160]
        if normale:
            risultato["edifici"][ed] = normale
            esito[ed] = "pronto"
        else:
            risultato["non_pronti"][ed] = perche
            esito[ed] = perche
        if stampa:
            print(f"[{ed}] " + (f"pronto: {normale['misure']} misure su {normale['ore']} ore, "
                                f"valori: {', '.join(normale['colonne'])}" if normale else f"non pronto: {perche}"))
    salva(risultato, file)
    return esito


# ===================== 2. GIUDICA =====================

class Rilevatore:
    """Carica anomalie.joblib (se c'e') e giudica le misure. Se il file cambia lo ricarica da solo."""

    def __init__(self, file=FILE_MODELLO):
        self.file = file
        self.normali = None          # il dizionario salvato da impara()
        self.ora_file = None

    def aggiorna(self):
        """Ricarica il file se e' nuovo o e' cambiato. Vero se e' cambiato qualcosa."""
        if not self.file.exists():
            cambiato = self.normali is not None
            self.normali, self.ora_file = None, None
            return cambiato
        ora = self.file.stat().st_mtime
        if ora == self.ora_file:
            return False
        self.ora_file = ora
        try:
            import joblib
            m = joblib.load(self.file)      # ATTENZIONE: si carica solo un file fatto da noi (joblib esegue il contenuto)
            if not isinstance(m, dict) or m.get("v") != 1:
                raise ValueError("formato sconosciuto")
            self.normali = m
        except Exception as errore:         # un file rovinato non deve fermare il gemello
            print(f"Rilevatore: {self.file.name} non si legge ({type(errore).__name__}): continuo senza.")
            self.normali = None
        return True

    def pronto(self, edificio):
        return bool(self.normali) and edificio in self.normali.get("edifici", {})

    def perche_non_pronto(self, edificio):
        if not self.normali:
            return "non ha ancora imparato"
        return self.normali.get("non_pronti", {}).get(edificio, "non ha ancora imparato")

    def descrizione(self):
        if not self.normali:
            return "Rilevatore di anomalie: non ancora pronto (impara da solo ogni 30 minuti dai messaggi \"sto bene\")."
        pronti = ", ".join(f"{ed} ({x['misure']} misure)" for ed, x in self.normali["edifici"].items()) or "nessun edificio"
        altri = "; ".join(f"{ed}: {p}" for ed, p in self.normali.get("non_pronti", {}).items())
        return (f"Rilevatore di anomalie: pronto per {pronti} (imparato il {self.normali['creato']})"
                + (f"; non pronto: {altri}" if altri else "") + ".")

    def giudica(self, edificio, misura):
        """misura: un messaggio "sto bene" (JSON del broker o riga del database).
        Restituisce {"stranezza": 0-100, "strana": vero/falso, "valore": cosa e' piu' lontano dal solito}
        oppure None se per quell'edificio non e' ancora pronto."""
        if not self.pronto(edificio):
            return None
        import numpy as np
        x = self.normali["edifici"][edificio]
        p = piatta(misura)
        valori = np.array([p[v] if p.get(v) is not None else x["mediane"][i] for i, v in enumerate(x["colonne"])], dtype=float)
        z = (valori - np.array(x["mediane"])) / np.array(x["dispersioni"])      # in "oscillazioni normali"
        punteggio = float(x["modello"].score_samples(z.reshape(1, -1))[0])      # -1 circa = normale; piu' basso = piu' isolata
        isolamento = max(1.0, -punteggio)                                       # 1 = come le vicine; 2 = due volte piu' isolata...
        piu_lontano = int(np.argmax(np.abs(z)))
        return {"stranezza": int(round(100 * (1 - 1 / isolamento))),            # 1 -> 0, 2 -> 50, 5 -> 80, molto -> quasi 100
                "strana": punteggio < x["soglia"],
                "valore": VALORI[x["colonne"][piu_lontano]],                     # il valore piu' lontano dal solito
                "verso": "sotto" if z[piu_lontano] < 0 else "sopra"}             # sotto o sopra il solito


def riga_anomalia(edificio, quali, quando, r):
    """La riga per la tabella anomalie (la scrive la regola 5 di EMQX), con l'ora della misura."""
    valore = r["valore"].replace('"', "'")
    ms = int(quando.timestamp() * 1000)
    return (f"anomalie,edificio={edificio},dati={quali} stranezza={r['stranezza']},strana={str(r['strana']).lower()},"
            f"valore=\"{valore}\" {ms}")


# ===================== 3. CONFRONTA (dopo un terremoto) =====================

def prima_e_dopo(imp, edificio, quali, ora_evento, minuti):
    """Quante misure strane nei 'minuti' prima e nei 'minuti' dopo un terremoto (dalla tabella anomalie).
    Si chiama passati quei minuti, quando il "dopo" e' completo. Restituisce {"prima": [strane, tutte], "dopo": [...]}."""
    def conta(da, a):
        righe = chiedi_influxdb(imp, f"SELECT strana FROM anomalie WHERE edificio = '{edificio}' AND dati = '{quali}' "
                                     f"AND time >= '{ora_testo(da)}' AND time < '{ora_testo(a)}'")
        return [sum(1 for r in righe if r.get("strana")), len(righe)]
    finestra = timedelta(minutes=minuti)
    return {"prima": conta(ora_evento - finestra, ora_evento), "dopo": conta(ora_evento, ora_evento + finestra)}


def cambiato_dopo(pd):
    """Dopo il terremoto l'edificio e' cambiato? Si' se dopo sono strane almeno meta' delle misure e piu' di prima."""
    (sp, tp), (sd, td) = pd["prima"], pd["dopo"]
    if td == 0:
        return None                                     # nessuna misura dopo: non si puo' dire
    return sd / td >= 0.5 and sd / td > (sp / tp if tp else 0)


# ===================== 4. AVVISA (su Telegram, da solo) =====================
# Le 3 decisioni su QUANDO il rilevatore parla (deciso il 29/11, da dire all'orale):
#   1. non per una misura sola: servono di_fila misure strane DI FILA (una porta sbattuta non disturba);
#   2. al massimo una segnalazione ogni pausa_avvisi_min minuti per edificio (se resta strano, un promemoria);
#   3. e' una SEGNALAZIONE, non un allarme: il voto e gli allarmi restano alle regole.
# Quando tornano di_fila misure normali di fila arriva "tornato normale".

def prossimo_avviso(stato, strana, quando, numeri):
    """Dopo ogni giudizio: serve un messaggio su Telegram?
    stato: il dizionario conservato nel gemello (parte "memoria", "segnalazione"); si aggiorna qui.
    Restituisce "segnala", "ancora", "normale" oppure None (niente da dire)."""
    if not numeri["avvisa"]:
        return None
    pausa = timedelta(minutes=numeri["pausa_avvisi_min"])
    ultimo = ora_da_testo(stato.get("ultimo_messaggio"))
    if strana:
        stato["normali_di_fila"] = 0
        stato["strane_di_fila"] = stato.get("strane_di_fila", 0) + 1
        if stato["strane_di_fila"] == 1:
            stato["strana_dal"] = ora_testo(quando)          # da quando e' strano: serve per dire "da circa N minuti"
        if stato["strane_di_fila"] < numeri["di_fila"]:
            return None
        if ultimo is not None and quando - ultimo < pausa:   # gia' detto da poco: si aspetta
            return None
        stato["ultimo_messaggio"] = ora_testo(quando)
        if stato.get("in_corso"):
            return "ancora"                                  # e' passata un'ora ed e' ancora strano: promemoria
        stato["in_corso"] = True
        return "segnala"
    stato["strane_di_fila"] = 0
    stato["normali_di_fila"] = stato.get("normali_di_fila", 0) + 1
    if stato.get("in_corso") and stato["normali_di_fila"] >= numeri["di_fila"]:
        stato["in_corso"] = False
        return "normale"
    return None


def main():
    comando = sys.argv[1] if len(sys.argv) > 1 else ""
    if comando == "impara":
        impara()
        print(f"Salvato in {FILE_MODELLO.name}. Se gemello.py e' acceso, lo usa da subito.")
    elif comando == "mostra":
        r = Rilevatore()
        r.aggiorna()
        print(r.descrizione())
    else:
        raise SystemExit("Uso:  .venv\\Scripts\\python anomalie.py impara   oppure   ... anomalie.py mostra")


if __name__ == "__main__":
    main()
