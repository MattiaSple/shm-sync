"""SHM-Sync - Le prove automatiche dei programmi Python (classificatore, gemello, voto, rinforzo, avvisi), con DATI FINTI.

!!! I DATI DI QUESTO FILE SONO INVENTATI. Servono SOLO a controllare che il codice faccia quello che deve (che legga bene
!!! le prove, che ricostruisca gli eventi, che la validazione sia onesta, che gemello.py e avvisi.py usino il risultato senza
!!! rompersi). NON dicono niente su quanto il classificatore riconoscera' le vibrazioni dei telai veri: quello si sapra'
!!! solo con gli esempi veri (esempi.py raccogli, poi classificatore.py addestra).

Non usa Internet, il broker, il database o Telegram: tutto e' sostituito da finti. Lavora in una cartella temporanea:
non tocca esempi.csv, prove_telai.csv, classificatore.joblib e impostazioni.ini veri.

Uso, dalla cartella python di SHM-Sync:   .venv\\Scripts\\python prova_classificatore.py
Alla fine scrive quanti controlli sono passati; se uno non passa, lo dice e il programma esce con errore.
"""
import configparser
import contextlib
import io
import json
import math
import os
import random
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import classificatore as cl
import esempi as es

PASSATI, FALLITI = [], []


def controlla(nome, vero, dettaglio=""):
    (PASSATI if vero else FALLITI).append(nome)
    print(f"  {'ok ' if vero else 'NO!'} {nome}" + ("" if vero or not dettaglio else f"  -> {dettaglio}"))


def zitto(funzione, *argomenti, **chiavi):
    """Esegue una funzione e restituisce (risultato, testo stampato)."""
    uscita = io.StringIO()
    with contextlib.redirect_stdout(uscita):
        r = funzione(*argomenti, **chiavi)
    return r, uscita.getvalue()


# ===================== IL GENERATORE DI EVENTI FINTI =====================
# Impronte inventate (prese dal vecchio simulatore del gateway, tolto il 16/11). Dal 24/11 i tipi sono tre: lavori, traffico, scossa.
# Per ogni tipo: RMS della vibrazione, impronta nelle 4 bande, picco/RMS, % sopra soglia, durata in secondi.
FINTI = {
    "lavori":    {"rms": (0.08, 0.15), "bande": (0.010, 0.020, 0.050, 0.120), "cresta": (3.5, 6.5), "sopra": (85, 98), "durata": (60, 120)},
    "traffico":  {"rms": (0.025, 0.05), "bande": (0.004, 0.030, 0.012, 0.003), "cresta": (3.0, 5.0), "sopra": (30, 50), "durata": (15, 30)},
    "scossa":    {"rms": (0.50, 1.20), "bande": (0.600, 0.300, 0.050, 0.010), "cresta": (3.0, 5.0), "sopra": (70, 90), "durata": (20, 30)},
}
RUMORE = 0.006


def messaggi_finti(tipo, caso, forza=1.0):
    """Un evento finto: (messaggio di inizio, messaggio di fine) come righe della tabella misure. forza = la mano di chi
    fa la prova quel giorno (le sessioni non sono tutte uguali, come nella realta')."""
    p = FINTI[tipo]
    u = lambda a, b: caso.uniform(a, b)
    rms = u(*p["rms"]) * forza
    bande = [b * u(0.8, 1.2) * forza for b in p["bande"]]
    inizio = {"rms": rms, "picco": rms * u(*p["cresta"]), "freq": 5.7 if rms > 2 * RUMORE * 3 else None,
              "sopra_soglia_pct": round(u(*p["sopra"])), "durata_s": 0,
              **{b: v for b, v in zip(cl.BANDE, bande)}}
    durata = round(u(*p["durata"]))
    attive = max(1, round(durata / cl.DURATA_FINESTRA_S))
    diluito = lambda v, calma: (v * attive + calma * cl.FINESTRE_DI_CALMA) / (attive + cl.FINESTRE_DI_CALMA)
    fine = {"rms": diluito(rms * u(0.85, 1.0), RUMORE), "picco": inizio["picco"] * u(1.0, 1.3), "freq": 5.7,
            "sopra_soglia_pct": round(diluito(inizio["sopra_soglia_pct"], 0)), "durata_s": durata,
            **{b: diluito(v, 0.002) for b, v in zip(cl.BANDE, bande)}}
    return inizio, fine


def esempi_finti(per_tipo=20, sessioni=("giorno1", "giorno2"), seme=1, etichette_a_caso=False):
    """Righe come quelle di esempi.csv, tutte inventate. Con etichette_a_caso le etichette non c'entrano con i numeri."""
    caso = random.Random(seme)
    righe = []
    for tipo in FINTI:
        for n in range(per_tipo):
            sessione = sessioni[n % len(sessioni)]
            forza = {"giorno1": 1.0, "giorno2": 0.85, "giorno3": 1.15}.get(sessione, 1.0)
            inizio, fine = messaggi_finti(tipo, caso, forza)
            r = {"evento": f"A-{tipo}-{n}", "gruppo": f"A-{tipo}-{n}", "etichetta": tipo, "sessione": sessione,
                 "edificio": "A", "nodo": 1, "simulato": "false"}
            for prefisso, m in (("i_", inizio), ("f_", fine)):
                for c in cl.CAMPI:
                    r[prefisso + c] = "" if m.get(c) is None else m[c]
            righe.append(r)
    if etichette_a_caso:
        etichette = [r["etichetta"] for r in righe]
        caso.shuffle(etichette)
        for r, e in zip(righe, etichette):
            r["etichetta"] = e
    return righe


def scrivi_csv(righe, file):
    es.scrivi_esempi([dict(r, inizio=r.get("inizio", "2026-11-10T15:00:00Z")) for r in righe], file)


# ===================== 1. I NUMERI (caratteristiche) =====================

def prova_caratteristiche():
    print("1. Le caratteristiche: solo i numeri del messaggio del nodo")
    mqtt = {"tipo": "fine_evento", "rms": 0.2, "picco": 1.0, "freq": None, "sopra_soglia_pct": 50, "durata_s": 10,
            "bande": {"lenta": 0.1, "media": 0.1, "veloce": 0.2, "molto_veloce": 0.0}, "temp": 22.0, "roll": 1, "nodo": 1}
    riga = {"rms": 0.2, "picco": 1.0, "freq": None, "sopra_soglia_pct": 50, "durata_s": 10,
            "banda_lenta": 0.1, "banda_media": 0.1, "banda_veloce": 0.2, "banda_molto_veloce": 0.0}
    a, b = cl.caratteristiche(mqtt, mqtt), cl.caratteristiche(riga, riga)
    controlla("MQTT (contratto B) e InfluxDB (contratto C) danno gli stessi numeri",
              all((a[k] == b[k]) or (a[k] != a[k] and b[k] != b[k]) for k in a))
    controlla("i nomi sono esattamente CARATTERISTICHE_COMPLETE", list(a) == list(cl.CARATTERISTICHE_COMPLETE), list(a))
    controlla("niente temperatura, inclinazione, frequenza in Hz, nodo o ora tra i numeri",
              not any(p in n for n in a for p in ("temp", "roll", "pitch", "nodo", "ora", "rssi")) and "f_freq" not in a)
    controlla("picco / RMS = cresta", abs(a["f_cresta"] - 5.0) < 1e-9)
    controlla("quote delle bande: 0.25, 0.25, 0.5, 0", [round(a["f_quota_" + q], 3) for q in ("lenta", "media", "veloce", "molto_veloce")]
              == [0.25, 0.25, 0.5, 0.0])
    controlla("frequenza null -> freq_valida 0", a["f_freq_valida"] == 0.0)
    attive = 10 / cl.DURATA_FINESTRA_S
    controlla("RMS attivo stimato togliendo le 6 finestre di calma",
              abs(a["f_rms_attivo"] - 0.2 * (attive + 6) / attive) < 1e-9, a["f_rms_attivo"])
    c = cl.caratteristiche(None, riga)
    controlla("inizio perso: i numeri della prima finestra diventano NaN, gli altri restano",
              all(math.isnan(c[n]) for n in cl.CARATTERISTICHE_COMPLETE if n.startswith("i_")) and c["f_rms"] == 0.2)
    zero = dict(riga, banda_lenta=0, banda_media=0, banda_veloce=0, rms=0)
    z = cl.caratteristiche(zero, zero)
    controlla("bande tutte a zero e RMS zero: NaN, non un errore", math.isnan(z["f_quota_lenta"]) and math.isnan(z["f_cresta"]))
    s = cl.caratteristiche({"rms": "0,2", "picco": "1,0", "freq": "", "sopra_soglia_pct": "50"}, None)
    controlla("numeri con la virgola (esempi.csv passato da Excel) letti bene", s["i_rms"] == 0.2 and s["i_freq_valida"] == 0.0)
    controlla("senza fine evento le caratteristiche dell'evento intero sono NaN", math.isnan(s["f_durata_s"]) and math.isnan(s["f_rms_attivo"]))


# ===================== 2. LE PROVE E GLI EVENTI (esempi.py) =====================

def riga_db(t, tipo, **valori):
    r = {"time": t, "tipo": tipo, "seq": 0, "rinforzato": False, "durata_s": 0}
    r.update({c: valori.get(c, 0.05) for c in cl.CAMPI if c != "durata_s"})
    r.update(valori)
    return r


def prova_esempi(cartella):
    print("2. Le prove etichettate e gli eventi del database (esempi.py)")
    t0 = datetime(2026, 11, 10, 15, 10, tzinfo=timezone.utc)
    locale = lambda t: es.testo_locale(t)
    prove = cartella / "prove_telai.csv"
    prove.write_text("inizio;fine;edifici;etichetta;sessione;note\n"
                     f"{locale(t0)};{locale(t0 + timedelta(minutes=2))};A;traffico;giorno1;\n"
                     f"{locale(t0 + timedelta(minutes=5))};{locale(t0 + timedelta(minutes=6))};A,B;scossa;giorno1;\n"
                     f"{(t0 + timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%SZ')};{(t0 + timedelta(minutes=12)).strftime('%Y-%m-%dT%H:%M:%SZ')};B;lavori;;in UTC\n"
                     ";;;;;\n", encoding="utf-8")
    p = es.leggi_prove(prove, ["A", "B"])
    controlla("tre prove lette (la riga vuota si salta)", len(p) == 3, len(p))
    controlla("ora del computer convertita in UTC", p[0]["inizio"] == t0, p[0]["inizio"])
    controlla("ora con la Z letta come UTC", p[2]["inizio"] == t0 + timedelta(minutes=10))
    controlla("A,B -> due edifici", p[1]["edifici"] == {"A", "B"})
    controlla("sessione vuota -> la data", p[2]["sessione"] == locale(t0 + timedelta(minutes=10))[:10])
    italiana = cartella / "italiana.csv"
    italiana.write_text("inizio;fine;edifici;etichetta;sessione;note\n10/11/2026 16:10;10/11/2026 16:12;a;Traffico;;\n", encoding="utf-8")
    pi = es.leggi_prove(italiana)
    controlla("data all'italiana (10/11/2026 16:10), edificio minuscolo, etichetta maiuscola",
              len(pi) == 1 and pi[0]["edifici"] == {"A"} and pi[0]["etichetta"] == "traffico")
    sbagliata = cartella / "sbagliata.csv"
    sbagliata.write_text("inizio;fine;edifici;etichetta;sessione;note\n2026-11-10 16:10;2026-11-10 16:12;A;elefante;;\n"
                         "2026-11-10 16:12;2026-11-10 16:10;A;traffico;;\n2026-11-10 16:10;2026-11-10 16:12;C;traffico;;\n"
                         "ieri;2026-11-10 16:12;A;traffico;;\n", encoding="utf-8")
    try:
        es.leggi_prove(sbagliata, ["A", "B"])
        controlla("righe sbagliate: si ferma e le elenca tutte", False)
    except SystemExit as errore:
        testo = str(errore)
        controlla("righe sbagliate: si ferma e le elenca tutte (etichetta, ordine, edificio, ora)",
                  all(f"riga {n}" in testo for n in (2, 3, 4, 5)) and "elefante" in testo, testo)

    # gli eventi: inizio, aggiornamenti, fine; un inizio perso; una fine persa
    righe = [riga_db(t0 + timedelta(seconds=10), "inizio_evento", rms=0.2),
             riga_db(t0 + timedelta(seconds=40), "fine_evento", durata_s=10, rms=0.1),
             riga_db(t0 + timedelta(seconds=300), "inizio_evento"),
             riga_db(t0 + timedelta(seconds=360), "aggiornamento", rinforzato=True),
             riga_db(t0 + timedelta(seconds=420), "aggiornamento"),
             riga_db(t0 + timedelta(seconds=450), "fine_evento", durata_s=120),
             riga_db(t0 + timedelta(seconds=600), "inizio_evento"),                 # fine persa
             riga_db(t0 + timedelta(seconds=700), "fine_evento", durata_s=20)]      # inizio perso
    ev = es.ricostruisci_eventi(righe, "A", 1)
    controlla("tre eventi completi; quello senza fine viene lasciato", len(ev) == 3, len(ev))
    controlla("primo evento: inizio e fine insieme", ev[0]["inizio_msg"] is righe[0] and ev[0]["fine_msg"] is righe[1])
    controlla("secondo: 2 aggiornamenti contati e sorveglianza rinforzata segnata", ev[1]["aggiornamenti"] == 2 and ev[1]["rinforzato"])
    controlla("terzo: inizio perso, ora stimata dalla fine", ev[2]["inizio_msg"] is None
              and ev[2]["inizio"] == t0 + timedelta(seconds=700 - 20 - 25), ev[2]["inizio"])
    sql = es.domanda_eventi(1, t0, t0 + timedelta(hours=1))
    controlla("SQL: solo il nodo, solo misure vere, solo i messaggi di evento, nell'intervallo",
              "nodo = '1'" in sql and "simulato = 'false'" in sql and "'fine_evento'" in sql and "periodico" not in sql
              and "'2026-11-10T15:10:00Z'" in sql, sql)
    controlla("SQL con 'simulati': solo le misure del simulatore", "simulato = 'true'" in es.domanda_eventi(1, t0, t0, True))

    # raccogli, con un database finto
    def database(eventi_a, eventi_b):
        def chiedi(imp, sql):
            return eventi_a if "nodo = '1'" in sql else eventi_b
        return chiedi
    a = [riga_db(t0 + timedelta(seconds=15), "inizio_evento"), riga_db(t0 + timedelta(seconds=50), "fine_evento", durata_s=10),  # traffico
         riga_db(t0 + timedelta(seconds=305), "inizio_evento"), riga_db(t0 + timedelta(seconds=340), "fine_evento", durata_s=5),  # scossa
         riga_db(t0 + timedelta(seconds=2000), "inizio_evento"), riga_db(t0 + timedelta(seconds=2040), "fine_evento", durata_s=5)]  # fuori
    b = [riga_db(t0 + timedelta(seconds=306), "inizio_evento"), riga_db(t0 + timedelta(seconds=341), "fine_evento", durata_s=5),  # scossa
         riga_db(t0 + timedelta(seconds=620), "inizio_evento"), riga_db(t0 + timedelta(seconds=700), "fine_evento", durata_s=40)]  # lavori
    imp = configparser.ConfigParser()
    imp.read_string("[edificio A]\nnodo = 1\nlat = 44.6\nlon = 10.9\n[edificio B]\nnodo = 2\nlat = 44.6\nlon = 10.9\n")
    file_esempi = cartella / "esempi.csv"
    pronti, testo = zitto(es.raccogli, imp, False, prove, file_esempi, database(a, b))
    etichette = sorted((r["edificio"], r["etichetta"]) for r in pronti)
    controlla("raccogli: 4 esempi con l'etichetta giusta, quello fuori dalle prove escluso",
              etichette == [("A", "scossa"), ("A", "traffico"), ("B", "lavori"), ("B", "scossa")], etichette)
    controlla("raccogli: dice quanti eventi sono fuori dalle prove", "fuori da ogni prova: 1" in testo, testo)
    gruppi = {r["edificio"]: r["gruppo"] for r in pronti if r["etichetta"] == "scossa"}
    controlla("i due telai scossi insieme stanno nello stesso gruppo (per la validazione)", gruppi["A"] == gruppi["B"], gruppi)
    controlla("eventi diversi in gruppi diversi", len({r["gruppo"] for r in pronti}) == 3)
    salvati = es.leggi_esempi_salvati(file_esempi)
    controlla("esempi.csv scritto e riletto (4 righe, con i numeri di inizio e fine)",
              len(salvati) == 4 and all(r["f_durata_s"] != "" for r in salvati.values()))
    # 30 giorni dopo: il database non li ha piu', ma esempi.csv li conserva
    pronti2, testo2 = zitto(es.raccogli, imp, False, prove, file_esempi, database([], []))
    controlla("database vuoto (dopo 30 giorni): gli esempi restano", len(pronti2) == 4 and "conservati" in testo2, testo2)
    # correzione di un'etichetta: vince prove_telai.csv
    prove.write_text(prove.read_text(encoding="utf-8").replace(";A;traffico;", ";A;scossa;"), encoding="utf-8")
    pronti3, _ = zitto(es.raccogli, imp, False, prove, file_esempi, database([], []))
    controlla("etichetta corretta a mano in prove_telai.csv: l'esempio cambia etichetta",
              sorted(r["etichetta"] for r in pronti3 if r["edificio"] == "A") == ["scossa", "scossa"])
    # una riga tolta: i suoi esempi spariscono
    righe_prove = prove.read_text(encoding="utf-8").splitlines()
    prove.write_text("\n".join(r for r in righe_prove if ";lavori;" not in r) + "\n", encoding="utf-8")
    pronti4, testo4 = zitto(es.raccogli, imp, False, prove, file_esempi, database([], []))
    controlla("riga tolta da prove_telai.csv: il suo esempio non c'e' piu'", all(r["etichetta"] != "lavori" for r in pronti4)
              and "non c'e' piu'" in testo4, testo4)
    # due prove sovrapposte con etichette diverse: l'evento non si usa
    prove.write_text(prove.read_text(encoding="utf-8") + f"{locale(t0)};{locale(t0 + timedelta(minutes=1))};A;lavori;giorno1;\n",
                     encoding="utf-8")
    pronti5, testo5 = zitto(es.raccogli, imp, False, prove, file_esempi, database(a, b))
    controlla("evento in due prove con etichette diverse: escluso e segnalato",
              "etichette diverse: 1" in testo5 and not any(r["edificio"] == "A" and r["etichetta"] == "lavori" for r in pronti5), testo5)
    try:
        zitto(es.raccogli, imp, False, prove, file_esempi, lambda i, s: (_ for _ in ()).throw(ConnectionError("rete")))
        controlla("database che non risponde: si ferma senza cambiare esempi.csv", False)
    except SystemExit as errore:
        controlla("database che non risponde: si ferma senza cambiare esempi.csv",
                  "ConnectionError" in str(errore) and len(es.leggi_esempi_salvati(file_esempi)) == len(pronti5))

    # segna: VIA e STOP con un orologio finto
    ora = [t0]
    def orologio():
        return ora[0]
    def dormi(s):
        ora[0] += timedelta(seconds=s)
    file_segna = cartella / "segna.csv"
    zitto(es.segna, "lavori", "a,b", 60, 3, "giorno9", file_segna, orologio, dormi)
    ps = es.leggi_prove(file_segna)
    controlla("segna: 3 righe, 60 s ciascuna, edifici A,B, sessione giorno9",
              len(ps) == 3 and all((p["fine"] - p["inizio"]).total_seconds() == 60 and p["edifici"] == {"A", "B"}
                                   and p["sessione"] == "giorno9" for p in ps))
    controlla(f"segna: tra una ripetizione e l'altra almeno {es.PAUSA_S} s di calma",
              all((ps[i + 1]["inizio"] - ps[i]["fine"]).total_seconds() >= es.PAUSA_S for i in range(2)))
    zitto(es.segna, "scossa", "A", None, 1, None, file_segna, orologio, dormi)
    controlla("segna senza secondi: la durata consigliata (scossa 15 s)",
              (es.leggi_prove(file_segna)[-1]["fine"] - es.leggi_prove(file_segna)[-1]["inizio"]).total_seconds() == 15)
    zitto(es.segna, "lavori", "B", es.leggi_secondi("30-90"), 5, "giorno9", file_segna, orologio, dormi, random.Random(3))
    durate = [(p["fine"] - p["inizio"]).total_seconds() for p in es.leggi_prove(file_segna)[-5:]]
    controlla("segna 30-90: durate a caso tra 30 e 90 s, non tutte uguali", all(30 <= d <= 90 for d in durate) and len(set(durate)) > 1,
              durate)
    # la nota facoltativa (firmware, chi fa la prova): finisce nella colonna note; un ";" non deve spezzare la riga
    zitto(es.segna, "scossa", "B", 3, 2, "giorno9", file_segna, orologio, dormi, nota="firmware LBT; Mattia")
    ultime = file_segna.read_text(encoding="utf-8").strip().splitlines()[-2:]
    controlla("segna con la nota: nella colonna note di ogni ripetizione, il ';' diventa ','",
              [r.split(";")[-1] for r in ultime] == ["segna 1/2 firmware LBT, Mattia", "segna 2/2 firmware LBT, Mattia"]
              and all(len(r.split(";")) == 6 for r in ultime), ultime)
    controlla("le righe con la nota si rileggono (etichetta e sessione giuste)",
              [(p["etichetta"], p["sessione"]) for p in es.leggi_prove(file_segna)[-2:]] == [("scossa", "giorno9")] * 2)
    try:
        es.leggi_secondi("90-30")
        controlla("segna 90-30: rifiutato", False)
    except ValueError:
        controlla("segna 90-30: rifiutato", True)
    try:
        zitto(es.segna, "elefante", "A", 1, 1, None, file_segna, orologio, dormi)
        controlla("segna con etichetta sconosciuta: rifiutata", False)
    except SystemExit:
        controlla("segna con etichetta sconosciuta: rifiutata", True)


# ===================== 3. ADDESTRARE E CONTROLLARE =====================

def prova_addestra(cartella):
    print("3. Addestramento e validazione (DATI FINTI: provano il codice, non l'accuratezza vera)")
    file_esempi, file_modello, file_riepilogo = cartella / "esempi.csv", cartella / "modello.joblib", cartella / "riepilogo.txt"
    scrivi_csv(esempi_finti(per_tipo=20), file_esempi)
    inizio = time.monotonic()
    valutazione, testo = zitto(cl.addestra, file_esempi, file_modello, file_riepilogo, 3)
    durata = time.monotonic() - inizio
    controlla(f"addestra finisce ({durata:.0f} s) e salva modello e riepilogo", file_modello.exists() and file_riepilogo.exists())
    controlla("impronte finte ben separate -> accuratezza bilanciata alta (> 85%): il codice impara",
              valutazione["accuratezza_bilanciata"] > 0.85, valutazione)
    riepilogo = file_riepilogo.read_text(encoding="utf-8")
    for pezzo in ("Matrice di confusione", "richiamo", "precisione", "SICUREZZA MINIMA", "SESSIONE TENUTA DA PARTE",
                  "sessione giorno2", "PESANO DI PIU'", "CONFRONTO CON ALTRI MODELLI", "kNN", "SVM"):
        controlla(f"il riepilogo contiene: {pezzo}", pezzo in riepilogo)
    controlla("il riepilogo non parla piu' del modello rapido", "RAPIDO" not in riepilogo and "provvisorio" not in riepilogo)
    import joblib
    m = joblib.load(file_modello)
    controlla("il file salvato ha UN solo modello (il completo) e l'elenco dei numeri", m["modello_completo"] is not None
              and "modello_rapido" not in m and "caratteristiche_rapide" not in m
              and m["caratteristiche_complete"] == list(cl.CARATTERISTICHE_COMPLETE))
    riferimento = m["confronto"]["sempre il tipo piu' frequente (riferimento)"]
    controlla("il riferimento 'sempre lo stesso tipo' sta intorno a 1/(numero di tipi)", abs(riferimento - 1 / len(cl.ETICHETTE)) < 0.02, riferimento)

    # etichette a caso: una validazione onesta deve dare circa il caso, non un numero alto
    scrivi_csv(esempi_finti(per_tipo=20, etichette_a_caso=True, seme=7), file_esempi)
    v_caso, _ = zitto(cl.addestra, file_esempi, cartella / "caso.joblib", cartella / "caso.txt", 3, confronta=False)
    controlla("etichette messe a caso -> accuratezza bilanciata vicina al caso (< 35%): la validazione non bara",
              v_caso["accuratezza_bilanciata"] < 0.35, v_caso)

    # i gemelli (stesso gruppo) non vengono mai separati
    import numpy as np
    y = np.array(["a"] * 10 + ["b"] * 10)
    gruppi = np.array([f"g{i // 2}" for i in range(20)])
    tagli = cl.divisioni(y, gruppi, 3, 0)
    separati = any(set(gruppi[allena]) & set(gruppi[prova]) for allena, prova in tagli)
    controlla("validazione per gruppi: due esempi dello stesso gruppo mai uno di qua e uno di la'", not separati)

    # pochi esempi: messaggi chiari
    pochi = [r for r in esempi_finti(per_tipo=3) if r["etichetta"] in ("traffico", "lavori")]
    pochi[0]["etichetta"] = "scossa"                    # scossa: un esempio solo
    scrivi_csv(pochi, file_esempi)
    try:
        zitto(cl.addestra, file_esempi, cartella / "pochi.joblib", cartella / "pochi.txt", 1, confronta=False)
        controlla("un tipo con un esempio solo: si ferma e dice quale", False)
    except SystemExit as errore:
        controlla("un tipo con un esempio solo: si ferma e dice quale", "scossa" in str(errore), str(errore))
    scrivi_csv([r for r in esempi_finti(per_tipo=4, sessioni=("giorno1",)) if r["etichetta"] in ("traffico", "lavori")], file_esempi)
    v, testo = zitto(cl.addestra, file_esempi, cartella / "pochi.joblib", cartella / "pochi.txt", 1, confronta=False)
    controlla("4 esempi per tipo: addestra lo stesso, ma avvisa (pochi esempi, una sola sessione)",
              "pochi esempi" in testo and "una sola sessione" in testo)
    scrivi_csv([r for r in esempi_finti(per_tipo=5) if r["etichetta"] == "traffico"], file_esempi)
    try:
        zitto(cl.addestra, file_esempi, cartella / "uno.joblib", cartella / "uno.txt", 1)
        controlla("un tipo solo: rifiuta", False)
    except SystemExit:
        controlla("un tipo solo: rifiuta", True)
    return file_modello


# ===================== 4. USARE IL MODELLO =====================

def prova_uso(cartella, file_modello):
    print("4. L'uso del modello (Classificatore, come in gemello.py)")
    vuoto = cl.Classificatore(cartella / "non_esiste.joblib")
    _, testo = zitto(vuoto.aggiorna)
    controlla("senza file: classifica() da' None, niente errori", vuoto.classifica({"rms": 1}, {"rms": 1}) is None)
    controlla("senza file: la descrizione dice cosa fare", "classificatore.py addestra" in vuoto.descrizione())
    c = cl.Classificatore(file_modello, 0.6)
    controlla("con il file: caricato", c.aggiorna() and c.modello is not None)
    controlla("non lo ricarica se non e' cambiato", c.aggiorna() is False)
    caso = random.Random(99)
    giusti = 0
    for tipo in FINTI:
        inizio, fine = messaggi_finti(tipo, caso)
        r = c.classifica(inizio, fine)
        giusti += r["tipo"] == tipo
    controlla("un evento finto nuovo per tipo: riconosciuti tutti", giusti == len(FINTI), giusti)
    inizio, fine = messaggi_finti("lavori", caso)
    controlla("solo l'inizio (evento non finito): None, niente tipo provvisorio", c.classifica(inizio) is None)
    r = c.classifica(inizio, fine)
    controlla("con la fine: tipo, sicurezza e probabile (niente campo provvisorio)",
              set(r) == {"tipo", "sicurezza", "probabile"} and 0 <= r["sicurezza"] <= 1, r)
    controlla("senza inizio e senza fine: None", c.classifica(None) is None)
    controlla("fine senza inizio (inizio perso): risponde lo stesso", c.classifica(None, fine) is not None)
    strano = {"rms": 0.03, "picco": 0.1, "freq": None, "sopra_soglia_pct": 50, "durata_s": 40,
              "banda_lenta": 0.25, "banda_media": 0.25, "banda_veloce": 0.25, "banda_molto_veloce": 0.25}
    severo = cl.Classificatore(file_modello, 0.99)
    severo.aggiorna()
    r = severo.classifica(strano, strano)
    controlla("sicurezza sotto la soglia: 'non_riconosciuto', ma la sicurezza e il tipo probabile restano",
              r["tipo"] == cl.NON_RICONOSCIUTO and r["sicurezza"] < 0.99 and r["probabile"] in FINTI, r)
    imp = configparser.ConfigParser()
    imp.read_string("[classificatore]\nsicurezza_minima = 0.75\n")
    controlla("soglia letta da impostazioni.ini", cl.Classificatore.da_impostazioni(imp, file_modello).sicurezza_minima == 0.75)
    imp2 = configparser.ConfigParser()
    controlla("senza la sezione [classificatore]: 0,6", cl.Classificatore.da_impostazioni(imp2, file_modello).sicurezza_minima == 0.6)
    copia = cartella / "copia.joblib"
    copia.write_bytes(file_modello.read_bytes())
    c2 = cl.Classificatore(copia)
    c2.aggiorna()
    copia.write_bytes(b"rovinato")
    os.utime(copia, (time.time() + 5, time.time() + 5))
    cambiato, testo = zitto(c2.aggiorna)
    controlla("file rovinato: lo dice, continua senza modello", cambiato and c2.modello is None and "non si legge" in testo, testo)
    copia.unlink()
    controlla("file cancellato: se ne accorge", zitto(c2.aggiorna)[0] in (True, False) and c2.modello is None)
    # un classificatore.joblib VECCHIO, fatto quando c'erano due modelli (completo + rapido): si carica e usa il completo
    import joblib
    salvato = joblib.load(file_modello)
    vecchio = cartella / "vecchio_due_modelli.joblib"
    joblib.dump(dict(salvato, modello_rapido=salvato["modello_completo"],
                     caratteristiche_rapide=[n for n in salvato["caratteristiche_complete"] if n.startswith("i_")]), vecchio)
    c3 = cl.Classificatore(vecchio, 0.6)
    zitto(c3.aggiorna)
    inizio, fine = messaggi_finti("lavori", random.Random(4))
    r = c3.classifica(inizio, fine)
    controlla("joblib vecchio con due modelli: si carica e classifica con il completo",
              c3.modello is not None and r is not None and r == c.classifica(inizio, fine), r)
    controlla("joblib vecchio con due modelli: con il solo inizio niente tipo (il rapido non si usa)", c3.classifica(inizio) is None)
    riga = cl.riga_classificazione("A", "veri", {"inizio": "2026-11-10T15:10:05.2Z", "durata_s": 60},
                                   {"tipo": "lavori", "probabile": "lavori", "sicurezza": 0.87})
    controlla("riga per il database (contratto C.6, senza provvisorio)",
              riga == 'classificazioni,edificio=A,dati=veri tipo="lavori",probabile="lavori",sicurezza=0.87,'
                      'durata_s=60.0 1794323405200', riga)


# ===================== 5. GEMELLO E TELEGRAM =====================

class Messaggio:
    def __init__(self, topic, dati):
        self.topic, self.payload = topic, json.dumps(dati).encode()


def misura(nodo, tipo, t, inizio_fine=None, **valori):
    """Un messaggio shm/nodi/<nodo>/misure finto (contratto B)."""
    m = {"v": 1, "tipo": tipo, "nodo": nodo, "seq": 1, "ts_evento": t, "ts_ricezione": t, "rms": 0.1, "picco": 0.5, "freq": 5.7,
         "roll": 0.5, "pitch": 0.3, "temp": 21.0, "bande": {"lenta": 0.01, "media": 0.02, "veloce": 0.05, "molto_veloce": 0.12},
         "sopra_soglia_pct": 90, "durata_s": 0, "stato": {"evento_in_corso": tipo != "fine_evento"}, "rssi_dbm": -40, "persi": 0,
         "simulato": False}
    if inizio_fine:
        m.update(rms=inizio_fine["rms"], picco=inizio_fine["picco"], sopra_soglia_pct=inizio_fine["sopra_soglia_pct"],
                 durata_s=inizio_fine["durata_s"], freq=inizio_fine["freq"],
                 bande={b[len("banda_"):]: inizio_fine[b] for b in cl.BANDE})
    m.update(valori)
    return m


def prova_gemello(cartella, file_modello):
    print("5. gemello.py e avvisi.py con il classificatore (broker e Telegram finti)")
    import avvisi
    import gemello
    from normalita import VALORI_DEMO

    info = {"nodo": 1, "nome": "Telaio A", "lat": 44.6, "lon": 10.9, "sensore_temperatura": "DHT22"}
    senza = gemello.Gemello("A", info, "veri", dict(VALORI_DEMO))
    t = "2026-11-10T15:10:00.0Z"
    senza.da_misura(misura(1, "inizio_evento", t))
    senza.da_misura(misura(1, "fine_evento", "2026-11-10T15:11:30.0Z", durata_s=60))
    e = senza.dati["ultimo_evento"]
    controlla("gemello SENZA classificatore: tipo e sicurezza null, come prima", e["tipo"] is None and e["sicurezza"] is None
              and e["durata_s"] == 60 and senza.nuova_classificazione is None)

    c = cl.Classificatore(file_modello, 0.6)
    c.aggiorna()
    g = gemello.Gemello("A", info, "veri", dict(VALORI_DEMO), c)
    caso = random.Random(5)
    i_msg, f_msg = messaggi_finti("lavori", caso)
    g.da_misura(misura(1, "inizio_evento", t, i_msg))
    e = g.dati["ultimo_evento"]
    controlla("inizio_evento: nessuna classificazione, tipo ancora null", e["tipo"] is None and e["sicurezza"] is None
              and g.nuova_classificazione is None and "tipo_provvisorio" not in e, e)
    g.da_misura(misura(1, "aggiornamento", "2026-11-10T15:11:00.0Z", i_msg))
    controlla("aggiornamento: non classifica", g.nuova_classificazione is None)
    g.da_misura(misura(1, "fine_evento", "2026-11-10T15:12:00.0Z", f_msg))
    e = g.dati["ultimo_evento"]
    controlla("fine_evento: il tipo 'lavori' con la sicurezza (una classificazione sola)", e["tipo"] == "lavori"
              and 0.6 <= e["sicurezza"] <= 1 and g.nuova_classificazione is not None and "tipo_provvisorio" not in e, e)
    controlla("il gemello resta un JSON valido (contratto F)", json.loads(g.json())["ultimo_evento"]["tipo"] == "lavori")
    controlla("finito l'evento, il messaggio di inizio si dimentica", g.misura_inizio is None)
    g.da_misura(misura(1, "fine_evento", "2026-11-10T15:20:00.0Z", f_msg))
    controlla("fine evento senza inizio (perso): classificato lo stesso", g.dati["ultimo_evento"]["tipo"] is not None)
    # l'ora d'inizio ricavata dalla fine (24/11): fine - durata - 6 finestre di calma + 1 finestra, come esempi.py
    from collegamenti import ora_da_testo as ora_da_testo_c
    durata_f = f_msg.get("durata_s") or 0
    atteso = datetime(2026, 11, 10, 15, 20, tzinfo=timezone.utc) - timedelta(seconds=durata_f + 25.6)
    controlla("inizio perso: l'ora d'inizio = fine - durata - 25,6 s (non solo - durata)",
              abs((ora_da_testo_c(g.dati["ultimo_evento"]["inizio"]) - atteso).total_seconds()) < 1.0,   # scritto al secondo
              (g.dati["ultimo_evento"]["inizio"], atteso))
    # la prova vera delle 17:29: A inizio 16:29:05.3; B inizio perso, fine 16:29:49.6 con durata 21 -> COMUNE
    import confronto as cf
    c2 = cf.Confronto(dict(cf.VALORI))
    c2.nuovo_evento("A", "2026-11-24T16:29:05.3Z", datetime(2026, 11, 24, 16, 29, 6, tzinfo=timezone.utc))
    fine_b = datetime(2026, 11, 24, 16, 29, 49, 600000, tzinfo=timezone.utc)
    inizio_b = fine_b - timedelta(seconds=21 + 25.6)
    gruppo = c2.nuovo_evento("B", inizio_b.strftime("%Y-%m-%dT%H:%M:%S.") + f"{inizio_b.microsecond // 100000}Z",
                             datetime(2026, 11, 24, 16, 29, 51, tzinfo=timezone.utc))
    controlla("prova vera 24/11: inizio di B perso, ricavato dalla fine -> evento COMUNE con A", gruppo is not None,
              inizio_b)
    # la ripresa del video del 3/12 alle 18:57: C e B arrivano insieme, A un secondo dopo la risposta dell'INGV di allora
    c3 = cf.Confronto(dict(cf.VALORI))
    t0 = datetime(2026, 12, 3, 17, 57, 30, tzinfo=timezone.utc)
    secondi = lambda s: t0 + timedelta(seconds=s)
    c3.nuovo_evento("C", "2026-12-03T17:57:30.0Z", secondi(0.5))
    g3 = c3.nuovo_evento("B", "2026-12-03T17:57:30.3Z", secondi(2))
    controlla("C e B insieme: evento comune, ma all'INGV non si chiede subito", g3 is not None and c3.domande_da_fare(secondi(2)) == [])
    c3.nuovo_evento("A", "2026-12-03T17:57:35.0Z", secondi(6))
    pronte = c3.domande_da_fare(secondi(8.1))
    controlla("dopo attesa_comune_s (6 s) si chiede all'INGV, e A arrivata dopo e' gia' nel gruppo (il messaggio dice A, B, C)",
              len(pronte) == 1 and cf.edifici_gruppo(pronte[0]) == ["A", "B", "C"], pronte and cf.edifici_gruppo(pronte[0]))
    vecchio_modo = cf.Confronto(dict(cf.VALORI, attesa_comune_s=0))
    vecchio_modo.nuovo_evento("C", "2026-12-03T17:57:30.0Z", secondi(0.5))
    vecchio_modo.nuovo_evento("B", "2026-12-03T17:57:30.3Z", secondi(2))
    controlla("con attesa_comune_s = 0 si chiede subito, come prima del 3/12", len(vecchio_modo.domande_da_fare(secondi(2))) == 1)

    class Guasto:
        def classifica(self, *a):
            raise RuntimeError("modello guasto")
    rotto = gemello.Gemello("A", info, "veri", dict(VALORI_DEMO), Guasto())
    rotto.da_misura(misura(1, "inizio_evento", t))
    _, testo = zitto(rotto.da_misura, misura(1, "fine_evento", "2026-11-10T15:11:30.0Z", durata_s=60))
    controlla("classificatore che si rompe: il gemello va avanti e lo dice", rotto.dati["ultimo_evento"]["tipo"] is None
              and rotto.dati["ultimo_evento"]["durata_s"] == 60 and "non riuscito" in testo, testo)
    vecchio = json.loads(senza.json())
    vecchio["ultimo_evento"]["tipo_provvisorio"] = True      # un gemello conservato da una versione vecchia del programma
    ripreso = gemello.Gemello("A", info, "veri", dict(VALORI_DEMO), c)
    controlla("riprende un gemello vecchio con tipo_provvisorio, e il campo sparisce",
              ripreso.riprendi(vecchio) and "tipo_provvisorio" not in ripreso.dati["ultimo_evento"])

    # la tabella "gemelli": una riga solo quando cambia qualcosa, e comunque ogni 10 minuti
    s = gemello.Gemello("A", info, "veri", dict(VALORI_DEMO))
    s.da_misura(misura(1, "periodico", t))
    prima = s.storia_da_scrivere(ora_s=0)
    s.da_misura(misura(1, "periodico", "2026-11-10T15:10:30.0Z"))
    controlla("storia: la prima riga si scrive sempre", prima is not None and prima.startswith("gemelli,edificio=A"), prima)
    controlla("storia: misura nuova ma stessi valori -> nessuna riga", s.storia_da_scrivere(ora_s=30) is None)
    s.dati["adesso"]["modo"] = "rinforzato"
    controlla("storia: cambia il modo -> riga nuova", "modo=\"rinforzato\"" in (s.storia_da_scrivere(ora_s=60) or ""))
    controlla("storia: subito dopo, niente di nuovo -> nessuna riga", s.storia_da_scrivere(ora_s=90) is None)
    controlla(f"storia: dopo {gemello.STORIA_ALMENO_OGNI_S} s la stessa riga si riscrive (il cruscotto vede che gemello.py va)",
              s.storia_da_scrivere(ora_s=60 + gemello.STORIA_ALMENO_OGNI_S) is not None)

    # avvisi.py
    d = g.dati
    controlla("testo_tipo: non_riconosciuto in parole, con la sicurezza",
              avvisi.testo_tipo("non_riconosciuto", 0.42) == "non riconosciuto (sicurezza 42%)")
    controlla("testo_tipo: tipo con la sicurezza", avvisi.testo_tipo("lavori", 0.8) == "lavori (sicurezza 80%)")
    controlla("testo_tipo: niente tipo -> niente riga", avvisi.testo_tipo(None) is None and avvisi.testo_tipo_evento(None) is None)
    ora = datetime(2026, 11, 10, 15, 10, tzinfo=timezone.utc)
    testo = avvisi.testo_comune(["Telaio A", "Telaio B"], ora, "TERREMOTO magnitudo 3.2 a 40 km (Appennino)")
    controlla("avviso del terremoto su Telegram: senza tipo di vibrazione", "TERREMOTO · sentito da" in testo
              and "Tipo di vibrazione" not in testo, testo)

    # le frasi fisse (al posto dell'LLM)
    testo = avvisi.testo_voto("Telaio A", "sano", "allarme", "frequenza -12.0% rispetto alla normale per 3 misure di fila: allarme")
    controlla("allarme per la frequenza: 'Cosa vuol dire' e 'Cosa controllare' giusti", "Cosa vuol dire:" in testo
              and "morbida" in testo and "Cosa controllare:" in testo and "viti" in testo, testo)
    s = avvisi.spiegazioni("inclinazione spostata di 0.50 gradi dal normale; il nodo tace: guasto, batteria o radio")
    controlla("un'inclinazione e un nodo muto: due motivi danno due frasi",
              len(s) == 2 and "piegato" in s[0][0] and "non sappiamo" in s[1][0], s)
    controlla("torna sano: nessuna spiegazione", "Cosa vuol dire" not in avvisi.testo_voto("Telaio A", "attenzione", "sano", "tutto nella norma"))
    controlla("motivo che non e' in tabella: nessuna riga vuota", avvisi.testo_spiegazioni("qualcosa di nuovo") == "")
    import rinforzo
    soglie = dict(VALORI_DEMO)
    sano = {"nome": "A", "salute": {"stato": "sano", "scostamento_freq_pct": -1.0, "variazione_incl_gradi": {}},
            "ultimo_evento": {"ingv": {"terremoto": False}}}
    rotto = {"nome": "B", "salute": {"stato": "attenzione", "scostamento_freq_pct": -8.0, "variazione_incl_gradi": {},
                                     "motivo": "frequenza -8.0% rispetto alla normale"},
             "ultimo_evento": {"ingv": {"terremoto": False}}}
    muto = {"nome": "B", "salute": {"stato": "sconosciuto", "scostamento_freq_pct": None, "variazione_incl_gradi": {},
                                    "motivo": "non posso giudicare: il nodo tace"}, "ultimo_evento": {"ingv": {"terremoto": False}}}
    sisma = dict(sano, ultimo_evento={"ingv": {"terremoto": True}})
    allarme = dict(sano, salute=dict(sano["salute"], stato="allarme", motivo="frequenza -12.0%"))
    v = lambda motivo, *dati, detto=None: rinforzo.verdetto_da_mandare(
        {"motivo": motivo, "edifici": [str(i) for i in range(len(dati))]}, {str(i): x for i, x in enumerate(dati)}, detto or {})
    controlla("verdetto: camion/lavori e edifici sani -> silenzio", not v("scossa", sano, sano))
    controlla("verdetto: un nodo muto dopo la vibrazione (non giudicabile) -> silenzio", not v("scossa", sano, muto))
    controlla("verdetto: frequenza calata dopo la vibrazione -> su Telegram", v("scossa", sano, rotto))
    controlla("verdetto: terremoto confermato dall'INGV -> su Telegram anche se tutto e' rientrato", v("scossa", sisma, sano))
    controlla("verdetto dopo un possibile danno rientrato -> silenzio (13/11)", not v("danno", sano))
    controlla("verdetto dopo un possibile danno in attenzione -> su Telegram", v("danno", rotto))
    controlla("verdetto dopo un possibile danno: l'allarme gia' detto NON si ripete (02/12)", not v("danno", allarme, detto={"0": "allarme"}))
    controlla("verdetto dopo un possibile danno: l'attenzione gia' detta non si ripete", not v("danno", rotto, detto={"0": "attenzione"}))
    controlla("verdetto dopo un possibile danno con il nodo muto -> silenzio (lo dice il Problema tecnico)", not v("danno", muto))
    testo = rinforzo.testo_verdetto({"motivo": "danno", "edifici": ["0"], "minuti": 2, "non_consegnati": set()}, {"0": rotto}, {"0": "sano"})
    controlla("verdetto dopo un possibile danno = ATTENZIONE confermata (un messaggio solo, con il motivo)",
              "ATTENZIONE · B" in testo and "Confermata dopo 2 minuti" in testo and "Verdetto" not in testo, testo)
    testo = rinforzo.testo_verdetto({"motivo": "scossa", "edifici": ["0", "1"], "minuti": 2, "non_consegnati": set()},
                                    {"0": dict(allarme, ultimo_evento={"ingv": {"terremoto": True}}), "1": sano}, {"0": "allarme"})
    controlla("riepilogo dopo il terremoto: chi e' gia' in allarme e' 'gia' segnalato', chi sta bene lo dice",
              "Verdetto dopo il terremoto" in testo and "già segnalato" in testo and "nessun segno di danno" in testo, testo)
    r = rinforzo.Rinforzi({"minuti": 2, "pausa_min": 10, "attesa_fine_max_s": 600}, soglie, 60)
    r.ricorda("danno", ["A"])
    controlla("in_corso_per: vero per l'edificio del rinforzo, falso per gli altri", r.in_corso_per("A") and not r.in_corso_per("B"))
    controlla("il messaggio 'Rinforzo automatico' all'inizio non esiste piu'", not hasattr(rinforzo, "testo_inizio_danno"))
    # la regola 1 del rinforzo (02/12): solo una frequenza calata e non ancora confermata; l'inclinazione no
    sospetto = {"stato": "sano", "scostamento_freq_pct": -7.0, "livelli": {"frequenza": "sano", "inclinazione": "sano"}}
    controlla("rinforzo: una frequenza a -7% non ancora confermata -> parte", rinforzo.sospetto_frequenza(sospetto, soglie) is not None)
    controlla("rinforzo: frequenza gia' confermata (attenzione) -> non riparte",
              rinforzo.sospetto_frequenza(dict(sospetto, livelli={"frequenza": "attenzione"}), soglie) is None)
    controlla("rinforzo: inclinazione spostata, frequenza normale -> NON parte (l'inclinazione non ha rinforzo)",
              rinforzo.sospetto_frequenza({"stato": "attenzione", "scostamento_freq_pct": -1.0,
                                           "livelli": {"frequenza": "sano", "inclinazione": "attenzione"}}, soglie) is None)
    controlla("rinforzo: nodo non giudicabile -> non parte", rinforzo.sospetto_frequenza(dict(sospetto, stato="sconosciuto"), soglie) is None)
    r2 = rinforzo.Rinforzi({"minuti": 2, "pausa_min": 10, "attesa_fine_max_s": 600}, soglie, 60)
    controlla("rinforzo: dopo_misura parte, poi il freno lo ferma",
              r2.dopo_misura("A", sospetto, "normale") and (r2.ricorda("danno", ["A"]) or True)
              and r2.dopo_misura("A", sospetto, "normale") is None)
    controlla("rinforzo: con il nodo gia' rinforzato (dall'ingegnere) non parte", r2.dopo_misura("B", sospetto, "rinforzato") is None)

    # /riparato: la taratura (13/11)
    t_g = gemello.Gemello("A", info, "veri", dict(VALORI_DEMO))
    t_g.salute.usa_fotografia({"roll": {"normale": 0.0, "dispersione": 0.01}, "pitch": {"normale": 0.0, "dispersione": 0.01},
                               "freq": None, "ore": 0.3}, "2026-11-13T16:00:00Z")
    t_g.salute.livelli["inclinazione"] = "allarme"
    t_g.salute.inizia_taratura()
    t_g.dati["collegamento"].update(nodo_online=True, ultimo_messaggio="2026-11-13T16:00:00Z", sensore_ok=True, gateway_online=True)
    voto = t_g.salute.calcola(t_g.dati)
    controlla("taratura: voto 'sconosciuto' con il motivo, e i colori di prima dimenticati",
              voto["stato"] == "sconosciuto" and "in taratura" in voto["motivo"] and t_g.salute.livelli["inclinazione"] == "sano", voto)
    ric = t_g.salute.ricordi()
    altro = gemello.Gemello("A", info, "veri", dict(VALORI_DEMO))
    altro.salute.riprendi(ric, {})
    controlla("taratura: continua dopo un riavvio (memoria del gemello)", altro.salute.taratura_da is not None, ric)
    t_g.salute.fine_taratura()
    controlla("taratura finita: si torna a giudicare", t_g.salute.calcola(t_g.dati)["stato"] != "sconosciuto"
              or "in taratura" not in t_g.salute.calcola(t_g.dati)["motivo"])
    testo = avvisi.testo_riparato_conferma("Edificio A", "A", 10)
    controlla("/riparato senza 'si': chiede conferma con il comando giusto", "/riparato A si" in testo, testo)
    vecchia = {"roll": {"normale": -0.62}, "pitch": {"normale": 2.91}, "freq": {"normale": 5.8, "affidabile": True}}
    nuova = {"roll": {"normale": -0.67}, "pitch": {"normale": 3.19}, "freq": {"normale": 5.7, "affidabile": True}, "periodici": 12}
    righe_c = avvisi.confronto_normalita(vecchia, nuova)
    controlla("nuova normalita': confronto con la vecchia (pitch +0.28 gradi, frequenza 98%)",
              any("+0.28" in r for r in righe_c) and any("98%" in r for r in righe_c), righe_c)
    testo = avvisi.testo_nuova_normalita("Edificio A", None, nuova, datetime.now(timezone.utc))
    controlla("nuova normalita' senza la vecchia: niente 'prima', nessun errore", "prima" not in testo and "12 misure" in testo, testo)
    controlla("/riparato nel menu di Telegram", any(c == "riparato" for c, _ in avvisi.MENU))
    ed = lambda n, st, mot, modo="normale", on=True: {"nome": n, "salute": {"stato": st, "motivo": mot},
                                                      "adesso": {"modo": modo, "evento_in_corso": False},
                                                      "collegamento": {"ultimo_messaggio": "x", "nodo_online": on}}
    testo = avvisi.testo_edifici(True, [ed("Edificio A", "sano", "tutto nella norma"),
                                        ed("Edificio B", "attenzione", "inclinazione spostata di 0.40 gradi dal normale (oltre 0.3 per 3 misure di fila)", "rinforzato"),
                                        ed("Edificio C", "sconosciuto", "in taratura dalle 18:05: sto rifacendo", on=False)])
    controlla("/edifici: una riga per edificio, motivo corto, rinforzo, taratura e nodo muto",
              "Edificio A</b>: sano" in testo and "attenzione (inclinazione spostata di 0,40 gradi dal normale) · in rinforzo" in testo
              and "in taratura · nodo muto" in testo and "Gateway" not in testo, testo)
    controlla("/edifici: gateway spento in cima", "Gateway SPENTO" in avvisi.testo_edifici(False, []))
    controlla("/edifici nel menu di Telegram", any(c == "edifici" for c, _ in avvisi.MENU))

    # l'INGV di prova (scenari.py): solo per gruppi di edifici tutti virtuali, solo finche' non scade
    import confronto
    vero_file = confronto.FILE_INGV_PROVA
    confronto.FILE_INGV_PROVA = Path(tempfile.gettempdir()) / "ingv_di_prova_controllo.json"
    try:
        virt, vero_ed = {"sensore_temperatura": "simulato"}, {"sensore_temperatura": "DHT22"}
        controlla("INGV di prova: senza file nessun terremoto finto", confronto.risposta_di_prova([virt, virt]) is None)
        confronto.FILE_INGV_PROVA.write_text(json.dumps({"fino_a": "2099-01-01T00:00:00Z", "magnitudo": 3.8, "distanza_km": 25}))
        r = confronto.risposta_di_prova([virt, virt])
        controlla("INGV di prova: edifici tutti virtuali -> terremoto finto, scritto 'DI PROVA'",
                  r and r["terremoto"] and "DI PROVA" in r["luogo"], r)
        controlla("INGV di prova: MAI se nel gruppo c'e' un edificio vero (A o B)", confronto.risposta_di_prova([virt, vero_ed]) is None)
        confronto.FILE_INGV_PROVA.write_text(json.dumps({"fino_a": "2020-01-01T00:00:00Z"}))
        controlla("INGV di prova: scaduto -> nessun terremoto finto", confronto.risposta_di_prova([virt, virt]) is None)
        # la scena del video (3/12, pulsante «Terremoto» di nodo_virtuale.py): anche A e B, per pochi minuti
        confronto.FILE_INGV_PROVA.write_text(json.dumps({"fino_a": "2099-01-01T00:00:00Z", "magnitudo": 3.8, "distanza_km": 25,
                                                         "scena_video": True}))
        r = confronto.risposta_di_prova([vero_ed, vero_ed, virt])
        controlla("scena del video: A, B e C -> terremoto, senza la scritta 'di prova'",
                  r and r["terremoto"] and r["luogo"] == confronto.LUOGO_SCENA_VIDEO and "PROVA" not in r["luogo"], r)
        controlla("scena del video: vale anche per A e B soli (C puo' arrivare dopo)",
                  (confronto.risposta_di_prova([vero_ed, vero_ed]) or {}).get("terremoto") is True)
        confronto.FILE_INGV_PROVA.write_text(json.dumps({"fino_a": "2020-01-01T00:00:00Z", "scena_video": True}))
        controlla("scena del video scaduta -> A e B di nuovo protetti", confronto.risposta_di_prova([vero_ed, vero_ed]) is None)
        confronto.FILE_INGV_PROVA.write_text(json.dumps({"fino_a": "2099-01-01T00:00:00Z", "scena_video": "si"}))
        controlla("scena del video: serve proprio true, non un valore qualunque",
                  confronto.risposta_di_prova([vero_ed, vero_ed]) is None)
    finally:
        confronto.FILE_INGV_PROVA.unlink(missing_ok=True)
        confronto.FILE_INGV_PROVA = vero_file

    testo = rinforzo.testo_inizio_scossa(["Telaio A", "Telaio B"], [], 5, True, [("Telaio A", d["ultimo_evento"]), ("Telaio B", None)])
    controlla("rinforzo dopo la vibrazione comune: il tipo di A, niente per B", "Tipo di vibrazione: Telaio A: lavori (sicurezza" in testo
              and "Telaio B:" not in testo, testo)
    controlla("rinforzo senza tipi: nessuna riga del tipo",
              "Tipo di vibrazione" not in rinforzo.testo_inizio_scossa(["A", "B"], [], 5, True))
    controlla("/stato: l'ultimo evento con il tipo", "Ultimo evento" in avvisi.testo_gemello(d) and "lavori" in avvisi.testo_gemello(d))
    controlla("/stato senza tipo: uguale a prima", "Ultimo evento" not in avvisi.testo_gemello(senza.dati))
    pericoloso = dict(d, ultimo_evento=dict(d["ultimo_evento"], tipo="<b>x</b>"))
    controlla("testi protetti per l'HTML di Telegram", "&lt;b&gt;x" in avvisi.testo_gemello(pericoloso))


def prova_voto_nuovo():
    print("5b. Il voto e gli avvisi dal 02/12: regola dei 3 di fila, danno contro problemi tecnici, niente attese")
    import avvisi
    import gemello
    from normalita import VALORI_DEMO

    foto = {"roll": {"normale": 0.5, "dispersione": 0.01}, "pitch": {"normale": 0.3, "dispersione": 0.01},
            "freq": {"normale": 5.7, "affidabile": True, "pendenza_hz_grado": None, "temp_rif": None, "dispersione": 0.05}}

    def nuovo(sensore="DHT22"):
        g = gemello.Gemello("A", {"nodo": 1, "nome": "Telaio A", "lat": 44.6, "lon": 10.9, "sensore_temperatura": sensore},
                            "veri", dict(VALORI_DEMO))
        g.salute.usa_fotografia(foto, "2026-12-02T10:00:00Z")
        g.dati["collegamento"]["gateway_online"] = True
        return g

    def manda(g, n, **valori):
        """n misure periodiche uguali; restituisce gli stati del voto dopo ciascuna."""
        stati = []
        for i in range(n):
            g.da_misura(misura(1, "periodico", f"2026-12-02T10:{len(stati) + 10:02d}:00.0Z", **valori))
            g.controlla_silenzio(60, ora=datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc))   # mai muto: l'ora e' "prima"
            stati.append(g.dati["salute"]["stato"])
        return stati

    # l'inclinazione: 0,4 gradi in piu' (roll 0.5 -> 0.9)
    g = nuovo()
    controlla("3 di fila: inclinazione 0,4 gradi -> sano, sano, ATTENZIONE alla terza misura",
              manda(g, 3, roll=0.9) == ["sano", "sano", "attenzione"], g.dati["salute"])
    controlla("3 di fila: il motivo dice la regola", "per 3 misure di fila" in g.dati["salute"]["motivo"], g.dati["salute"]["motivo"])
    controlla("3 di fila: per tornare sano servono 3 misure normali (resta giallo, giallo, poi SANO)",
              manda(g, 3, roll=0.5) == ["attenzione", "attenzione", "sano"], g.dati["salute"])
    g = nuovo()
    manda(g, 3, roll=0.9)
    controlla("valore che balla intorno alla soglia (0,28 / 0,32): il colore NON cambia avanti e indietro",
              manda(g, 6, roll=0.78) + manda(g, 1, roll=0.82) + manda(g, 1, roll=0.78) ==
              ["attenzione"] * 2 + ["sano"] * 4 + ["sano", "sano"], g.dati["salute"])
    g = nuovo()
    controlla("allarme: 1,2 gradi per 3 misure di fila -> ROSSO alla terza", manda(g, 3, roll=1.7)[-1] == "allarme")
    controlla("allarme: per scendere servono 3 misure sotto 1 grado (poi giallo, se sopra 0,3)",
              manda(g, 3, roll=1.2) == ["allarme", "allarme", "attenzione"], g.dati["salute"])
    # la frequenza: -7%
    g = nuovo()
    controlla("frequenza -7%: sano, sano, ATTENZIONE alla terza (la prima fa partire il rinforzo, in gemello.py)",
              manda(g, 3, freq=5.7 * 0.93) == ["sano", "sano", "attenzione"], g.dati["salute"])
    controlla("frequenza: il voto scrive i colori (livelli) per il rinforzo",
              g.dati["salute"]["livelli"] == {"frequenza": "attenzione", "inclinazione": "sano"}, g.dati["salute"])
    # i problemi tecnici: voto "sconosciuto", mai giallo
    g = nuovo()
    manda(g, 3)
    g.dati["collegamento"]["gateway_online"] = False
    g.segna_aggiornato()
    controlla("gateway spento: edificio VERO 'sconosciuto' (non posso giudicare), non giallo",
              g.dati["salute"]["stato"] == "sconosciuto" and "gateway spento" in g.dati["salute"]["motivo"], g.dati["salute"])
    c = nuovo("simulato")
    manda(c, 3)
    c.dati["collegamento"]["gateway_online"] = False
    c.segna_aggiornato()
    controlla("gateway spento: l'edificio VIRTUALE resta sano (non passa dal gateway)", c.dati["salute"]["stato"] == "sano",
              c.dati["salute"])
    g = nuovo()
    manda(g, 3)
    controlla("sensore in errore: per 2 messaggi niente, al terzo di fila 'sconosciuto' e problema 'sensore'",
              manda(g, 3, stato={"errore_sensore": True}) == ["sano", "sano", "sconosciuto"] and g.problemi_tecnici() == "sensore",
              (g.dati["salute"], g.problemi_tecnici()))
    controlla("sensore di nuovo a posto dopo 3 messaggi buoni", manda(g, 3)[-1] == "sano" and g.problemi_tecnici() == "ok")
    g.dati["collegamento"]["persi_24h"] = 12
    g.segna_aggiornato()
    controlla("troppi messaggi persi: problema tecnico 'persi', ma il voto resta sano",
              g.problemi_tecnici() == "persi" and g.dati["salute"]["stato"] == "sano", g.dati["salute"])
    g.dati["collegamento"]["persi_24h"] = 0
    manda(g, 3, roll=0.9)
    g.controlla_silenzio(60, ora=datetime(2030, 1, 1, tzinfo=timezone.utc))
    controlla("nodo muto: 'sconosciuto', il motivo ricorda l'ultimo voto dalle misure, problema 'muto'",
              g.dati["salute"]["stato"] == "sconosciuto" and "l'ultimo voto dalle misure era attenzione" in g.dati["salute"]["motivo"]
              and g.problemi_tecnici() == "muto", g.dati["salute"])
    controlla("la scossa forte non conta piu': un picco di 8 m/s2 lascia sano", manda(nuovo(), 3, picco=8.0)[-1] == "sano")
    g = nuovo()
    manda(g, 1)
    g.dati["collegamento"]["ultimo_messaggio"] = "2026-01-01T00:00:00Z"   # come un gemello ripreso dal broker dopo giorni
    g.avviato = datetime(2030, 1, 1, tzinfo=timezone.utc)                  # il programma e' appena partito
    controlla("appena avviato, un ultimo messaggio vecchio non rende muto il nodo (il silenzio si conta dall'avvio)",
              not g.controlla_silenzio(60, ora=datetime(2030, 1, 1, 0, 0, 10, tzinfo=timezone.utc)))
    controlla("ma dopo 2,5 periodi dall'avvio senza messaggi il nodo e' muto",
              g.controlla_silenzio(60, ora=datetime(2030, 1, 1, 0, 3, tzinfo=timezone.utc)) and g.problemi_tecnici() == "muto")

    # durante un rinforzo automatico aspetta il verdetto solo il giallo della frequenza (dimostrazione del 02/12)
    import rinforzo
    giallo_freq = {"stato": "attenzione", "livelli": {"frequenza": "attenzione", "inclinazione": "sano"}}
    giallo_incl = {"stato": "attenzione", "livelli": {"frequenza": "sano", "inclinazione": "attenzione"}}
    giallo_tutti = {"stato": "attenzione", "livelli": {"frequenza": "attenzione", "inclinazione": "attenzione"}}
    rosso = {"stato": "allarme", "livelli": {"frequenza": "allarme", "inclinazione": "sano"}}
    controlla("rinforzo in corso: il giallo della sola frequenza aspetta il verdetto",
              rinforzo.aspetta_il_verdetto(giallo_freq, True) and not rinforzo.aspetta_il_verdetto(giallo_freq, False))
    controlla("rinforzo in corso: il giallo dell'inclinazione parte SUBITO (se si inclina, si inclina)",
              not rinforzo.aspetta_il_verdetto(giallo_incl, True) and not rinforzo.aspetta_il_verdetto(giallo_tutti, True))
    controlla("rinforzo in corso: l'allarme non aspetta mai", not rinforzo.aspetta_il_verdetto(rosso, True))

    # il filtro di Telegram: niente attese
    f = avvisi.FiltroVoto()
    controlla("filtro: la prima volta niente (tranne l'allarme)", f.aggiorna("A", "sano") is None)
    controlla("filtro: cambia -> avvisa SUBITO", f.aggiorna("A", "attenzione") == ("sano", "attenzione"))
    controlla("filtro: uguale -> niente", f.aggiorna("A", "attenzione") is None)
    controlla("filtro: 'sconosciuto' -> niente, e non dimentica cosa ha detto",
              f.aggiorna("A", "sconosciuto") is None and f.aggiorna("A", "attenzione") is None)
    controlla("filtro: gateway spento -> solo l'allarme", f.aggiorna("A", "sano", gateway_spento=True) is None
              and f.aggiorna("A", "allarme", gateway_spento=True) == ("attenzione", "allarme"))
    controlla("niente piu' attesa nelle impostazioni", not hasattr(avvisi, "leggi_attesa"))

    # i testi dei problemi tecnici
    testo = avvisi.testo_tecnico("Telaio A", "ok", "muto")
    controlla("Problema tecnico: nodo muto, cosa controllare, 'non e' un segno di danno'",
              "Problema tecnico · Telaio A" in testo and "tace" in testo and "Cosa controllare" in testo
              and "Non è un segno di danno" in testo and "ATTENZIONE" not in testo, testo)
    testo = avvisi.testo_tecnico("Telaio A", "muto", "ok")
    controlla("Problema tecnico risolto: il nodo e' di nuovo acceso", "risolto" in testo and "di nuovo acceso" in testo, testo)
    testo = avvisi.testo_tecnico("Telaio A", "sensore", "persi")
    controlla("Problema tecnico: uno nuovo e uno risolto nello stesso messaggio",
              "perde troppi messaggi" in testo and "Risolto: il sensore funziona di nuovo" in testo, testo)
    controlla("gateway spento: e' un Problema tecnico", "Problema tecnico · Gateway SPENTO" in avvisi.testo_gateway(False))
    controlla("la spiegazione della 'scossa forte' non c'e' piu'", not any(p == "scossa forte" for p, _, _ in avvisi.SPIEGAZIONI))


def prova_gemello_intero(cartella, file_modello):
    print("6. gemello.py intero (main) con broker, database, INGV e Telegram finti: evento comune su A e B")
    import gemello
    import confronto as cf6
    # dal 3/12 all'INGV si chiede attesa_comune_s secondi dopo l'evento comune: qui quei secondi passano davvero
    aspetta_ingv = lambda: sonno(cf6.VALORI["attesa_comune_s"] + 0.3)

    pubblicati, telegram_mandati = [], []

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
            return False

    client = ClientFinto()
    imp = configparser.ConfigParser()
    imp.read_string("[dati]\nquali = veri\nperiodico_s = 60\n[classificatore]\nsicurezza_minima = 0.6\n"
                    "[telegram]\ntoken = finto-per-la-prova\n"
                    "[edificio A]\nnodo = 1\nnome = Telaio A\nlat = 44.6\nlon = 10.9\n"
                    "[edificio B]\nnodo = 2\nnome = Telaio B\nlat = 44.6\nlon = 10.9\n")

    class TelegramFinto(gemello.Telegram):
        def leggi_chat(self):
            return 1

        def parti(self):
            pass

        def manda(self, testo):
            telegram_mandati.append(testo)

        @contextlib.contextmanager
        def sta_scrivendo(self, chat):       # niente "sta scrivendo..." vero: nessuna chiamata a Telegram
            yield

    modello_vivo = cartella / "vivo.joblib"
    caso = random.Random(11)
    adesso = datetime.now(timezone.utc)
    testo_ora = lambda s: (adesso + timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%S.0Z")
    ia, fa = messaggi_finti("scossa", caso)
    ib, fb = messaggi_finti("scossa", caso)

    class Codice:
        is_failure = False

    passi = [
        lambda: client.on_connect(client, None, None, Codice(), None),
        lambda: [client.on_message(client, None, Messaggio("shm/nodi/1/misure", misura(1, "inizio_evento", testo_ora(0), ia))),
                 client.on_message(client, None, Messaggio("shm/nodi/2/misure", misura(2, "inizio_evento", testo_ora(0.4), ib)))],
        aspetta_ingv,                       # qui il programma chiede all'INGV (finto) e manda l'avviso dell'evento comune
        lambda: [client.on_message(client, None, Messaggio("shm/nodi/1/misure", misura(1, "fine_evento", testo_ora(50), fa))),
                 client.on_message(client, None, Messaggio("shm/nodi/2/misure", misura(2, "fine_evento", testo_ora(51), fb)))],
        lambda: (modello_vivo.write_bytes(file_modello.read_bytes()),     # un classificatore addestrato a programma acceso
                 os.utime(modello_vivo, (time.time() + 10, time.time() + 10))),
        lambda: None,
    ]

    def dormi(secondi):
        if not passi:
            raise KeyboardInterrupt
        passi.pop(0)()

    sostituiti = {"leggi_impostazioni": lambda: imp, "nuovo_client_mqtt": lambda i, n, t: (client, "broker-finto", 8883),
                  "chiedi_influxdb": lambda i, s: [], "Telegram": TelegramFinto,
                  "chiedi_ingv": lambda *a: {"terremoto": True, "magnitudo": 3.2, "distanza_km": 40, "luogo": "Appennino", "ora": None},
                  "Classificatore": type("C", (), {"da_impostazioni": staticmethod(
                      lambda i: cl.Classificatore.da_impostazioni(i, file=modello_vivo))})}
    originali = {k: getattr(gemello, k) for k in sostituiti}
    sonno = gemello.time.sleep
    shutil_copia = file_modello.read_bytes()
    modello_vivo.write_bytes(shutil_copia)
    try:
        for k, v in sostituiti.items():
            setattr(gemello, k, v)
        gemello.time.sleep = dormi
        _, testo = zitto(gemello.main)
    finally:
        for k, v in originali.items():
            setattr(gemello, k, v)
        gemello.time.sleep = sonno
    righe = [json.loads(p)["riga"] for t, p in pubblicati if t == "shm/analisi/registra"]
    classi = [r for r in righe if r.startswith("classificazioni,")]
    # lo schermo del gemello e' quello di schermo.py (30/11): lista di controllo all'avvio, righe "◆ A classificatore: ..."
    controlla("all'avvio dice che il classificatore e' pronto", "✓ Classificatore" in testo and "Random Forest" in testo, testo[:500])
    controlla("2 righe 'classificazioni' (A e B, una per evento, a fine evento)", len(classi) == 2, classi)
    controlla("righe senza 'provvisorio', edificio e dati giusti", not any("provvisorio" in r for r in classi)
              and any(r.startswith("classificazioni,edificio=A,dati=veri ") for r in classi)
              and any(r.startswith("classificazioni,edificio=B,dati=veri ") for r in classi), classi)
    ultimo_a = [json.loads(p) for t, p in pubblicati if t == "shm/gemelli/A"][-1]["ultimo_evento"]
    controlla("nel gemello conservato di A: il tipo, senza tipo_provvisorio", ultimo_a["tipo"] is not None
              and "tipo_provvisorio" not in ultimo_a, ultimo_a)
    controlla("in finestra: la riga del classificatore, senza provvisorio", "◆ A classificatore:" in testo
              and "◆ B classificatore:" in testo and "provvisorio" not in testo)
    comune = [m for m in telegram_mandati if "TERREMOTO · sentito da" in m]
    controlla("terremoto confermato dall'INGV: su Telegram l'avviso TERREMOTO, senza tipo", comune and "Tipo di vibrazione" not in comune[0],
              telegram_mandati)
    scossa = [m for m in telegram_mandati if "Rinforzo dopo il terremoto" in m]
    controlla("su Telegram il tipo dei due telai arriva nel messaggio del rinforzo, a fine evento",
              scossa and "Tipo di vibrazione: Telaio A:" in scossa[0] and "Telaio B:" in scossa[0]
              and "provvisorio" not in scossa[0], telegram_mandati)
    controlla("prima l'avviso TERREMOTO, poi il rinforzo con il tipo",
              comune and scossa and telegram_mandati.index(comune[0]) < telegram_mandati.index(scossa[0]))
    controlla("riga 'eventi' del confronto ancora scritta (C5 invariato)", any(r.startswith("eventi,") and 'tipo="comune"' in r for r in righe))
    controlla("classificatore ricaricato quando il file cambia", "Classificatore aggiornato: Random Forest" in testo, testo[-800:])

    # stesso giro SENZA modello: deve andare come prima
    pubblicati.clear()
    telegram_mandati.clear()
    modello_vivo.unlink()
    passi[:] = [
        lambda: client.on_connect(client, None, None, Codice(), None),
        lambda: [client.on_message(client, None, Messaggio("shm/nodi/1/misure", misura(1, "inizio_evento", testo_ora(100), ia))),
                 client.on_message(client, None, Messaggio("shm/nodi/1/misure", misura(1, "fine_evento", testo_ora(150), fa)))],
    ]
    try:
        for k, v in sostituiti.items():
            setattr(gemello, k, v)
        gemello.time.sleep = dormi
        _, testo = zitto(gemello.main)
    finally:
        for k, v in originali.items():
            setattr(gemello, k, v)
        gemello.time.sleep = sonno
    righe = [json.loads(p)["riga"] for t, p in pubblicati if t == "shm/analisi/registra"]
    ultimo_a = [json.loads(p) for t, p in pubblicati if t == "shm/gemelli/A"][-1]["ultimo_evento"]
    controlla("senza classificatore.joblib: nessuna riga 'classificazioni', tipo null, il resto funziona",
              not any(r.startswith("classificazioni,") for r in righe) and ultimo_a["tipo"] is None and ultimo_a["durata_s"] is not None
              and "manca vivo.joblib" in testo, testo[:400])

    # vibrazione comune a A e B SENZA terremoto (camion, lavori...): il confronto la registra, ma Telegram tace
    pubblicati.clear()
    telegram_mandati.clear()
    sostituiti["chiedi_ingv"] = lambda *a: {"terremoto": False, "magnitudo": None, "distanza_km": None, "luogo": None, "ora": None}
    passi[:] = [
        lambda: client.on_connect(client, None, None, Codice(), None),
        lambda: [client.on_message(client, None, Messaggio("shm/nodi/1/misure", misura(1, "inizio_evento", testo_ora(200), ia))),
                 client.on_message(client, None, Messaggio("shm/nodi/2/misure", misura(2, "inizio_evento", testo_ora(200.4), ib)))],
        aspetta_ingv,
        lambda: [client.on_message(client, None, Messaggio("shm/nodi/1/misure", misura(1, "fine_evento", testo_ora(250), fa))),
                 client.on_message(client, None, Messaggio("shm/nodi/2/misure", misura(2, "fine_evento", testo_ora(251), fb)))],
        lambda: None,
    ]
    try:
        for k, v in sostituiti.items():
            setattr(gemello, k, v)
        gemello.time.sleep = dormi
        _, testo = zitto(gemello.main)
    finally:
        for k, v in originali.items():
            setattr(gemello, k, v)
        gemello.time.sleep = sonno
    righe = [json.loads(p)["riga"] for t, p in pubblicati if t == "shm/analisi/registra"]
    controlla("vibrazione comune senza terremoto: registrata nel database come 'comune'",
              any(r.startswith("eventi,") and 'tipo="comune"' in r for r in righe), righe)
    # (i dati finti hanno un'inclinazione diversa dalla fotografia: il "possibile danno" che ne viene e' giusto e si ignora qui)
    sulla_vibrazione = [m for m in telegram_mandati if "TERREMOTO" in m or "Rinforzo dopo" in m or "vibrazione comune" in m]
    controlla("vibrazione comune senza terremoto: nessun messaggio su Telegram per la vibrazione", sulla_vibrazione == [],
              telegram_mandati)
    controlla("vibrazione comune senza terremoto: il rinforzo parte lo stesso (in silenzio)",
              any(t.startswith("shm/comandi/") for t, p in pubblicati), [t for t, p in pubblicati])
    controlla("possibile danno: nessun messaggio 'Rinforzo automatico' all'inizio (13/11)",
              not any("Rinforzo automatico" in m for m in telegram_mandati), telegram_mandati)
    controlla("possibile danno in misura: niente 'ATTENZIONE' sul telefono mentre si misura (13/11)",
              not any("ATTENZIONE" in m for m in telegram_mandati), telegram_mandati)


def main():
    print(__doc__.split("\n\n")[1])
    with tempfile.TemporaryDirectory() as cartella:
        cartella = Path(cartella)
        prova_caratteristiche()
        prova_esempi(cartella)
        file_modello = prova_addestra(cartella)
        prova_uso(cartella, file_modello)
        prova_gemello(cartella, file_modello)
        prova_voto_nuovo()
        prova_gemello_intero(cartella, file_modello)
    print(f"\n{len(PASSATI)} controlli superati, {len(FALLITI)} non superati (DATI FINTI: provano il codice, non l'accuratezza).")
    if FALLITI:
        print("Non superati: " + "; ".join(FALLITI))
        sys.exit(1)


if __name__ == "__main__":
    main()
