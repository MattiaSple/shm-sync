"""SHM-Sync - Le prove automatiche del rilevatore di anomalie (anomalie.py), del suo collegamento a gemello.py e avvisi.py
e della segnalazione automatica su Telegram (le 3 regole).

!!! I DATI DI QUESTO FILE SONO INVENTATI. Servono SOLO a controllare che il codice faccia quello che deve, in ogni caso
!!! (pronto, non pronto, filtri, file rovinato, gemello, bot, terremoto). Non usa Internet, il broker, il database o
!!! Telegram: tutto e' sostituito da finti. Lavora in una cartella temporanea: non tocca anomalie.joblib vero.

Uso, dalla cartella python di SHM-Sync:   .venv\\Scripts\\python prova_anomalie.py
Alla fine scrive quanti controlli sono passati; se uno non passa, lo dice e il programma esce con errore.
"""
import configparser
import contextlib
import io
import json
import math
import random
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anomalie as A
import avvisi

RISULTATI = []


def controlla(nome, condizione, dettaglio=""):
    RISULTATI.append(bool(condizione))
    print(f"  {'ok ' if condizione else 'NO '} {nome}" + ("" if condizione else f"   <-- {str(dettaglio)[:300]}"))


T0 = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)
NUMERI = {k: (int(v) if k in A.INTERI else v) for k, v in A.NUMERI_DEMO.items()}


def misura_finta(caso, i, calo=0.0, incl=0.0, temp=None, con_freq=True):
    """Un "sto bene" finto dell'edificio C, i minuti dopo T0: palazzo a 5,7 Hz, temperatura che va su e giu' di 2 gradi."""
    t = 20 + 2 * math.sin(i / 40) if temp is None else temp
    return {"time": T0 + timedelta(minutes=i), "rms": 0.004 + caso.gauss(0, 0.0004), "picco": 0.012 + caso.gauss(0, 0.001),
            "banda_lenta": 0.001 + caso.gauss(0, 1e-4), "banda_media": 0.003 + caso.gauss(0, 2e-4),
            "banda_veloce": 0.001 + caso.gauss(0, 1e-4), "banda_molto_veloce": 0.0005 + caso.gauss(0, 5e-5),
            "roll": 0.02 + caso.gauss(0, 0.01) + incl, "pitch": -0.01 + caso.gauss(0, 0.01), "temp": t,
            "freq": ((5.7 - 0.004 * (t - 20)) * (1 - calo) + caso.gauss(0, 0.015)) if con_freq else None}


def rilevatore_con(normale, edificio="C"):
    r = A.Rilevatore(Path("non-esiste.joblib"))
    r.normali = {"v": 1, "creato": "prova", "edifici": {edificio: normale}, "non_pronti": {}}
    return r


def prova_metodo():
    print("1. Il metodo dei vicini, su misure finte di C")
    caso = random.Random(3)
    normale, perche = A.impara_edificio([misura_finta(caso, i) for i in range(180)], NUMERI)
    controlla("con 180 misure su 3 ore: pronto", normale is not None, perche)
    r = rilevatore_con(normale)
    strane = lambda misure: sum(r.giudica("C", m)["strana"] for m in misure)
    falsi = strane([misura_finta(caso, 200 + i) for i in range(300)])
    controlla(f"misure normali chiamate strane: {falsi}/300 (al massimo 3%)", falsi <= 9)
    for calo, minimo in ((0.03, 45), (0.05, 48), (0.10, 50)):
        n = strane([misura_finta(caso, 600 + i, calo=calo) for i in range(50)])
        controlla(f"frequenza -{calo:.0%}: viste {n}/50 (almeno {minimo})", n >= minimo)
    g = r.giudica("C", misura_finta(caso, 600, calo=0.05))
    controlla("il valore piu' lontano dal solito e' la frequenza", g["valore"] == "la frequenza", g)
    controlla("stranezza tra 0 e 100, alta per un danno", 0 <= g["stranezza"] <= 100 and g["stranezza"] >= 50, g)
    g0 = r.giudica("C", misura_finta(caso, 900))
    controlla("una misura normale: stranezza bassa", g0["stranezza"] < 40 and not g0["strana"], g0)
    for incl, minimo in ((0.05, 40), (0.2, 50)):
        n = strane([misura_finta(caso, 700 + i, incl=incl) for i in range(50)])
        controlla(f"inclinazione +{incl} gradi: viste {n}/50 (almeno {minimo})", n >= minimo)
    n = strane([misura_finta(caso, 800 + i, temp=30) for i in range(50)])
    controlla(f"temperatura mai vista (30 gradi): {n}/50 strane (il limite noto: non conosce le stagioni)", n >= 45)
    g = r.giudica("C", {k: v for k, v in misura_finta(caso, 5).items() if k != "freq"})
    controlla("una misura senza frequenza si giudica lo stesso", g is not None and "stranezza" in g, g)
    broker = dict(misura_finta(caso, 5), bande={"lenta": 0.001, "media": 0.003, "veloce": 0.001, "molto_veloce": 0.0005})
    for b in ("banda_lenta", "banda_media", "banda_veloce", "banda_molto_veloce"):
        broker.pop(b)
    controlla("un messaggio del broker (con le bande annidate) si giudica come una riga del database",
              r.giudica("C", broker) is not None)


def prova_non_pronto():
    print("2. Quando non e' pronto")
    caso = random.Random(4)
    _, perche = A.impara_edificio([misura_finta(caso, i) for i in range(50)], NUMERI)
    controlla("50 misure: non pronto, e dice perche'", perche and "50 misure" in perche, perche)
    _, perche = A.impara_edificio([misura_finta(caso, i / 10) for i in range(150)], NUMERI)
    controlla("150 misure in 15 minuti: non pronto (servono ore, non solo misure)", perche and "ore" in perche, perche)
    fisse = [dict(misura_finta(caso, i), **{v: 1.0 for v in A.VALORI}) for i in range(150)]
    _, perche = A.impara_edificio(fisse, NUMERI)
    controlla("valori sempre uguali: non pronto", perche and "nessun valore" in perche, perche)
    banco, _ = A.impara_edificio([misura_finta(caso, i, con_freq=(i % 10 == 0)) for i in range(180)], NUMERI)
    controlla("sul banco la frequenza manca quasi sempre: impara senza", banco and "freq" not in banco["colonne"],
              banco and banco["colonne"])
    r = A.Rilevatore(Path("non-esiste.joblib"))
    controlla("senza file: non pronto, giudica None", r.giudica("C", misura_finta(caso, 1)) is None and not r.pronto("C"))
    controlla("senza file: la descrizione lo dice", "non ancora pronto" in r.descrizione())
    r.normali = {"v": 1, "creato": "x", "edifici": {}, "non_pronti": {"A": "solo 3 misure buone (ne servono 100)"}}
    controlla("edificio non pronto: il perche' arriva al gemello", r.perche_non_pronto("A").startswith("solo 3"))


def prova_filtri():
    print("3. I 4 filtri")
    caso = random.Random(5)
    righe = [misura_finta(caso, i) for i in range(10)]
    righe[1]["errore_sensore"] = True
    righe[2]["rinforzato"] = True
    storia = ([T0 - timedelta(minutes=1), T0 + timedelta(minutes=5), T0 + timedelta(minutes=7)], ["sano", "attenzione", "sano"])
    strane = {righe[8]["time"]}
    buone = A.scegli_buone(righe, storia, strane)
    minuti = [int((r["time"] - T0).total_seconds() // 60) for r in buone]
    controlla("tenute solo 0, 3, 4, 7, 9 (tolti: errore sensore, rinforzo, voto non sano, gia' strana)",
              minuti == [0, 3, 4, 7, 9], minuti)
    controlla("prima della storia del voto: non si sa, non si usa", not A.era_sano(([T0], ["sano"]), T0 - timedelta(seconds=1)))
    controlla("il voto in vigore e' l'ultimo prima", A.era_sano(storia, T0 + timedelta(minutes=8)))


def database_finto(righe_misure, riparazione=None, anomalie_mancante=True):
    """Un chiedi_influxdb finto: risponde guardando di che tabella parla la domanda."""
    domande = []

    def chiedi(imp, sql):
        domande.append(sql)
        if "FROM riparazioni" in sql:
            return [{"time": riparazione}] if riparazione else []
        if "FROM gemelli" in sql:
            return [{"time": T0 - timedelta(hours=1), "salute": "sano"}]
        if "FROM anomalie" in sql:
            if anomalie_mancante:
                raise RuntimeError("table 'anomalie' not found")
            return []
        if "FROM misure" in sql:
            return righe_misure
        return []
    return chiedi, domande


def prova_impara_dal_database(cartella):
    print("4. Imparare dal database (finto) e salvare il file")
    caso = random.Random(6)
    righe = [misura_finta(caso, i) for i in range(180)]
    imp = configparser.ConfigParser()
    imp.read_string("[dati]\nquali = simulati\n[edificio C]\nnodo = 3\nnome = Palazzo C\nlat = 44.6\nlon = 10.9\n"
                    "[edificio A]\nnodo = 1\nnome = Telaio A\nlat = 44.6\nlon = 10.9\n")
    originale = A.chiedi_influxdb
    file = cartella / "anomalie.joblib"
    try:
        chiedi, domande = database_finto(righe)
        A.chiedi_influxdb = lambda i, s: chiedi(i, s) if "nodo = '3'" in s or "FROM misure" not in s else []
        esito = A.impara(imp, stampa=False, file=file)
    finally:
        A.chiedi_influxdb = originale
    controlla("C pronto, A non pronto (nessuna misura)", esito.get("C") == "pronto" and "0 misure" in esito.get("A", ""), esito)
    controlla("la tabella anomalie che ancora non esiste non ferma niente", esito.get("C") == "pronto")
    sql = [s for s in domande if "FROM misure" in s][0]
    controlla("chiede solo i \"sto bene\" del nodo giusto e dei dati giusti",
              "tipo = 'periodico'" in sql and "nodo = '3'" in sql and "simulato = 'true'" in sql, sql)
    controlla("nessun file a meta' rimasto in giro", not (cartella / "anomalie.nuovo").exists())
    r = A.Rilevatore(file)
    controlla("il gemello carica il file", r.aggiorna() and r.pronto("C") and not r.pronto("A"))
    controlla("la descrizione dice chi e' pronto e chi no", "pronto per C" in r.descrizione() and "non pronto: A" in r.descrizione(),
              r.descrizione())
    controlla("se il file non cambia non lo ricarica", r.aggiorna() is False)
    # dopo una riparazione: si guarda solo da li' in poi
    try:
        chiedi, domande = database_finto(righe, riparazione=A.adesso() - timedelta(hours=2))
        A.chiedi_influxdb = chiedi
        A.misure_buone(imp, 3, "C", "simulati", NUMERI)
    finally:
        A.chiedi_influxdb = originale
    sql = [s for s in domande if "FROM misure" in s][0]
    controlla("dopo una riparazione impara solo dalle misure successive", "time >= '" in sql and
              sql.split("time >= '")[1][:13] == (A.adesso() - timedelta(hours=2)).strftime("%Y-%m-%dT%H"), sql)
    # file rovinato e file tolto
    file.write_bytes(b"non e' un modello")
    import os
    os.utime(file, (1, 1))
    uscita = io.StringIO()
    with contextlib.redirect_stdout(uscita):
        cambiato = r.aggiorna()
    controlla("file rovinato: lo dice e continua senza", cambiato and r.normali is None and "non si legge" in uscita.getvalue())
    file.unlink()
    controlla("file tolto: torna non pronto", r.aggiorna() is False and not r.pronto("C"))


def prova_riga_e_terremoto():
    print("5. La riga per il database e il confronto dopo un terremoto")
    riga = A.riga_anomalia("C", "simulati", T0, {"stranezza": 78, "strana": True, "valore": "la frequenza"})
    controlla("riga nel formato del database, con l'ora della misura",
              riga == f'anomalie,edificio=C,dati=simulati stranezza=78,strana=true,valore="la frequenza" {int(T0.timestamp() * 1000)}', riga)
    riga = A.riga_anomalia("C", "simulati", T0, {"stranezza": 3, "strana": False, "valore": "l'inclinazione (roll)"})
    controlla("una misura normale: strana=false; l'apostrofo non rompe la riga", "strana=false" in riga and '"l\'inclinazione (roll)"' in riga, riga)
    originale = A.chiedi_influxdb
    try:
        A.chiedi_influxdb = lambda imp, sql: ([{"strana": False}] * 10 if f"< '{A.ora_testo(T0)}'" in sql
                                              else [{"strana": True}] * 7 + [{"strana": False}] * 3)
        pd = A.prima_e_dopo(None, "C", "simulati", T0, 10)
    finally:
        A.chiedi_influxdb = originale
    controlla("prima 0 strane su 10, dopo 7 su 10", pd == {"prima": [0, 10], "dopo": [7, 10]}, pd)
    controlla("dopo il terremoto: cambiato", A.cambiato_dopo(pd) is True)
    controlla("come prima: non cambiato", A.cambiato_dopo({"prima": [1, 10], "dopo": [1, 10]}) is False)
    controlla("nessuna misura dopo: non si puo' dire", A.cambiato_dopo({"prima": [0, 10], "dopo": [0, 0]}) is None)


def prova_gemello():
    print("6. Il gemello (gemello.py) con il rilevatore")
    import gemello
    from normalita import leggi_soglie
    imp = configparser.ConfigParser()
    caso = random.Random(7)
    normale, _ = A.impara_edificio([misura_finta(caso, i) for i in range(180)], NUMERI)
    info = {"nodo": 3, "nome": "Palazzo C", "lat": 44.6, "lon": 10.9, "sensore_temperatura": "simulato"}

    def messaggio(minuti, tipo="periodico", calo=0.0):
        m = misura_finta(caso, minuti, calo=calo)
        ora = (T0 + timedelta(minutes=minuti)).strftime("%Y-%m-%dT%H:%M:%S.0Z")
        return {"v": 1, "tipo": tipo, "nodo": 3, "seq": minuti, "ts_evento": ora, "ts_ricezione": ora,
                "rms": m["rms"], "picco": m["picco"], "freq": m["freq"], "roll": m["roll"], "pitch": m["pitch"], "temp": m["temp"],
                "bande": {"lenta": m["banda_lenta"], "media": m["banda_media"], "veloce": m["banda_veloce"],
                          "molto_veloce": m["banda_molto_veloce"]},
                "sopra_soglia_pct": 0, "durata_s": 0, "stato": {}, "rssi_dbm": -50, "persi": 0, "simulato": True}

    g = gemello.Gemello("C", info, "simulati", leggi_soglie(imp), None, rilevatore_con(normale))
    g.da_misura(messaggio(300))
    a = g.dati["anomalia"]
    controlla("un \"sto bene\" normale: giudicato normale, nel gemello", a and a["pronto"] and a["strana"] is False, a)
    controlla("e pronto per il database", g.nuova_anomalia is not None and g.nuova_anomalia[1]["strana"] is False)
    g.nuova_anomalia = None
    g.da_misura(messaggio(301, calo=0.05))
    a = g.dati["anomalia"]
    controlla("frequenza -5%: strana, la frequenza la piu' lontana", a["strana"] and a["valore"] == "la frequenza", a)
    controlla("conteggio: 1 strana su 2 nell'ultima ora", a["strane_ultima_ora"] == 1 and a["misure_ultima_ora"] == 2, a)
    controlla("il voto non cambia per il rilevatore (resta quello delle regole)", g.dati["salute"]["stato"] == "sconosciuto",
              g.dati["salute"])
    g.da_misura(messaggio(400))
    a = g.dati["anomalia"]
    controlla("dopo piu' di un'ora i giudizi vecchi non contano piu'", a["misure_ultima_ora"] == 1, a)
    g.nuova_anomalia = None
    g.da_misura(messaggio(401, tipo="inizio_evento"))
    controlla("un inizio evento non si giudica (solo i \"sto bene\")", g.nuova_anomalia is None)
    json.dumps(g.dati)
    controlla("il gemello resta un JSON valido", True)
    # rilevatore non pronto, rotto, assente
    vuoto = A.Rilevatore(Path("non-esiste.joblib"))
    vuoto.normali = {"v": 1, "creato": "x", "edifici": {}, "non_pronti": {"C": "solo 12 misure buone (ne servono 100)"}}
    g2 = gemello.Gemello("C", info, "simulati", leggi_soglie(imp), None, vuoto)
    g2.da_misura(messaggio(1))
    controlla("non pronto: nel gemello pronto=false con il perche'",
              g2.dati["anomalia"] == {"pronto": False, "perche": "solo 12 misure buone (ne servono 100)"} and g2.nuova_anomalia is None,
              g2.dati["anomalia"])

    class Rotto:
        def giudica(self, *a):
            raise ValueError("modello strano")
    g3 = gemello.Gemello("C", info, "simulati", leggi_soglie(imp), None, Rotto())
    with contextlib.redirect_stdout(io.StringIO()) as uscita:
        g3.da_misura(messaggio(1))
    controlla("rilevatore che si rompe: il gemello va avanti e lo dice", g3.dati["adesso"]["rms"] is not None
              and "non riuscito" in uscita.getvalue())
    g4 = gemello.Gemello("C", info, "simulati", leggi_soglie(imp))
    g4.da_misura(messaggio(1))
    controlla("senza rilevatore: tutto come prima", g4.dati["anomalia"] is None and g4.nuova_anomalia is None)
    # ripresa dopo un riavvio
    g5 = gemello.Gemello("C", info, "simulati", leggi_soglie(imp))
    g5.riprendi(json.loads(g.json()))
    controlla("dopo un riavvio il gemello riprende l'ultimo giudizio", g5.dati["anomalia"] == g.dati["anomalia"])
    vecchio = json.loads(g.json())
    vecchio.pop("anomalia")
    vecchio.pop("dopo_terremoto")
    g6 = gemello.Gemello("C", info, "simulati", leggi_soglie(imp))
    controlla("un gemello di un programma piu' vecchio (senza anomalia) si riprende lo stesso",
              g6.riprendi(vecchio) and g6.dati["anomalia"] is None)


def prova_bot():
    print("7. Il bot: /anomalie")
    base = {"nome": "Palazzo C", "dopo_terremoto": None}
    t = avvisi.testo_anomalie([dict(base, anomalia=None)])
    controlla("nessun giudizio ancora", "ancora nessun" in t, t)
    t = avvisi.testo_anomalie([dict(base, anomalia={"pronto": False, "perche": "solo 12 misure buone (ne servono 100)"})])
    controlla("non pronto: dice perche'", "non è ancora pronto" in t and "(12 misure buone su 100)" in t, t)   # 30/11: senza parentesi doppie
    t = avvisi.testo_anomalie([dict(base, anomalia={"pronto": True, "stranezza": 83, "strana": True, "valore": "la frequenza",
                                                     "strane_ultima_ora": 12, "misure_ultima_ora": 12})])
    controlla("strane: quante e il valore piu' lontano", "12 misure strane su 12" in t and "la frequenza" in t, t)
    controlla("ricorda che non cambia il voto e non manda allarmi", "non manda allarmi" in t)
    t = avvisi.testo_anomalie([dict(base, anomalia={"pronto": True, "stranezza": 4, "strana": False, "valore": "la temperatura",
                                                     "strane_ultima_ora": 0, "misure_ultima_ora": 60},
                                    dopo_terremoto={"ora_evento": "2026-11-29T10:00:00Z", "minuti": 10, "prima": [0, 10],
                                                    "dopo": [7, 10], "cambiato": True})])
    controlla("tutto normale: niente valore piu' lontano", "0 misure strane su 60" in t and "più lontana" not in t, t)
    controlla("dopo il terremoto: dice che e' cambiato, con i numeri", "è cambiato" in t and "7/10 dopo" in t, t)
    t = avvisi.testo_anomalie([dict(base, nome="<b>x</b>", anomalia=None)])
    controlla("testi protetti per l'HTML di Telegram", "&lt;b&gt;x" in t, t)
    controlla("/anomalie nel menu di Telegram e in /aiuto", any(c == "anomalie" for c, _ in avvisi.MENU) and "/anomalie" in avvisi.AIUTO)


def prova_gemello_intero(cartella):
    print("8. gemello.py intero (main) con broker, database, INGV e Telegram finti: impara, giudica, /anomalie, terremoto")
    import gemello
    pubblicati, telegram, comandi = [], [], {}
    caso = random.Random(8)
    normale, _ = A.impara_edificio([misura_finta(caso, i) for i in range(180)], NUMERI)
    file = cartella / "vivo_anomalie.joblib"
    chiamate_impara = []

    def impara_finto(imp, stampa=False):
        chiamate_impara.append(1)
        A.salva({"v": 1, "dati": "veri", "creato": "prova", "edifici": {"A": normale, "B": normale}, "non_pronti": {}}, file)
        return {"A": "pronto", "B": "pronto"}

    class ClientFinto:
        def __init__(self):
            self.on_connect = self.on_message = self.on_disconnect = None

        def publish(self, topic, payload, qos=0, retain=False):
            pubblicati.append((topic, payload))

            class Info:
                def wait_for_publish(self, timeout=None):
                    return True
            return Info()

        def subscribe(self, *a):
            pass

        def connect_async(self, *a, **k):
            pass

        def loop_start(self):
            pass

        def loop_stop(self):
            pass

        def disconnect(self):
            pass

        def is_connected(self):
            return True

    client = ClientFinto()
    imp = configparser.ConfigParser()
    imp.read_string("[dati]\nquali = veri\nperiodico_s = 60\n[telegram]\ntoken = finto-per-la-prova\n"
                    "[anomalie]\nminuti_terremoto = 10\n"
                    "[edificio A]\nnodo = 1\nnome = Telaio A\nlat = 44.6\nlon = 10.9\n"
                    "[edificio B]\nnodo = 2\nnome = Telaio B\nlat = 44.6\nlon = 10.9\n")

    class TelegramFinto(gemello.Telegram):
        def __init__(self, token, c):
            super().__init__(token, c)
            comandi.update(self.comandi)

        def leggi_chat(self):
            return 1

        def parti(self):
            pass

        def manda(self, testo):
            telegram.append(testo)

    adesso = datetime.now(timezone.utc)
    ora = lambda s: (adesso + timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%S.0Z")

    def messaggio(nodo, tipo, s, calo=0.0, forte=False):
        m = misura_finta(caso, 0, calo=calo)
        return {"v": 1, "tipo": tipo, "nodo": nodo, "seq": int(s), "ts_evento": ora(s), "ts_ricezione": ora(s + 1),
                "rms": 0.8 if forte else m["rms"], "picco": 4.0 if forte else m["picco"], "freq": m["freq"],
                "roll": m["roll"], "pitch": m["pitch"], "temp": m["temp"],
                "bande": {"lenta": m["banda_lenta"], "media": m["banda_media"], "veloce": m["banda_veloce"],
                          "molto_veloce": m["banda_molto_veloce"]},
                "sopra_soglia_pct": 60 if forte else 0, "durata_s": 0,
                "stato": {"evento_in_corso": forte}, "rssi_dbm": -50, "persi": 0, "simulato": False}

    class Msg:
        def __init__(self, topic, dati):
            self.topic, self.payload = topic, json.dumps(dati).encode()

    class Codice:
        is_failure = False

    orologio = [1000.0]
    import time as tempo_vero
    dormi_vero = tempo_vero.sleep

    def aspetta_file():
        for _ in range(100):
            if file.exists():
                return
            dormi_vero(0.05)

    passi = [
        lambda: client.on_connect(client, None, None, Codice(), None),
        lambda: orologio.__setitem__(0, orologio[0] + 70),          # passa un minuto: il rilevatore impara (in disparte)
        lambda: aspetta_file(),                                     # (aspetta davvero che il filo a parte abbia finito)
        lambda: None,                                               # il ciclo dopo: si accorge del file nuovo
        lambda: client.on_message(client, None, Msg("shm/nodi/1/misure", messaggio(1, "periodico", 0))),
        lambda: client.on_message(client, None, Msg("shm/nodi/1/misure", messaggio(1, "periodico", 60, calo=0.08))),
        lambda: client.on_message(client, None, Msg("shm/nodi/1/misure", messaggio(1, "periodico", 70, calo=0.08))),
        lambda: client.on_message(client, None, Msg("shm/nodi/1/misure", messaggio(1, "periodico", 80, calo=0.08))),
        lambda: [client.on_message(client, None, Msg("shm/nodi/1/misure", messaggio(1, "inizio_evento", 100, forte=True))),
                 client.on_message(client, None, Msg("shm/nodi/2/misure", messaggio(2, "inizio_evento", 100.4, forte=True)))],
        lambda: dormi_vero(__import__("confronto").VALORI["attesa_comune_s"] + 0.3),   # dal 3/12 l'INGV si chiede dopo attesa_comune_s (6 s veri)
        lambda: None,                                               # chiede all'INGV (finto): terremoto
        lambda: None,
        lambda: orologio.__setitem__(0, orologio[0] + 11 * 60 + 70),   # passano i 10 minuti del "dopo" e il margine
        lambda: None,
    ]

    def dormi(secondi):
        if not passi:
            raise KeyboardInterrupt
        orologio[0] += secondi
        passi.pop(0)()

    database = lambda i, s: ([{"strana": False}] * 5 if "FROM anomalie" in s and "< '" in s and "strana" in s.split("SELECT")[1][:20]
                             else [])
    sostituiti = {"leggi_impostazioni": lambda: imp, "nuovo_client_mqtt": lambda i, n, t: (client, "broker-finto", 8883),
                  "chiedi_influxdb": lambda i, s: [], "Telegram": TelegramFinto,
                  "chiedi_ingv": lambda *a: {"terremoto": True, "magnitudo": 3.2, "distanza_km": 40, "luogo": "Appennino", "ora": None},
                  "Rilevatore": lambda: A.Rilevatore(file), "impara_anomalie": impara_finto,
                  "prima_e_dopo": lambda imp, ed, q, o, mi: {"prima": [0, 5], "dopo": [4, 5]}}
    originali = {k: getattr(gemello, k) for k in sostituiti}
    sonno, orologio_vero = gemello.time.sleep, gemello.time.monotonic
    uscita = io.StringIO()
    try:
        for k, v in sostituiti.items():
            setattr(gemello, k, v)
        gemello.time.sleep = dormi
        gemello.time.monotonic = lambda: orologio[0]
        with contextlib.redirect_stdout(uscita):
            try:
                gemello.main()
            except KeyboardInterrupt:
                pass
            import threading
            for t in threading.enumerate():                         # aspetta che il filo dell'apprendimento finisca
                if t is not threading.current_thread() and t.daemon and t.name.startswith("Thread"):
                    t.join(timeout=5)
    finally:
        for k, v in originali.items():
            setattr(gemello, k, v)
        gemello.time.sleep, gemello.time.monotonic = sonno, orologio_vero
    testo = uscita.getvalue()
    righe = [json.loads(p)["riga"] for t, p in pubblicati if t == "shm/analisi/registra"]
    anomalie = [r for r in righe if r.startswith("anomalie,")]
    controlla("all'avvio dice che il rilevatore non e' ancora pronto", "✗ Rilevatore" in testo and "non ancora pronto" in testo, testo[:400])   # schermo.py (30/11)
    controlla("dopo un minuto impara, in disparte, una volta sola", len(chiamate_impara) == 1, chiamate_impara)
    controlla("si accorge del file nuovo e lo dice", "Rilevatore aggiornato: A pronto" in testo, testo[-800:])
    controlla("4 \"sto bene\" di A: 4 righe nella tabella anomalie (l'inizio evento no)", len(anomalie) == 4, anomalie)
    controlla("le ultime 3 (frequenza -8%) sono strane, la prima no",
              len(anomalie) == 4 and "strana=false" in anomalie[0] and all("strana=true" in r for r in anomalie[1:]), anomalie)
    controlla("in finestra la riga RILEVATORE per la misura strana", "◆ A rilevatore: misura strana 1 di 3" in testo and "◆ A rilevatore: misura strana 3 di 3" in testo, testo[-1500:])
    gem_a = [json.loads(p) for t, p in pubblicati if t == "shm/gemelli/A"][-1]
    controlla("nel gemello conservato di A: l'ultimo giudizio", gem_a.get("anomalia", {}).get("pronto") is True, gem_a.get("anomalia"))
    controlla("terremoto confermato: dopo i 10 minuti, il confronto prima/dopo nel gemello",
              (gem_a.get("dopo_terremoto") or {}).get("cambiato") is True, gem_a.get("dopo_terremoto"))
    controlla("in finestra la riga del confronto dopo il terremoto", "rilevatore dopo il terremoto" in testo)
    controlla("il comando /anomalie c'e' e risponde", "/anomalie" in comandi and "Anomalie" in comandi["/anomalie"]([]))
    risposta = comandi["/anomalie"]([])
    controlla("/anomalie: A con la misura strana e il terremoto", "Telaio A" in risposta and "è cambiato" in risposta, risposta)
    segnalazioni = [m for m in telegram if "Segnalazione" in m]
    controlla("3 misure strane di fila: UNA segnalazione su Telegram, da sola, per Telaio A",
              len(segnalazioni) == 1 and "Telaio A" in segnalazioni[0] and "la frequenza (sotto il solito)" in segnalazioni[0], telegram)
    controlla("in finestra la riga della segnalazione", "◆ A rilevatore: Segnalazione → mandata su Telegram" in testo)


def prova_avvisi_automatici():
    print("9. La segnalazione automatica su Telegram: le 3 regole (di fila, pausa, tornato normale)")
    s, n = {}, dict(NUMERI)
    t = lambda minuti: T0 + timedelta(minutes=minuti)
    controlla("1 e 2 strane di fila: silenzio", A.prossimo_avviso(s, True, t(0), n) is None and A.prossimo_avviso(s, True, t(1), n) is None)
    controlla("3 strane di fila: segnalazione", A.prossimo_avviso(s, True, t(2), n) == "segnala", s)
    controlla("e ricorda da quando e' strano", s["strana_dal"] == "2026-11-29T10:00:00Z", s)
    controlla("ancora strana dopo 10 minuti: silenzio (pausa di un'ora)", A.prossimo_avviso(s, True, t(12), n) is None)
    controlla("ancora strana dopo un'ora: un promemoria", A.prossimo_avviso(s, True, t(63), n) == "ancora", s)
    controlla("1 e 2 normali: ancora niente", A.prossimo_avviso(s, False, t(64), n) is None and A.prossimo_avviso(s, False, t(65), n) is None)
    controlla("3 normali di fila: tornato normale", A.prossimo_avviso(s, False, t(66), n) == "normale" and not s["in_corso"], s)
    controlla("altre normali: silenzio", A.prossimo_avviso(s, False, t(67), n) is None)
    for m in (70, 71):
        A.prossimo_avviso(s, True, t(m), n)
    controlla("di nuovo 3 strane ma a meno di un'ora dal promemoria: silenzio", A.prossimo_avviso(s, True, t(72), n) is None)
    controlla("passata l'ora, ancora strana: nuova segnalazione", A.prossimo_avviso(s, True, t(124), n) == "segnala")
    s2 = {}
    for m, strana in enumerate([True, True, False, True, True]):
        r = A.prossimo_avviso(s2, strana, t(m), n)
    controlla("una normale in mezzo: il conto riparte (2+2 non fa 3)", r is None and not s2.get("in_corso"), s2)
    s3 = {}
    spento = dict(n, avvisa=0)
    controlla("avvisa = 0: mai messaggi (solo /anomalie)",
              all(A.prossimo_avviso(s3, True, t(m), spento) is None for m in range(10)))
    a = {"valore": "la frequenza", "verso": "sotto"}
    testo = avvisi.testo_segnalazione("segnala", "Palazzo C", a, t(0), "sano", ora=t(3))
    controlla("il messaggio: segnalazione, da quanto, cosa, il voto", "Segnalazione · Palazzo C" in testo and "da circa 3 minuti" in testo
              and "la frequenza (sotto il solito)" in testo and "Il voto resta: sano" in testo and "non un allarme" in testo, testo)
    controlla("il promemoria", "Ancora insolito" in avvisi.testo_segnalazione("ancora", "Palazzo C", a, t(0), "sano", ora=t(63)))
    controlla("tornato normale", "Tornato normale · Palazzo C" in avvisi.testo_segnalazione("normale", "Palazzo C", a, None, "sano"))
    controlla("testi protetti per l'HTML di Telegram", "&lt;b&gt;" in avvisi.testo_segnalazione("segnala", "<b>", a, t(0), "sano"))
    # nel gemello: la memoria della segnalazione resta dopo un riavvio
    import gemello
    from normalita import leggi_soglie
    caso = random.Random(9)
    normale, _ = A.impara_edificio([misura_finta(caso, i) for i in range(180)], NUMERI)
    info = {"nodo": 3, "nome": "Palazzo C", "lat": 44.6, "lon": 10.9, "sensore_temperatura": "simulato"}
    g = gemello.Gemello("C", info, "simulati", leggi_soglie(configparser.ConfigParser()), None, rilevatore_con(normale), n)
    avvisi_visti = []
    for i in range(3):
        m = misura_finta(caso, 300 + i, calo=0.08)
        m.update(tipo="periodico", ts_evento=(T0 + timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%S.0Z"))
        g.da_misura(m)
        avvisi_visti.append(g.nuovo_avviso)
    controlla("gemello: alla terza misura strana chiede la segnalazione", avvisi_visti == [None, None, "segnala"], avvisi_visti)
    g2 = gemello.Gemello("C", info, "simulati", leggi_soglie(configparser.ConfigParser()), None, rilevatore_con(normale), n)
    g2.riprendi(json.loads(g.json()))
    controlla("dopo un riavvio ricorda che la segnalazione e' gia' partita (niente doppioni)",
              g2.dati["memoria"]["segnalazione"].get("in_corso") is True, g2.dati["memoria"])
    g3 = gemello.Gemello("C", info, "simulati", leggi_soglie(configparser.ConfigParser()), None, rilevatore_con(normale))
    for i in range(3):
        m = misura_finta(caso, 300 + i, calo=0.08)
        m.update(tipo="periodico", ts_evento=(T0 + timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%S.0Z"))
        g3.da_misura(m)
    controlla("gemello senza numeri: non avvisa mai da solo", g3.nuovo_avviso is None)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # le faccine dei messaggi nel Prompt dei comandi
    except Exception:
        pass
    cartella = Path(tempfile.mkdtemp(prefix="prova_anomalie_"))
    try:
        prova_metodo()
        prova_non_pronto()
        prova_filtri()
        prova_impara_dal_database(cartella)
        prova_riga_e_terremoto()
        prova_gemello()
        prova_bot()
        prova_gemello_intero(cartella)
        prova_avvisi_automatici()
    finally:
        shutil.rmtree(cartella, ignore_errors=True)
    passati = sum(RISULTATI)
    print(f"\n{passati} controlli superati, {len(RISULTATI) - passati} non superati (DATI FINTI: provano il codice, non l'accuratezza).")
    if passati != len(RISULTATI):
        sys.exit(1)


if __name__ == "__main__":
    main()
