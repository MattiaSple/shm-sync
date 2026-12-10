"""SHM-Sync - Il classificatore del tipo di vibrazione (formato degli esempi: contratto G di INTERFACCE.md).

Che cosa fa: dall'"impronta" di un evento (i numeri che il nodo manda nei suoi 32 byte, contratto A) dice che tipo di
vibrazione e' stata: lavori, traffico o scossa. Risponde con un'etichetta e una
SICUREZZA (da 0 a 1).
Se la sicurezza e' sotto [classificatore] sicurezza_minima, dice "non_riconosciuto" invece di tirare a indovinare.

Il modello e' un Random Forest (scikit-learn, modulo 6 del corso): tanti alberi di decisione, ognuno addestrato su un
campione diverso degli esempi; ognuno vota, e la sicurezza e' la parte dei voti andata all'etichetta scelta.
Impara dagli esempi etichettati di esempi.csv (84: lavori, traffico, scossa), raccolti da esempi.py. Li genera
l'edificio virtuale C (vibrazioni.py, pulsante "Allenamento" di nodo_virtuale.py): sono simulati, e lo diciamo apertamente.

Due parti:
  1. ADDESTRARE.   classificatore.py addestra   legge esempi.csv, controlla il modello con una validazione onesta
     (validazione incrociata stratificata e per gruppi: gli esempi dello stesso gruppo non finiscono mai uno da una parte
     e uno dall'altra; poi una prova "una sessione di esempi tenuta da parte"), stampa la matrice di confusione, quali numeri
     hanno pesato di piu', il confronto con modelli piu' semplici, e salva:
        classificatore.joblib            il modello addestrato (gemello.py se ne accorge da solo e lo usa)
        classificatore_riepilogo.txt     tutto cio' che e' stato stampato, da mostrare all'orale
     classificatore.py mostra            stampa di nuovo il riepilogo salvato.
  2. USARE.   gemello.py a ogni evento chiama Classificatore.classifica() UNA volta sola, al fine_evento: il modello
     guarda la prima finestra (messaggio inizio_evento, se c'e') e il riassunto dell'evento intero con la durata.
     Non c'e' un modello "rapido" all'inizio dell'evento (dai soli primi 5 s): sarebbe il meno affidabile,
     e due modelli raddoppierebbero i controlli. Il tipo arriva quindi a evento finito.
     Se classificatore.joblib non c'e' ancora, gemello.py funziona lo stesso e il tipo resta vuoto (null).

I numeri usati (le "caratteristiche") vengono SOLO dal messaggio del nodo: RMS, picco, le 4 bande, % sopra soglia, durata,
se la frequenza e' affidabile. NON si usano: la frequenza in Hz, temperatura, inclinazione, segnale radio, ora del giorno,
numero del nodo. Dicono quale edificio e quale giorno, non che vibrazione: il modello imparerebbe quelli.

ATTENZIONE: joblib.load esegue il contenuto del file. Caricare solo un classificatore.joblib fatto da noi.
"""
import csv
import math
import sys
from collections import Counter

from collegamenti import CARTELLA, ora_da_testo, ora_testo

FILE_ESEMPI = CARTELLA / "esempi.csv"
FILE_MODELLO = CARTELLA / "classificatore.joblib"
FILE_RIEPILOGO = CARTELLA / "classificatore_riepilogo.txt"

# Le etichette ammesse, tre: lavori (dentro il palazzo o
# in strada, tutti "lavori"), traffico (auto e camion), scossa (il terreno che si muove: camion forte e terremoto insieme).
# Gli esempi li genera l'edificio virtuale C (vibrazioni.py, "Allenamento"); la scossa si prova dal vivo anche sui nodi veri.
# Quello che non somiglia a nessuno dei tre resta "non riconosciuto" (sicurezza sotto la soglia): non si allena.
# Tre tipi ben distinti invece di sei (camion e terremoto, per esempio, sui banchi si somigliano troppo).
ETICHETTE = ("lavori", "traffico", "scossa")
NON_RICONOSCIUTO = "non_riconosciuto"
SICUREZZA_PREDEFINITA = 0.6

BANDE = ("banda_lenta", "banda_media", "banda_veloce", "banda_molto_veloce")   # come nella tabella misure (contratto C.2)
CAMPI = ("rms", "picco", "freq", "sopra_soglia_pct", "durata_s") + BANDE
DURATA_FINESTRA_S = 5.12       # una finestra del nodo: 128 valori a 25 al secondo
FINESTRE_DI_CALMA = 6          # i 30 s di calma che chiudono l'evento (6 finestre): il nodo li somma nel riassunto di fine evento

# I numeri che il modello guarda. i_ = la prima finestra (messaggio inizio_evento), f_ = l'evento intero (fine_evento).
# L'ordine conta: e' lo stesso in addestramento e nell'uso, e si salva con il modello.
PER_FINESTRA = ("rms", "picco", "cresta", "sopra_soglia_pct", "freq_valida",
                "quota_lenta", "quota_media", "quota_veloce", "quota_molto_veloce")
CARATTERISTICHE_COMPLETE = (tuple("i_" + n for n in PER_FINESTRA) + tuple("f_" + n for n in PER_FINESTRA)
                            + ("f_durata_s", "f_rms_attivo"))

SPIEGAZIONI = {
    "rms": "vibrazione media (RMS, m/s2)", "picco": "scossa piu' forte (m/s2)",
    "cresta": "picco / RMS: alto = a colpi, basso = continua", "sopra_soglia_pct": "% del tempo sopra la soglia",
    "freq_valida": "la frequenza era affidabile (1) o no (0)", "quota_lenta": "parte della vibrazione nella banda 0,5-3 Hz",
    "quota_media": "parte nella banda 3-10 Hz", "quota_veloce": "parte nella banda 10-25 Hz",
    "quota_molto_veloce": "parte nella banda 25-50 Hz", "durata_s": "durata dell'evento (s)",
    "rms_attivo": "RMS stimato senza i 30 s di calma finali",
}


# ===================== 1. DAI MESSAGGI AI NUMERI =====================

def misura_piatta(m):
    """Un messaggio del nodo nella forma della tabella misure (contratto C.2): funziona sia con il JSON di MQTT
    (contratto B, con "bande": {...}) sia con una riga di InfluxDB (banda_lenta, ...). None resta None."""
    if m is None:
        return None
    bande = m.get("bande") or {}
    p = {k: m.get(k) for k in ("rms", "picco", "freq", "sopra_soglia_pct", "durata_s")}
    for b in BANDE:
        p[b] = m[b] if b in m else bande.get(b[len("banda_"):])
    return p


def numero(x):
    """Un valore come numero con la virgola; quello che manca diventa NaN ("non disponibile": il Random Forest lo sa trattare)."""
    if x is None or x == "":
        return math.nan
    if isinstance(x, str):
        x = x.replace(",", ".")       # se esempi.csv e' passato da Excel in italiano
    try:
        return float(x)
    except ValueError:
        return math.nan


def dividi(a, b):
    return a / b if b > 0 else math.nan       # con b NaN il confronto e' falso: NaN


def caratteristiche_finestra(p, prefisso):
    """I numeri di un messaggio (inizio_evento o fine_evento). p None = messaggio perso: tutto NaN."""
    if p is None:
        return {prefisso + n: math.nan for n in PER_FINESTRA}
    rms, picco = numero(p.get("rms")), numero(p.get("picco"))
    bande = [numero(p.get(b)) for b in BANDE]
    totale = sum(bande)
    c = {prefisso + "rms": rms, prefisso + "picco": picco, prefisso + "cresta": dividi(picco, rms),
         prefisso + "sopra_soglia_pct": numero(p.get("sopra_soglia_pct")),
         prefisso + "freq_valida": 0.0 if p.get("freq") in (None, "") else 1.0}
    for b, v in zip(BANDE, bande):
        c[prefisso + "quota_" + b[len("banda_"):]] = dividi(v, totale)
    return c


def caratteristiche(inizio, fine=None):
    """Dal messaggio di inizio (puo' mancare) e da quello di fine evento (manca finche' l'evento non e' finito)
    al dizionario {nome: numero} di CARATTERISTICHE_COMPLETE. Si usa uguale per addestrare e per classificare."""
    c = caratteristiche_finestra(misura_piatta(inizio), "i_")
    f = misura_piatta(fine)
    c.update(caratteristiche_finestra(f, "f_"))
    durata = numero(f.get("durata_s")) if f else math.nan
    c["f_durata_s"] = durata
    # Il riassunto di fine evento e' la media di TUTTE le finestre, comprese le 6 di calma finali: per un colpo di 5 s
    # la media e' fatta per 6/7 di calma. Qui si stima la vibrazione delle sole finestre "attive".
    attive = max(1.0, durata / DURATA_FINESTRA_S) if durata == durata else math.nan
    c["f_rms_attivo"] = c["f_rms"] * (attive + FINESTRE_DI_CALMA) / attive if attive == attive else math.nan
    return c


def vettore(c, nomi):
    return [c.get(n, math.nan) for n in nomi]


# ===================== 2. USARE IL MODELLO (gemello.py) =====================

class Classificatore:
    """Carica classificatore.joblib (se c'e') e risponde "che tipo di vibrazione e'". Se il file cambia lo ricarica da solo."""

    def __init__(self, file=FILE_MODELLO, sicurezza_minima=SICUREZZA_PREDEFINITA):
        self.file = file
        self.sicurezza_minima = sicurezza_minima
        self.modello = None           # il dizionario salvato da addestra()
        self.ora_file = None

    @classmethod
    def da_impostazioni(cls, imp, file=FILE_MODELLO):
        sicurezza = imp.getfloat("classificatore", "sicurezza_minima", fallback=SICUREZZA_PREDEFINITA)
        c = cls(file, min(max(sicurezza, 0.0), 1.0))
        c.aggiorna()
        return c

    def aggiorna(self):
        """Ricarica il file se e' nuovo o e' cambiato. Vero se e' cambiato qualcosa (da scrivere a chi guarda)."""
        if not self.file.exists():
            cambiato = self.modello is not None or self.ora_file is not None
            self.modello, self.ora_file = None, None
            return cambiato
        ora = self.file.stat().st_mtime
        if ora == self.ora_file:
            return False
        self.ora_file = ora
        try:
            import joblib                 # arriva insieme a scikit-learn (requirements.txt)
            m = joblib.load(self.file)
            # Basta "modello_completo": un file vecchio, con anche il modello rapido di prima, si carica lo stesso
            # (il rapido resta nel file ma non si usa piu').
            if not isinstance(m, dict) or m.get("v") != 1 or "modello_completo" not in m:
                raise ValueError("formato sconosciuto")
            self.modello = m
        except Exception as errore:       # un file rovinato non deve fermare il gemello
            print(f"Classificatore: {self.file.name} non si legge ({type(errore).__name__}): continuo senza.")
            self.modello = None
        return True

    def descrizione(self):
        if self.modello is None:
            return (f"Classificatore: manca {self.file.name}: il tipo di vibrazione resta vuoto "
                    "(prima gli esempi in esempi.csv, poi  classificatore.py addestra).")
        m = self.modello
        return (f"Classificatore: pronto ({m['esempi']} esempi del {m['creato']}, tipi: {', '.join(m['etichette'])}; "
                f"sotto il {self.sicurezza_minima:.0%} di sicurezza dice \"non riconosciuto\").")

    def classifica(self, inizio, fine=None):
        """inizio, fine: i messaggi del nodo (JSON di MQTT o righe di InfluxDB). Serve il messaggio di FINE evento; quello di
        inizio e' facoltativo (se si e' perso, i suoi numeri valgono NaN).
        Restituisce {"tipo", "sicurezza", "probabile"} oppure None (nessun modello, o evento non ancora finito)."""
        if self.modello is None or fine is None:
            return None
        modello = self.modello["modello_completo"]
        import numpy as np
        nomi = self.modello["caratteristiche_complete"]
        x = np.array([vettore(caratteristiche(inizio, fine), nomi)], dtype=float)
        prob = modello.predict_proba(x)[0]
        k = int(np.argmax(prob))
        sicurezza = float(prob[k])
        probabile = str(modello.classes_[k])
        return {"tipo": probabile if sicurezza >= self.sicurezza_minima else NON_RICONOSCIUTO,
                "sicurezza": round(sicurezza, 2), "probabile": probabile}


def riga_classificazione(edificio, dati, evento, risultato):
    """La riga della tabella "classificazioni" (contratto C.6), scritta dalla regola 5 di EMQX come quella dei gemelli.
    Una riga per evento, scritta a fine evento. L'ora e' quella dell'inizio dell'evento."""
    from confronto import testo_per_riga
    inizio = ora_da_testo(evento.get("inizio")) if evento else None
    durata = float((evento or {}).get("durata_s") or 0)
    riga = (f"classificazioni,edificio={edificio},dati={dati} tipo={testo_per_riga(risultato['tipo'])},"
            f"probabile={testo_per_riga(risultato['probabile'])},sicurezza={float(risultato['sicurezza'])},"
            f"durata_s={durata}")
    return riga + (f" {int(inizio.timestamp() * 1000)}" if inizio else "")


# ===================== 3. ADDESTRARE E CONTROLLARE =====================

def leggi_esempi(file=FILE_ESEMPI):
    """esempi.csv (lo scrive esempi.py raccogli) -> lista di dizionari. Separatore ";" (si apre bene con Excel in italiano)."""
    if not file.exists():
        raise SystemExit(f"Manca {file.name}: prima \"Allenamento\" in nodo_virtuale.py, poi  esempi.py raccogli simulati")
    with open(file, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def messaggi_da_esempio(r):
    """Una riga di esempi.csv -> (messaggio di inizio o None, messaggio di fine)."""
    inizio = {k: r.get("i_" + k) for k in CAMPI} if r.get("i_rms") not in (None, "") else None
    fine = {k: r.get("f_" + k) for k in CAMPI}
    for m in (inizio, fine):
        if m is not None and m.get("freq") == "":
            m["freq"] = None
    return inizio, fine


def tabella(esempi, nomi):
    """Gli esempi -> X (numeri), y (etichette), gruppi (i telai scossi insieme stanno insieme), sessioni."""
    import numpy as np
    X, y, gruppi, sessioni = [], [], [], []
    for r in esempi:
        inizio, fine = messaggi_da_esempio(r)
        X.append(vettore(caratteristiche(inizio, fine), nomi))
        y.append(r["etichetta"])
        gruppi.append(r.get("gruppo") or r.get("evento"))
        sessioni.append(r.get("sessione") or "?")
    return np.array(X, dtype=float), np.array(y), np.array(gruppi), np.array(sessioni)


def nuova_foresta(seme=0):
    """Il Random Forest. class_weight="balanced": un tipo con pochi esempi pesa come uno con tanti (classi sbilanciate)."""
    from sklearn.ensemble import RandomForestClassifier
    return RandomForestClassifier(n_estimators=300, class_weight="balanced", random_state=seme, n_jobs=1)


def altri_modelli():
    """I modelli con cui confrontarlo: rispondono alla domanda "perche' proprio il Random Forest?" con i NOSTRI dati."""
    from sklearn.dummy import DummyClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.neighbors import KNeighborsClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.svm import SVC
    from sklearn.tree import DecisionTreeClassifier
    return [
        ("sempre il tipo piu' frequente (riferimento)", lambda: DummyClassifier(strategy="most_frequent")),
        ("poche soglie (un albero alto 3)", lambda: DecisionTreeClassifier(max_depth=3, class_weight="balanced", random_state=0)),
        ("un solo albero intero", lambda: DecisionTreeClassifier(class_weight="balanced", random_state=0)),
        ("kNN (3 vicini)", lambda: make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), KNeighborsClassifier(3))),
        ("SVM", lambda: make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), SVC(class_weight="balanced"))),
        ("Random Forest (il nostro)", nuova_foresta),
    ]


def quante_parti(y, gruppi):
    """In quante parti dividere per la validazione: al massimo 5, e non piu' dei gruppi del tipo che ne ha meno."""
    per_tipo = {t: len(set(gruppi[y == t])) for t in set(y)}
    return min(5, min(per_tipo.values())), per_tipo


def divisioni(y, gruppi, parti, seme):
    from sklearn.model_selection import StratifiedGroupKFold
    import numpy as np
    return list(StratifiedGroupKFold(n_splits=parti, shuffle=True, random_state=seme).split(np.zeros(len(y)), y, gruppi))


def previsioni_fuori(fabbrica, X, y, tagli):
    """Ogni esempio viene previsto da un modello che NON l'ha mai visto. Restituisce (etichette previste, probabilita', classi)."""
    import numpy as np
    classi = np.array(sorted(set(y)))
    previste = np.empty(len(y), dtype=object)
    prob = np.zeros((len(y), len(classi)))
    for allena, prova in tagli:
        m = fabbrica().fit(X[allena], y[allena])
        previste[prova] = m.predict(X[prova])
        if hasattr(m, "predict_proba"):
            p = m.predict_proba(X[prova])
            for j, c in enumerate(m.classes_):
                prob[prova, int(np.searchsorted(classi, c))] = p[:, j]
    return previste.astype(str), prob, classi


def punteggi(y, previste):
    from sklearn.metrics import accuracy_score, balanced_accuracy_score, f1_score
    return {"accuratezza": accuracy_score(y, previste), "accuratezza_bilanciata": balanced_accuracy_score(y, previste),
            "f1_macro": f1_score(y, previste, average="macro", zero_division=0)}


def media_e_dispersione(valori):
    import numpy as np
    return float(np.mean(valori)), float(np.std(valori))


def testo_matrice(y, previste, classi):
    """La matrice di confusione: una riga per il tipo vero, una colonna per quello previsto. Sulla diagonale gli indovinati."""
    from sklearn.metrics import confusion_matrix
    m = confusion_matrix(y, previste, labels=classi)
    larghezza = max(10, max(len(c) for c in classi) + 1)
    righe = ["vero \\ previsto".ljust(larghezza) + "".join(c[:9].rjust(10) for c in classi) + "   richiamo"]
    for i, c in enumerate(classi):
        totale = m[i].sum()
        richiamo = f"{m[i, i] / totale:.0%}" if totale else "--"
        righe.append(c.ljust(larghezza) + "".join(str(v).rjust(10) for v in m[i]) + richiamo.rjust(11))
    precisioni = [f"{m[j, j] / m[:, j].sum():.0%}" if m[:, j].sum() else "--" for j in range(len(classi))]
    righe.append("precisione".ljust(larghezza) + "".join(p.rjust(10) for p in precisioni))
    return righe


def addestra(file_esempi=FILE_ESEMPI, file_modello=FILE_MODELLO, file_riepilogo=FILE_RIEPILOGO, ripetizioni=5,
             sicurezza_minima=SICUREZZA_PREDEFINITA, confronta=True):
    """Controlla il Random Forest con una validazione onesta, poi lo addestra su tutti gli esempi e lo salva."""
    import warnings
    import joblib
    import numpy as np
    import sklearn
    from sklearn.inspection import permutation_importance
    from sklearn.model_selection import LeaveOneGroupOut

    warnings.filterwarnings("ignore", category=UserWarning)     # avvisi di scikit-learn sulle classi piccole: li diciamo noi
    testo = []

    def scrivi(riga=""):
        print(riga)
        testo.append(riga)

    esempi = [r for r in leggi_esempi(file_esempi) if r.get("etichetta") in ETICHETTE]
    if not esempi:
        raise SystemExit(f"In {file_esempi.name} non c'e' nessun esempio con un'etichetta valida ({', '.join(ETICHETTE)}).")
    X, y, gruppi, sessioni = tabella(esempi, CARATTERISTICHE_COMPLETE)
    conta = Counter(y)
    scrivi(f"=== Classificatore del tipo di vibrazione: {len(y)} esempi da {file_esempi.name} ({ora_testo()}) ===")
    if any(str(r.get("simulato")).lower() == "true" for r in esempi):
        scrivi("ATTENZIONE: ci sono esempi SIMULATI (edificio virtuale C): il modello e' provato su quelli; sui nodi veri "
               "va controllato con prove dal vivo.")
    scrivi("Esempi per tipo e per sessione di prove:")
    nomi_sessioni = sorted(set(sessioni))
    scrivi("  " + "tipo".ljust(12) + "".join(s[:12].rjust(13) for s in nomi_sessioni) + "   totale")
    for t in sorted(conta):
        scrivi("  " + t.ljust(12) + "".join(str(int(np.sum((y == t) & (sessioni == s)))).rjust(13) for s in nomi_sessioni)
               + str(conta[t]).rjust(9))
    if len(conta) < 2:
        raise SystemExit("Serve almeno due tipi diversi di vibrazione per addestrare un classificatore.")
    parti, per_tipo = quante_parti(y, gruppi)
    if parti < 2:
        pochi = ", ".join(t for t, n in per_tipo.items() if n < 2)
        raise SystemExit(f"Troppo pochi esempi: {pochi} ha una prova sola. Ne servono almeno 2 per tipo per controllare il modello "
                         "(meglio 20-30).")
    deboli = [t for t, n in conta.items() if n < 10]
    if deboli:
        scrivi(f"ATTENZIONE: pochi esempi per {', '.join(deboli)} (meno di 10): i numeri qui sotto ballano molto.")

    # --- 1. validazione incrociata stratificata per gruppi, ripetuta ---
    scrivi()
    scrivi(f"1. VALIDAZIONE INCROCIATA: {parti} parti, ripetuta {ripetizioni} volte con divisioni diverse. Ogni esempio viene")
    scrivi("   previsto da un modello che non l'ha mai visto; gli esempi dello stesso gruppo stanno sempre nella stessa parte.")
    tutte_divisioni = [divisioni(y, gruppi, parti, seme) for seme in range(ripetizioni)]
    risultati = []
    for seme, tagli in enumerate(tutte_divisioni):
        previste, prob, classi = previsioni_fuori(lambda: nuova_foresta(seme), X, y, tagli)
        risultati.append((previste, prob, punteggi(y, previste)))   # classi: le stesse a ogni ripetizione (sono tutte in y)
    for nome in ("accuratezza", "accuratezza_bilanciata", "f1_macro"):
        m, d = media_e_dispersione([r[2][nome] for r in risultati])
        scrivi(f"   {nome.replace('_', ' ')}: {m:.0%} (+-{d:.0%})")
    scrivi(f"   (a caso, con {len(conta)} tipi, l'accuratezza bilanciata sarebbe circa {1 / len(conta):.0%})")
    previste, prob, _ = risultati[0]
    scrivi()
    scrivi("   Matrice di confusione (prima ripetizione: ogni esempio contato una volta):")
    for r in testo_matrice(y, previste, classi):
        scrivi("   " + r)

    # --- 2. la sicurezza minima: quanti riconosciuti e quanti giusti ---
    scrivi()
    scrivi("2. SICUREZZA MINIMA: sotto questa soglia il programma dice \"non riconosciuto\".")
    scrivi("   soglia   riconosciuti   giusti tra i riconosciuti")
    migliore = prob.max(axis=1)
    scelta = classi[prob.argmax(axis=1)]
    for soglia in (0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        presi = migliore >= soglia
        giusti = f"{np.mean(scelta[presi] == y[presi]):.0%}" if presi.any() else "--"
        segno = "   <- in impostazioni.ini" if abs(soglia - sicurezza_minima) < 1e-9 else ""
        scrivi(f"   {soglia:>6.0%}   {np.mean(presi):>12.0%}   {giusti:>24}{segno}")

    # --- 3. un giorno tenuto da parte: il modello ha imparato la vibrazione o il giorno? ---
    scrivi()
    if len(nomi_sessioni) >= 2:
        scrivi("3. UNA SESSIONE TENUTA DA PARTE: si addestra sulle altre e si prova su quella (la prova piu' onesta).")
        for allena, prova in LeaveOneGroupOut().split(X, y, sessioni):
            visti = set(y[allena])
            nuovi = sorted(set(y[prova]) - visti)
            m = nuova_foresta().fit(X[allena], y[allena])
            giuste = np.mean(m.predict(X[prova]) == y[prova])
            nota = f"  (tipi mai visti nelle altre sessioni: {', '.join(nuovi)})" if nuovi else ""
            scrivi(f"   sessione {sessioni[prova][0]}: {len(prova)} esempi, {giuste:.0%} giusti{nota}")
    else:
        scrivi("3. UNA SESSIONE TENUTA DA PARTE: non si puo', c'e' una sola sessione di prove. Fatene almeno due, in giorni diversi:")
        scrivi("   altrimenti non si sa se il modello ha imparato la vibrazione o il giorno (posizione, forza della mano, rumore).")

    # --- 4. quali numeri pesano di piu' ---
    scrivi()
    scrivi("4. QUALI NUMERI PESANO DI PIU' (permutazione: quanto peggiora l'accuratezza bilanciata se quel numero si mescola a caso,")
    scrivi("   misurato sugli esempi mai visti; vicino a 0 = da solo non serve. Se due numeri dicono la stessa cosa, mescolarne uno")
    scrivi("   non cambia niente e tutti e due danno 0: per questo accanto c'e' anche il peso dentro il modello, che pero' tende a")
    scrivi("   premiare i numeri con tanti valori diversi)")
    pesi = np.zeros(len(CARATTERISTICHE_COMPLETE))
    for allena, prova in tutte_divisioni[0]:
        m = nuova_foresta().fit(X[allena], y[allena])
        r = permutation_importance(m, X[prova], y[prova], scoring="balanced_accuracy", n_repeats=5, random_state=0, n_jobs=1)
        pesi += r.importances_mean / len(tutte_divisioni[0])
    finale = nuova_foresta().fit(X, y)
    for i in np.argsort(-pesi):
        nome = CARATTERISTICHE_COMPLETE[i]
        parte = "prima finestra" if nome.startswith("i_") else "evento intero"
        scrivi(f"   {pesi[i]:+.3f}   {nome:<22} {SPIEGAZIONI[nome[2:]]} ({parte}; peso nel modello {finale.feature_importances_[i]:.3f})")

    # --- 5. il confronto con modelli piu' semplici ---
    confronto = {}
    if confronta:
        scrivi()
        scrivi("5. CONFRONTO CON ALTRI MODELLI (stesse divisioni, accuratezza bilanciata media):")
        for nome, fabbrica in altri_modelli():
            valori = [punteggi(y, previsioni_fuori(fabbrica, X, y, tagli)[0])["accuratezza_bilanciata"] for tagli in tutte_divisioni]
            m, d = media_e_dispersione(valori)
            confronto[nome] = round(m, 3)
            scrivi(f"   {nome:<45} {m:.0%} (+-{d:.0%})")

    # --- salvataggio: un solo modello, quello che guarda l'evento intero ---
    valutazione = {k: round(media_e_dispersione([r[2][k] for r in risultati])[0], 3)
                   for k in ("accuratezza", "accuratezza_bilanciata", "f1_macro")}
    joblib.dump({"v": 1, "creato": ora_testo(), "esempi": len(y), "etichette": sorted(conta),
                 "caratteristiche_complete": list(CARATTERISTICHE_COMPLETE),
                 "modello_completo": finale, "sklearn": sklearn.__version__,
                 "valutazione": valutazione, "confronto": confronto}, file_modello)
    scrivi()
    scrivi(f"Salvato {file_modello.name} (addestrato su tutti i {len(y)} esempi). Se gemello.py e' acceso, lo usa da subito.")
    file_riepilogo.write_text("\n".join(testo) + "\n", encoding="utf-8")
    print(f"Riepilogo in {file_riepilogo.name}.")
    return valutazione


def main():
    comando = sys.argv[1] if len(sys.argv) > 1 else ""
    if comando == "addestra":
        sicurezza = SICUREZZA_PREDEFINITA
        try:                                   # le impostazioni servono solo per la soglia: senza, vale 0,6
            from collegamenti import FILE_IMPOSTAZIONI
            import configparser
            imp = configparser.ConfigParser()
            imp.read(FILE_IMPOSTAZIONI, encoding="utf-8")
            sicurezza = imp.getfloat("classificatore", "sicurezza_minima", fallback=SICUREZZA_PREDEFINITA)
        except (ValueError, configparser.Error):
            pass
        addestra(sicurezza_minima=sicurezza)
    elif comando == "mostra":
        if not FILE_RIEPILOGO.exists():
            raise SystemExit(f"Manca {FILE_RIEPILOGO.name}: lancia prima  classificatore.py addestra")
        print(FILE_RIEPILOGO.read_text(encoding="utf-8"))
    else:
        print(__doc__)
        print("Uso:  .venv\\Scripts\\python classificatore.py addestra   oppure   ... classificatore.py mostra")


if __name__ == "__main__":
    main()
