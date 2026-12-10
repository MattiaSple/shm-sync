"""SHM-Sync - Il confronto tra edifici e la domanda all'INGV (contratti F e C.5 di INTERFACCE.md).

L'idea: una vibrazione nasce nell'edificio o viene da fuori?
  1. Ogni evento di un edificio si annota con la sua ora di inizio. Se un ALTRO edificio ha un evento che inizia entro
     finestra_s secondi (5,5 s, vedi sotto), l'evento e' COMUNE: la causa e'
     probabilmente esterna (un terremoto, un camion nella strada).
  2. Se dopo attesa_s secondi nessun altro edificio si e' fatto vivo, l'evento e' LOCALE (lavori, un urto). Si aspetta
     perche' i messaggi arrivano con un po' di ritardo. Se gli altri nodi sono muti, il confronto non si puo' fare.
  3. Per un evento comune si chiede all'INGV, con il suo servizio pubblico e gratuito (FDSN, nessuna chiave), se in quei
     minuti e' stato registrato un terremoto in zona. Non cerchiamo di riconoscerlo da soli: lo chiediamo a chi ha la rete
     sismica nazionale. Si chiede dopo attesa_comune_s secondi (6 s: intanto arrivano gli altri edifici, cosi' il primo
     messaggio li elenca tutti) e di nuovo dopo ingv_riprova_s: un terremoto puo' comparire nell'elenco solo dopo qualche minuto.

gemello.py usa questo file e fa il resto: scrive il risultato nel gemello, nella finestra e nel database.
Tutti i numeri stanno in impostazioni.ini, sezione [confronto].
"""
import json
import math
from datetime import timedelta

from collegamenti import CARTELLA, adesso, ora_da_testo

# L'INGV DI PROVA (per scenari.py): un terremoto vero non si puo' ordinare per una prova. scenari.py scrive questo file per
# pochi minuti; vale SOLO se tutti gli edifici del gruppo sono virtuali (sensore "simulato"): A e B veri non lo vedono mai.
# Unica eccezione: la scena del video (pulsante «Terremoto» di nodo_virtuale.py, pochi minuti, "scena_video": true).
FILE_INGV_PROVA = CARTELLA / "ingv_di_prova.json"


LUOGO_SCENA_VIDEO = "zona degli edifici"


def risposta_di_prova(info_edifici, ora=None):
    """info_edifici: le info (impostazioni.ini) degli edifici del gruppo. Il terremoto finto, oppure None.
    LA SCENA DEL VIDEO (3/12, pulsante «Terremoto» di nodo_virtuale.py): il file ha "scena_video": true e dura pochi
    minuti; solo allora il terremoto finto vale anche per A e B veri, e il luogo non dice "di prova" (la scena deve
    sembrare vera: che e' simulata lo diciamo a voce). Senza quel file tutto resta esattamente come prima."""
    if not FILE_INGV_PROVA.exists() or not info_edifici:
        return None
    try:
        d = json.loads(FILE_INGV_PROVA.read_text(encoding="utf-8"))
        fino_a = ora_da_testo(d["fino_a"])
    except (ValueError, KeyError):
        return None
    if fino_a is None or (ora or adesso()) > fino_a:
        return None
    scena = d.get("scena_video") is True
    if not scena and not all(i.get("sensore_temperatura") == "simulato" for i in info_edifici):
        return None                                   # fuori dalla scena del video: MAI un terremoto finto ad A o B
    return {"terremoto": True, "magnitudo": d.get("magnitudo", 3.8), "distanza_km": d.get("distanza_km", 25),
            "luogo": LUOGO_SCENA_VIDEO if scena else "INGV DI PROVA (simulato)", "ora": None}

URL_INGV = "https://webservices.ingv.it/fdsnws/event/1/query"
TIENI_EVENTI_S = 3600          # gli eventi piu' vecchi di un'ora non servono piu' e si dimenticano
MINUTI_PRIMA = 5               # il terremoto avviene PRIMA che le sue onde arrivino all'edificio
MINUTI_DOPO = 1                # un minuto dopo, per tenere conto dell'errore sull'ora

# I numeri di [confronto] in impostazioni.ini; se una riga manca vale questo.
# finestra_s, il margine per dire "comune" (5,5 s). L'ora di inizio evento e' la FINE della finestra di 5,12 s in
# cui il nodo ha sentito la vibrazione, e le finestre di A e B non sono allineate: la stessa scossa puo' arrivare con ore
# diverse fino a 5,12 s (con 3 s, circa 1 scossa su 6 veniva presa per due eventi locali). 5,12 + 0,4 s per i piccoli
# errori (byte 29 in decimi, NTP) = 5,5 s. Prezzo: due fatti separati a meno di 5,5 s diventano "comune" (una domanda
# all'INGV e qualche minuto di rinforzo, telefono muto se non c'e' terremoto).
# attesa_comune_s (3/12): appena due edifici fanno un evento comune non si chiede subito all'INGV, si aspetta qualche secondo.
# I nodi veri mandano l'inizio evento a fine finestra e dopo un'attesa a caso di 0-2 s (radio.h): un terzo edificio puo'
# arrivare qualche secondo dopo il secondo. Prima si chiedeva subito, e il messaggio del terremoto a volte elencava due
# edifici su tre (riprese del video, 3/12 alle 18:33 e 18:57: A arrivata 1 s dopo la risposta dell'INGV). Prezzo: l'avviso
# del terremoto parte 6 s piu' tardi.
VALORI = {"finestra_s": 5.5, "attesa_s": 15.0, "attesa_comune_s": 6.0, "raggio_km": 200.0, "magnitudo_minima": 2.0,
          "ingv_riprova_s": 300.0}


def leggi_confronto(imp):
    return {k: imp.getfloat("confronto", k, fallback=v) for k, v in VALORI.items()}


# ===================== 1. QUALI EVENTI SONO COMUNI =====================

class Confronto:
    """Ricorda gli eventi recenti di tutti gli edifici e li raggruppa se iniziano quasi insieme."""

    def __init__(self, numeri):
        self.numeri = numeri
        self.eventi = []       # ogni evento: edificio, inizio (ora), testo (come nel messaggio), arrivato, gruppo, deciso
        self.gruppi = []       # i gruppi di eventi comuni di cui si deve ancora chiedere all'INGV

    def nuovo_evento(self, edificio, inizio_testo, ora=None):
        """Annota un evento. Restituisce il suo gruppo se ora e' COMUNE con un altro edificio, altrimenti None."""
        ora = ora or adesso()
        inizio = ora_da_testo(inizio_testo)
        if inizio is None or any(e["edificio"] == edificio and e["testo"] == inizio_testo for e in self.eventi):
            return None                                 # senza ora, oppure gia' annotato (arriva anche con fine_evento)
        evento = {"edificio": edificio, "inizio": inizio, "testo": inizio_testo, "arrivato": ora,
                  "gruppo": None, "deciso": False}
        vicini = [e for e in self.eventi if e["edificio"] != edificio
                  and abs((e["inizio"] - inizio).total_seconds()) <= self.numeri["finestra_s"]]
        self.eventi.append(evento)
        self.dimentica_vecchi(ora)
        if not vicini:
            return None
        gruppo = next((e["gruppo"] for e in vicini if e["gruppo"]), None)
        if gruppo is None:
            gruppo = {"eventi": [], "domande": 0, "ingv": None,      # la prima domanda dopo attesa_comune_s (vedi VALORI)
                      "prossima_domanda": ora + timedelta(seconds=self.numeri.get("attesa_comune_s", 0.0))}
            self.gruppi.append(gruppo)
        for e in vicini + [evento]:
            if e["gruppo"] is None:
                e["gruppo"] = gruppo
                e["deciso"] = True
                gruppo["eventi"].append(e)
        return gruppo

    def senza_compagno(self, ora=None):
        """Gli eventi rimasti soli dopo attesa_s secondi: si possono dichiarare locali. Ognuno esce una volta sola."""
        ora = ora or adesso()
        soli = [e for e in self.eventi if not e["deciso"]
                and (ora - e["arrivato"]).total_seconds() >= self.numeri["attesa_s"]]
        for e in soli:
            e["deciso"] = True
        return soli

    def domande_da_fare(self, ora=None):
        """I gruppi per cui e' il momento di chiedere all'INGV."""
        ora = ora or adesso()
        return [g for g in self.gruppi if g["prossima_domanda"] <= ora]

    def risposta(self, gruppo, risposta, ora=None):
        """Annota la risposta (None = l'INGV non ha risposto). Dopo la seconda domanda, o se ha trovato un terremoto, basta."""
        ora = ora or adesso()
        gruppo["domande"] += 1
        if risposta is not None:
            gruppo["ingv"] = risposta
        if gruppo["domande"] >= 2 or (risposta and risposta["terremoto"]):
            self.gruppi.remove(gruppo)
        else:
            gruppo["prossima_domanda"] = ora + timedelta(seconds=self.numeri["ingv_riprova_s"])

    def dimentica_vecchi(self, ora):
        self.eventi = [e for e in self.eventi if (ora - e["arrivato"]).total_seconds() <= TIENI_EVENTI_S]


def inizio_gruppo(gruppo):
    """L'ora del primo evento del gruppo."""
    return min(e["inizio"] for e in gruppo["eventi"])


def edifici_gruppo(gruppo):
    """I nomi degli edifici del gruppo, in ordine."""
    return sorted(e["edificio"] for e in gruppo["eventi"])


def scarto_gruppo(gruppo):
    """Quanti secondi passano tra il primo e l'ultimo edificio."""
    ore = [e["inizio"] for e in gruppo["eventi"]]
    return (max(ore) - min(ore)).total_seconds()


# ===================== 2. LA DOMANDA ALL'INGV =====================

def distanza_km(lat1, lon1, lat2, lon2):
    """La distanza sulla superficie della Terra (formula dell'emisenoverso)."""
    f1, f2 = math.radians(lat1), math.radians(lat2)
    df, dl = f2 - f1, math.radians(lon2 - lon1)
    a = math.sin(df / 2) ** 2 + math.cos(f1) * math.cos(f2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def chiedi_ingv(lat, lon, inizio, numeri, ora=None):
    """Ci sono stati terremoti in zona intorno all'ora "inizio"? Restituisce il dizionario "ingv" del contratto F:
    {"terremoto": True/False, "magnitudo", "distanza_km", "luogo", "ora"}; con piu' terremoti, il piu' forte.
    Se la rete o il servizio non funzionano solleva un errore: ci pensa chi chiama."""
    import requests                          # libreria requests (requirements.txt)

    ora = ora or adesso()
    formato = "%Y-%m-%dT%H:%M:%S"            # l'INGV vuole le ore in UTC
    domanda = {"starttime": (inizio - timedelta(minutes=MINUTI_PRIMA)).strftime(formato),
               "endtime": min(inizio + timedelta(minutes=MINUTI_DOPO), ora).strftime(formato),
               "lat": lat, "lon": lon, "maxradiuskm": numeri["raggio_km"],
               "minmag": numeri["magnitudo_minima"], "orderby": "magnitude", "format": "geojson"}
    r = requests.get(URL_INGV, params=domanda, timeout=15)
    nessuno = {"terremoto": False, "magnitudo": None, "distanza_km": None, "luogo": None, "ora": None}
    if r.status_code == 204:                 # 204 = "richiesta giusta, ma nessun terremoto": e' la risposta piu' comune
        return nessuno
    r.raise_for_status()
    terremoti = r.json().get("features", [])
    if not terremoti:
        return nessuno
    piu_forte = terremoti[0]                 # orderby=magnitude: il primo e' il piu' forte
    p = piu_forte["properties"]
    lon_t, lat_t = piu_forte["geometry"]["coordinates"][:2]
    return {"terremoto": True, "magnitudo": p.get("mag"), "distanza_km": round(distanza_km(lat, lon, lat_t, lon_t)),
            "luogo": p.get("place"), "ora": p.get("time")}


def testo_ingv(risposta):
    """La risposta in una frase, per la finestra e i messaggi."""
    if risposta is None:
        return "l'INGV non risponde"
    if not risposta["terremoto"]:
        return "nessun terremoto registrato in zona: causa vicina (traffico, lavori, il banco)"
    return f"TERREMOTO magnitudo {risposta['magnitudo']} a {risposta['distanza_km']} km ({risposta['luogo']})"


# ===================== 3. LA RIGA PER IL DATABASE =====================

def testo_per_riga(testo):
    """Un testo dentro una riga di InfluxDB: \\ e " vanno protetti."""
    return '"' + str(testo).replace("\\", "\\\\").replace('"', '\\"') + '"'


def riga_evento(tipo, inizio, edifici, dati, ingv=None, chiesto=False):
    """La riga della tabella "eventi" (contratto C.5). L'ora e' quella dell'evento: se la risposta dell'INGV arriva dopo,
    la stessa riga viene riscritta. Numeri e testi ci sono sempre: una colonna che manca darebbe errore a Grafana.
    tipo: comune, locale o non_confrontabile."""
    if ingv:
        esito = "terremoto" if ingv["terremoto"] else "nessun_terremoto"
    else:
        esito = "non_risponde" if chiesto else ("in_attesa" if tipo == "comune" else "non_chiesto")
    magnitudo = float(ingv["magnitudo"] or 0) if ingv else 0.0
    distanza = float(ingv["distanza_km"] or 0) if ingv else 0.0
    luogo = (ingv["luogo"] or "") if ingv else ""
    millisecondi = int(inizio.timestamp() * 1000)
    return (f"eventi,dati={dati} tipo={testo_per_riga(tipo)},edifici={testo_per_riga(','.join(edifici))},"
            f"ingv={testo_per_riga(esito)},magnitudo={magnitudo},distanza_km={distanza},luogo={testo_per_riga(luogo)} {millisecondi}")
