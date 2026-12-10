"""SHM-Sync - La normalita' di ogni edificio e la sua salute (formato: contratto F di INTERFACCE.md, parte "salute").

Due parti:
  1. LA FOTOGRAFIA DA SANO.  "normalita.py impara"  legge dal database le misure delle ultime ore (quante:
     [salute] ore_impara) e si annota, per ogni edificio, com'e' "normale": la frequenza propria (corretta per la
     temperatura con una retta robusta, la regressione di Huber), l'inclinazione (roll e pitch), la vibrazione di
     fondo. La salva in normalita.json. NON si aggiorna da sola: un edificio che si danneggia piano piano non deve
     diventare il nuovo "normale". Si rifa' a mano, quando si sa che l'edificio e' sano.
  2. IL VOTO ALLA SALUTE.  gemello.py, a ogni messaggio, confronta l'edificio con la sua fotografia. Il voto parla SOLO
     del danno, cioe' di cio' che dicono le misure (decisione del 02/12):
       allarme      frequenza sotto la normale di oltre freq_allarme_pct, oppure inclinazione spostata di oltre incl_allarme_gradi;
       attenzione   frequenza sotto di oltre freq_attenzione_pct, oppure inclinazione spostata di oltre incl_attenzione_gradi;
       sano         nessuna di queste;
       sconosciuto  non si puo' giudicare: manca la fotografia, il nodo tace, il sensore e' in errore, il gateway e' spento
                    (per gli edifici veri). Questi sono PROBLEMI TECNICI: su Telegram hanno un messaggio loro (gemello.py),
                    non un "attenzione".
     LA REGOLA DEI 3 DI FILA: il colore di una grandezza cambia solo quando di_fila misure di fila dicono la stessa cosa,
     in tutte e due le direzioni (per salire e per scendere). Una misura sola puo' essere un disturbo, tre di fila no;
     e un valore che balla intorno alla soglia non fa cambiare colore avanti e indietro.
     La scossa forte non entra piu' nel voto: un colpo non e' un danno (se ha fatto danni, li dicono frequenza e
     inclinazione); il picco resta nel database e in Grafana.
     Non c'e' una "tendenza" (una retta sull'ultima ora per avvisare prima della soglia): sui banchi non si vedrebbe
     mai e gli avvisi li danno gia' le soglie, con la regola dei "3 di fila".
Tutti i numeri stanno in impostazioni.ini, sezione [salute].

Uso, dalla cartella python di SHM-Sync:
  .venv\\Scripts\\python normalita.py impara          fa la fotografia di tutti (gemello.py se ne accorge da solo e la usa)
  .venv\\Scripts\\python normalita.py impara A        rifa' solo quella dell'edificio A (gli altri restano)
  .venv\\Scripts\\python normalita.py impara A 0.5    ...guardando le ultime 0,5 ore invece di [salute] ore_impara
  .venv\\Scripts\\python normalita.py mostra          stampa la fotografia salvata
"""
import json
import sys
from collections import deque

import numpy as np

from collegamenti import CARTELLA, adesso, chiedi_influxdb, leggi_edifici, leggi_impostazioni, ora_da_testo, ora_testo

FILE_NORMALITA = CARTELLA / "normalita.json"
GRAVITA = {"sconosciuto": 0, "sano": 1, "attenzione": 2, "allarme": 3}
ESCURSIONE_MINIMA_C = 0.3      # sotto questa variazione di temperatura la correzione non si puo' stimare
SPARSA_PCT = 5.0               # frequenza "sparsa" nella fotografia: dispersione oltre il 5% della normale

# I numeri di [salute] in impostazioni.ini; se una riga manca vale questo (sono i valori per la demo).
VALORI_DEMO = {
    "ore_impara": 0.25, "misure_minime": 10,
    "freq_attenzione_pct": 5.0, "freq_allarme_pct": 10.0, "di_fila": 3,
    "incl_attenzione_gradi": 0.3, "incl_allarme_gradi": 1.0,
    "persi_attenzione": 10,                                     # oltre: "Problema tecnico" (la radio perde messaggi)
}


def leggi_soglie(imp):
    soglie = {k: imp.getfloat("salute", k, fallback=v) for k, v in VALORI_DEMO.items()}
    for k in ("misure_minime", "di_fila", "persi_attenzione"):
        soglie[k] = int(soglie[k])
    return soglie


def filtro_dati(quali):
    """Il pezzo di SQL che sceglie le misure simulate, quelle vere o tutte ([dati] quali, come gemello.py)."""
    if quali == "misti":
        return ""
    return f"simulato = '{'true' if quali == 'simulati' else 'false'}' AND "


def storia(imp, nodo, ore, quali):
    """Le misure di un nodo nelle ultime ore, dalla piu' vecchia alla piu' nuova (righe di InfluxDB)."""
    minuti = max(1, round(ore * 60))
    sql = (f"SELECT time, tipo, freq, temp, roll, pitch, rms FROM misure WHERE nodo = '{nodo}' AND {filtro_dati(quali)}"
           f"time >= now() - INTERVAL '{minuti} minutes' ORDER BY time")
    return chiedi_influxdb(imp, sql)


# ===================== 1. LA FOTOGRAFIA DA SANO =====================

def mediana_e_dispersione(valori):
    """La mediana e la dispersione robusta (MAD x 1,4826: per misure "normali" vale come la deviazione standard).
    Tutte e due non si fanno spostare da qualche misura strana."""
    v = np.asarray(valori, dtype=float)
    m = float(np.median(v))
    return m, float(1.4826 * np.median(np.abs(v - m)))


def stima_frequenza(coppie):
    """coppie = [(freq, temp o None), ...] -> la frequenza normale e come dipende dalla temperatura.
    Se la temperatura e' cambiata abbastanza: una retta robusta (regressione di Huber)
        freq attesa = normale + pendenza x (temp - temp_rif)
    che non si fa ingannare da qualche frequenza sbagliata. Altrimenti: la mediana, senza correzione."""
    risultato = {"n": len(coppie), "affidabile": True, "temp_rif": None, "pendenza_hz_grado": None}
    con_temp = [(f, t) for f, t in coppie if t is not None]
    if len(con_temp) >= len(coppie) / 2:
        f = np.array([c[0] for c in con_temp], dtype=float)
        t = np.array([c[1] for c in con_temp], dtype=float)
        risultato["temp_rif"] = round(float(np.median(t)), 2)
        if t.std() >= ESCURSIONE_MINIMA_C:
            from sklearn.linear_model import HuberRegressor
            x = (t - risultato["temp_rif"]).reshape(-1, 1)
            modello = HuberRegressor(max_iter=1000).fit(x, f)
            _, dispersione = mediana_e_dispersione(f - modello.predict(x))
            risultato.update(normale=round(float(modello.intercept_), 3), dispersione=round(dispersione, 3),
                             pendenza_hz_grado=round(float(modello.coef_[0]), 4))
            return risultato
    normale, dispersione = mediana_e_dispersione([f for f, _ in coppie])
    risultato.update(normale=round(normale, 3), dispersione=round(dispersione, 3))
    return risultato


def fotografa(righe, soglie):
    """Dalla storia di un nodo alla sua fotografia da sano. Inclinazione e vibrazione di fondo dai periodici
    (l'edificio a riposo); la frequenza da tutti i messaggi in cui e' valida."""
    minime = soglie["misure_minime"]
    periodici = [r for r in righe if r.get("tipo") == "periodico"]
    foto = {"misure": len(righe), "periodici": len(periodici), "freq": None, "roll": None, "pitch": None,
            "rms_fondo": None, "note": []}
    for campo, chiave in (("roll", "roll"), ("pitch", "pitch"), ("rms", "rms_fondo")):
        valori = [r[campo] for r in periodici if r.get(campo) is not None]
        if len(valori) >= minime:
            m, d = mediana_e_dispersione(valori)
            foto[chiave] = {"normale": round(m, 3), "dispersione": round(d, 3), "n": len(valori)}
    if foto["roll"] is None:
        foto["note"].append(f"solo {len(periodici)} messaggi periodici (ne servono {minime}): inclinazione non giudicata")
    coppie = [(r["freq"], r.get("temp")) for r in righe if r.get("freq") is not None]
    if len(coppie) < minime:
        foto["note"].append(f"solo {len(coppie)} frequenze valide (ne servono {minime}): frequenza non giudicata")
    else:
        foto["freq"] = stima_frequenza(coppie)
        if foto["freq"]["dispersione"] > SPARSA_PCT / 100 * foto["freq"]["normale"]:
            foto["freq"]["affidabile"] = False
            foto["note"].append("frequenze troppo sparse (il nodo e' su un telaio?): frequenza non giudicata")
    return foto


def freq_attesa(f, temp):
    """La frequenza che l'edificio sano avrebbe a questa temperatura."""
    if f["pendenza_hz_grado"] is None or temp is None:
        return f["normale"]
    return f["normale"] + f["pendenza_hz_grado"] * (temp - f["temp_rif"])


def descrivi(edificio, foto):
    """La fotografia in poche righe, per il Prompt dei comandi."""
    righe = [f"[{edificio}] nodo {foto.get('nodo')}: {foto['misure']} messaggi, di cui {foto['periodici']} periodici"]
    f = foto["freq"]
    if f:
        corr = (f"; con la temperatura: {f['pendenza_hz_grado']:+.4f} Hz per grado (rif. {f['temp_rif']} C)"
                if f["pendenza_hz_grado"] is not None else "; senza correzione per la temperatura")
        righe.append(f"     frequenza normale {f['normale']} Hz (+-{f['dispersione']}, {f['n']} valori){corr}"
                     + ("" if f["affidabile"] else "  -> NON affidabile"))
    for campo in ("roll", "pitch"):
        if foto[campo]:
            righe.append(f"     {campo} normale {foto[campo]['normale']} gradi (+-{foto[campo]['dispersione']})")
    if foto["rms_fondo"]:
        righe.append(f"     vibrazione di fondo {foto['rms_fondo']['normale']} m/s2")
    righe += [f"     nota: {n}" for n in foto["note"]]
    return "\n".join(righe)


def impara(imp, solo=None, ore=None, stampa=True):
    """La fotografia di tutti gli edifici, oppure di uno solo (solo = "A"): gli altri restano come erano.
    ore: quante ore di misure guardare (senza: [salute] ore_impara).
    stampa=False: niente resoconto nella finestra (gemello.py lo riassume in una riga sola, con schermo.py)."""
    scrivi = print if stampa else (lambda *_: None)
    edifici = leggi_edifici(imp)
    if solo and solo not in edifici:
        raise SystemExit(f"Non c'e' nessun [edificio {solo}] in impostazioni.ini.")
    quali = imp.get("dati", "quali", fallback="simulati").strip()
    soglie = leggi_soglie(imp)
    ore = ore or soglie["ore_impara"]
    vecchia = carica_fotografia() if solo else None
    scrivi(f"=== Fotografia da sano{' di ' + solo if solo else ''}: ultime {ore} ore, dati {quali} ===")
    risultato = {"v": 1, "creata": ora_testo(), "dati": quali, "ore": ore,
                 "edifici": dict(vecchia["edifici"]) if vecchia else {}}
    for ed, info in edifici.items():
        if solo and ed != solo:
            continue
        foto = fotografa(storia(imp, info["nodo"], ore, quali), soglie)
        foto["nodo"] = info["nodo"]
        foto["creata"], foto["ore"] = risultato["creata"], ore      # ogni edificio puo' avere la sua
        risultato["edifici"][ed] = foto
        scrivi(descrivi(ed, foto))
    FILE_NORMALITA.write_text(json.dumps(risultato, indent=2, ensure_ascii=False), encoding="utf-8")
    scrivi(f"Salvata in {FILE_NORMALITA.name}. Se gemello.py e' acceso, la usa da subito.")


def carica_fotografia():
    """normalita.json -> il dizionario, oppure None se non c'e' ancora."""
    if not FILE_NORMALITA.exists():
        return None
    return json.loads(FILE_NORMALITA.read_text(encoding="utf-8"))


# ===================== 2. IL VOTO ALLA SALUTE =====================

class Salute:
    """Il voto alla salute di un edificio. Ricorda le ultime misure (per i "3 di fila") e il colore di ogni grandezza.
    Il voto lo da' calcola(), che guarda anche il collegamento del gemello (per sapere se si puo' giudicare)."""

    def __init__(self, soglie):
        self.soglie = soglie
        self.foto = None
        self.creata = None
        self.scost_freq = deque(maxlen=soglie["di_fila"])      # scostamenti % delle ultime frequenze valide
        self.spost_incl = deque(maxlen=soglie["di_fila"])      # spostamento piu' grande (roll o pitch), ultime misure
        self.livelli = {"frequenza": "sano", "inclinazione": "sano"}   # il colore di ogni grandezza (regola dei 3 di fila)
        self.freq_attesa = None
        self.variazione = {"roll": None, "pitch": None}
        self.taratura_da = None                                # /riparato: da quando si rifa' la fotografia (None = no)

    def dimentica(self):
        """Via le misure ricordate e i colori: appartengono a un'altra fotografia (o all'edificio prima della riparazione)."""
        self.scost_freq.clear()
        self.spost_incl.clear()
        self.livelli = {"frequenza": "sano", "inclinazione": "sano"}

    def inizia_taratura(self, ora=None):
        """/riparato: da ora si raccolgono misure per una fotografia nuova. Il voto non giudica piu' ("sconosciuto")
        e si dimenticano le misure di prima: appartengono all'edificio prima della riparazione."""
        self.taratura_da = ora or adesso()
        self.dimentica()

    def fine_taratura(self):
        """La fotografia nuova e' pronta: si torna a giudicare, da sano."""
        self.taratura_da = None
        self.dimentica()

    def usa_fotografia(self, foto, creata):
        if foto == self.foto and creata == self.creata:
            return                                             # e' cambiata quella di un altro edificio: la mia resta, e i ricordi con lei
        self.foto, self.creata = foto, creata
        self.dimentica()

    def ricordi(self):
        """Cio' che il voto deve ricordare dopo un riavvio: lo si conserva nel gemello, parte "memoria" (contratto F)."""
        return {"fotografia": self.creata,
                "scost_freq": [round(v, 2) for v in self.scost_freq],
                "spost_incl": [round(v, 2) for v in self.spost_incl],
                "livelli": dict(self.livelli),
                "taratura_da": ora_testo(self.taratura_da) if self.taratura_da else None}

    def riprendi(self, memoria, salute):
        """All'avvio: i ricordi conservati nel gemello e l'ultimo voto. Le misure e i colori valgono solo se la fotografia e'
        ancora quella: se e' stata rifatta a programma spento erano confrontati con un'altra."""
        if memoria.get("taratura_da"):                         # una taratura in corso continua dopo il riavvio
            self.taratura_da = ora_da_testo(memoria["taratura_da"])
        if self.foto is None or memoria.get("fotografia") != self.creata:
            return
        self.scost_freq.extend(memoria.get("scost_freq") or [])
        self.spost_incl.extend(memoria.get("spost_incl") or [])
        for grandezza, livello in (memoria.get("livelli") or {}).items():
            if grandezza in self.livelli and livello in GRAVITA:
                self.livelli[grandezza] = livello
        self.variazione.update(salute.get("variazione_incl_gradi") or {})
        self.freq_attesa = salute.get("freq_normale")

    def da_misura(self, m, temp_valida):
        """Le parti di una misura (contratto B) che contano per la salute. temp_valida = l'ultima temperatura valida.
        Un messaggio con il sensore in errore non si giudica: i suoi numeri non sono affidabili."""
        if self.foto is None or (m.get("stato") or {}).get("errore_sensore"):
            return
        s = self.soglie
        f = self.foto.get("freq")
        if m.get("freq") is not None and f and f["affidabile"]:
            self.freq_attesa = freq_attesa(f, m["temp"] if m.get("temp") is not None else temp_valida)
            self.scost_freq.append(100 * (m["freq"] - self.freq_attesa) / self.freq_attesa)
            sotto = [-v for v in self.scost_freq]               # quanto sotto la normale (positivo = calata)
            self.livelli["frequenza"] = self.nuovo_livello(self.livelli["frequenza"], sotto,
                                                           s["freq_attenzione_pct"], s["freq_allarme_pct"])
        spostamenti = []
        for campo in ("roll", "pitch"):
            if self.foto.get(campo) and m.get(campo) is not None:
                self.variazione[campo] = round(m[campo] - self.foto[campo]["normale"], 2)
                spostamenti.append(abs(self.variazione[campo]))
        if spostamenti:
            self.spost_incl.append(max(spostamenti))
            self.livelli["inclinazione"] = self.nuovo_livello(self.livelli["inclinazione"], self.spost_incl,
                                                              s["incl_attenzione_gradi"], s["incl_allarme_gradi"])

    def nuovo_livello(self, attuale, valori, soglia_attenzione, soglia_allarme):
        """LA REGOLA DEI 3 DI FILA. Il colore di una grandezza cambia solo se le ultime di_fila misure dicono TUTTE la
        stessa cosa; altrimenti resta com'era. Vale per salire e per scendere:
            sale ad allarme      se tutte sono oltre la soglia d'allarme;
            scende dall'allarme  se tutte sono sotto la soglia d'allarme (a sano se sono anche sotto quella d'attenzione);
            sale ad attenzione   se tutte sono oltre la soglia d'attenzione;
            torna sano           se tutte sono sotto la soglia d'attenzione."""
        if len(valori) < self.soglie["di_fila"]:
            return attuale                                       # troppo poche misure: non si cambia
        if all(v >= soglia_allarme for v in valori):
            return "allarme"
        if attuale == "allarme" and not all(v < soglia_allarme for v in valori):
            return "allarme"                                     # per scendere servono 3 misure di fila sotto
        if all(v >= soglia_attenzione for v in valori):
            return "attenzione"
        if all(v < soglia_attenzione for v in valori):
            return "sano"
        return "attenzione" if attuale == "allarme" else attuale   # misure miste: resta (dall'allarme si scende a attenzione)

    def non_giudicabile(self, g):
        """I problemi tecnici che impediscono di giudicare (gemello g): [testo]. Vuoto = si puo' giudicare.
        I messaggi persi non ci sono: le misure che arrivano sono buone (lo dice il "Problema tecnico" di gemello.py).
        Il gateway conta solo per gli edifici veri: quello virtuale (sensore "simulato") non passa dal gateway."""
        c, motivi = g["collegamento"], []
        if c["ultimo_messaggio"] and not c["nodo_online"]:
            motivi.append("il nodo tace: guasto, batteria o radio")
        if c["sensore_ok"] is False:
            motivi.append("il sensore del nodo segnala un errore")
        if c["gateway_online"] is False and g.get("sensore_temperatura") != "simulato":
            motivi.append("gateway spento: i dati non arrivano")
        return motivi

    def calcola(self, g):
        """Il voto (dizionario "salute" del contratto F), dai colori delle grandezze e dal gemello g."""
        s, motivi, note = self.soglie, [], []          # motivi = [(livello, testo)], note = cose non giudicate
        vuoto = {"freq_normale": None, "scostamento_freq_pct": None, "variazione_incl_gradi": None, "livelli": None}
        if self.taratura_da is not None:               # /riparato: si sta rifacendo la fotografia, non si giudica
            return {"stato": "sconosciuto", **vuoto, "fotografia": self.creata,
                    "motivo": f"in taratura dalle {self.taratura_da.astimezone():%H:%M}: sto rifacendo la fotografia da sano"}
        if self.foto is None:
            return {"stato": "sconosciuto", **vuoto, "fotografia": None,
                    "motivo": "manca la fotografia da sano: lancia  normalita.py impara"}
        giudicati = 0
        n = s["di_fila"]

        # 1. la frequenza propria: se cala, la struttura e' diventata meno rigida
        f = self.foto.get("freq")
        scost = self.scost_freq[-1] if self.scost_freq else None
        livello = self.livelli["frequenza"]
        if not f or not f["affidabile"]:
            note.append("frequenza non giudicata")
        elif scost is not None:
            giudicati += 1
            if livello == "allarme":
                motivi.append(("allarme", f"frequenza {scost:+.1f}% rispetto alla normale (sotto del {s['freq_allarme_pct']:g}% "
                                          f"per {n} misure di fila): possibile danno, serve un sopralluogo"))
            elif livello == "attenzione":
                motivi.append(("attenzione", f"frequenza {scost:+.1f}% rispetto alla normale (sotto del "
                                             f"{s['freq_attenzione_pct']:g}% per {n} misure di fila)"))

        # 2. l'inclinazione: di quanto si e' spostata dalla fotografia
        spost = self.spost_incl[-1] if self.spost_incl else None
        livello = self.livelli["inclinazione"]
        if not self.foto.get("roll"):
            note.append("inclinazione non giudicata")
        elif spost is not None:
            giudicati += 1
            if livello == "allarme":
                motivi.append(("allarme", f"inclinazione spostata di {spost:.2f} gradi dal normale (oltre "
                                          f"{s['incl_allarme_gradi']:g} per {n} misure di fila): serve un sopralluogo"))
            elif livello == "attenzione":
                motivi.append(("attenzione", f"inclinazione spostata di {spost:.2f} gradi dal normale (oltre "
                                             f"{s['incl_attenzione_gradi']:g} per {n} misure di fila)"))

        if motivi:
            stato = max((liv for liv, _ in motivi), key=GRAVITA.get)
        else:
            stato = "sano" if giudicati else "sconosciuto"
        testo = "; ".join(t for _, t in motivi) or ("tutto nella norma" if giudicati else "ancora nessuna misura da giudicare")

        # 3. i problemi tecnici: senza misure buone non si puo' dire com'e' l'edificio (ne' sano, ne' danneggiato)
        tecnici = self.non_giudicabile(g)
        if tecnici:
            prima = f"; l'ultimo voto dalle misure era {stato}: {testo}" if stato in ("attenzione", "allarme") else ""
            stato, testo = "sconosciuto", "non posso giudicare: " + "; ".join(tecnici) + prima
        if note:
            testo += " (" + ", ".join(note) + ")"
        return {"stato": stato,
                "freq_normale": None if self.freq_attesa is None else round(self.freq_attesa, 3),
                "scostamento_freq_pct": None if scost is None else round(scost, 1),
                "variazione_incl_gradi": dict(self.variazione),
                "livelli": dict(self.livelli),
                "fotografia": self.creata, "motivo": testo}


def main():
    comando = sys.argv[1] if len(sys.argv) > 1 else ""
    if comando == "impara":                     # impara  |  impara B  |  impara A 0.5
        solo = sys.argv[2] if len(sys.argv) > 2 else None
        ore = float(sys.argv[3]) if len(sys.argv) > 3 else None
        impara(leggi_impostazioni(), solo, ore)
    elif comando == "mostra":
        foto = carica_fotografia()
        if foto is None:
            raise SystemExit("Non c'e' ancora nessuna fotografia: lancia  normalita.py impara")
        print(f"=== Fotografia del {foto['creata']} (ultime {foto['ore']} ore, dati {foto['dati']}) ===")
        for ed, f in foto["edifici"].items():
            print(descrivi(ed, f))
    else:
        raise SystemExit("Uso:  .venv\\Scripts\\python normalita.py impara [edificio] [ore]   oppure   ... normalita.py mostra")


if __name__ == "__main__":
    main()
