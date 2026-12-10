"""SHM-Sync - Raccogliere ed etichettare gli esempi per il classificatore (formato degli esempi: contratto G di INTERFACCE.md).

Il classificatore impara da esempi ETICHETTATI: si fa una vibrazione sul telaio e si scrive che cos'era e quando.
Gli esempi sono gli eventi che i nodi hanno gia' mandato (inizio_evento, aggiornamento, fine_evento): stanno nel database
InfluxDB, tabella misure. Qui non si inventa niente: si dice soltanto "gli eventi di quei minuti erano traffico".

Tre comandi, dalla cartella python di SHM-Sync:

  .venv\\Scripts\\python esempi.py segna lavori A           durante le prove: dice VIA e STOP e scrive la riga in prove_telai.csv
  .venv\\Scripts\\python esempi.py segna lavori A 60 10     ...60 secondi a ripetizione, 10 ripetizioni (pausa di 60 s tra l'una e l'altra)
  .venv\\Scripts\\python esempi.py segna lavori A 30-90 10  ...ogni volta una durata a caso tra 30 e 90 s (consigliato: se i lavori
                                                          durano sempre 60 s, il modello impara il cronometro e non la vibrazione)
  .venv\\Scripts\\python esempi.py segna scossa A,B 20 5 giorno2    ...con il nome della sessione di prove (senza: la data di oggi)
  .venv\\Scripts\\python esempi.py segna scossa A 10 3 giorno1 "firmware LBT"   ...con una nota (tra virgolette), scritta nella
                                                          colonna note di ogni ripetizione: firmware, chi fa la prova, dove sta il nodo

  .venv\\Scripts\\python esempi.py raccogli                 dopo le prove: prende dal database gli eventi delle finestre di
                                                          prove_telai.csv e li scrive, con l'etichetta, in esempi.csv
  .venv\\Scripts\\python esempi.py mostra                   quanti esempi ci sono, per tipo, edificio e sessione

prove_telai.csv si puo' anche scrivere o correggere a mano (con Excel o il Blocco note), una riga per prova:
    inizio;fine;edifici;etichetta;sessione;note
    2026-11-10 16:10:00;2026-11-10 16:12:00;A;traffico;giorno1;picchiettare al banco
Le ore sono quelle del computer (ora italiana). Si puo' scrivere anche 10/11/2026 16:10.

Le regole:
  - un evento appartiene a una prova se e' COMINCIATO tra inizio e fine (con 10 s di margine) ed e' di un edificio della riga;
  - esempi.csv si riscrive ogni volta, ma gli esempi gia' raccolti restano anche quando il database li ha cancellati
    (InfluxDB gratuito tiene i dati solo 30 giorni): esempi.csv va salvato su GitHub;
  - l'etichetta viene SEMPRE da prove_telai.csv: correggendo una riga e rilanciando raccogli, l'esempio cambia etichetta;
    togliendo una riga, i suoi esempi spariscono;
  - si usano solo le misure VERE (simulato = false). Con  esempi.py raccogli simulati  si prendono quelle degli edifici virtuali
    (nodo_virtuale.py, scenari.py). E' la strada che usiamo: l'edificio C genera vibrazioni
    "fisiche" (vibrazioni.py) di lavori, traffico e scossa, e gli esempi si raccolgono cosi' (sono dichiarati simulati);
  - gli eventi in sorveglianza rinforzata si tengono, ma sono segnati: la soglia del nodo e' piu' bassa e i numeri cambiano.
"""
import csv
import random
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from classificatore import CAMPI, ETICHETTE, FILE_ESEMPI
from collegamenti import CARTELLA, adesso, chiedi_influxdb, leggi_edifici, leggi_impostazioni, ora_da_testo, ora_testo

FILE_PROVE = CARTELLA / "prove_telai.csv"
COLONNE_PROVE = ("inizio", "fine", "edifici", "etichetta", "sessione", "note")
COLONNE_ESEMPI = (("evento", "gruppo", "etichetta", "sessione", "prova", "edificio", "nodo", "inizio", "durata_s", "aggiornamenti",
                   "rinforzato", "simulato") + tuple("i_" + c for c in CAMPI) + tuple("f_" + c for c in CAMPI))
MARGINE_S = 10                 # l'evento comincia qualche secondo dopo il VIA: la prima finestra da 5 s deve finire
INSIEME_S = 5.5                # due edifici con un evento entro 5,5 s nella stessa prova: e' la stessa scossa (come confronto.py:
                               # l'inizio e' la fine della finestra di 5,12 s, non allineata tra i nodi)
PAUSA_S = 60                   # tra due ripetizioni: il nodo chiude l'evento dopo 30 s di calma, piu' una finestra di margine
PRIMA_S = 120                  # nel database si cerca da poco prima della prima prova...
DOPO_S = 600                   # ...a un po' dopo l'ultima: il fine_evento arriva 30 s dopo la fine della vibrazione (o di piu')
DURATE_CONSIGLIATE = {"lavori": 60, "traffico": 30, "scossa": 15}   # i tre tipi di classificatore.ETICHETTE
FORMATI_ORA = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M")


# ===================== 1. LE PROVE ETICHETTATE (prove_telai.csv) =====================

def ora_scritta(testo):
    """Un'ora scritta in prove_telai.csv -> datetime in UTC. Senza fuso: e' l'ora del computer. Con Z: UTC."""
    testo = testo.strip()
    if testo.endswith("Z") or "+" in testo[10:]:
        return ora_da_testo(testo)
    for formato in FORMATI_ORA:
        try:
            return datetime.strptime(testo, formato).astimezone().astimezone(timezone.utc)   # ora locale -> UTC
        except ValueError:
            continue
    raise ValueError(f"ora non capita: {testo!r} (scrivi per esempio 2026-11-10 16:10:00)")


def testo_locale(quando):
    return quando.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def leggi_prove(file=FILE_PROVE, edifici_validi=None):
    """prove_telai.csv -> lista di prove {riga, inizio, fine, edifici, etichetta, sessione}. Se qualche riga e' sbagliata
    le elenca tutte e si ferma: meglio correggere subito che addestrare su etichette sbagliate."""
    if not file.exists():
        raise SystemExit(f"Manca {file.name}: si crea con  esempi.py segna ...  durante le prove, oppure a mano.")
    prove, errori = [], []
    with open(file, encoding="utf-8-sig", newline="") as f:       # utf-8-sig: anche se Excel aggiunge il suo segno iniziale
        for n, r in enumerate(csv.DictReader(f, delimiter=";"), start=2):
            if not any((v or "").strip() for v in r.values()):
                continue                                          # riga vuota
            try:
                inizio, fine = ora_scritta(r.get("inizio") or ""), ora_scritta(r.get("fine") or "")
                etichetta = (r.get("etichetta") or "").strip().lower()
                edifici = {e.strip().upper() for e in (r.get("edifici") or "").replace(" ", ",").split(",") if e.strip()}
                if etichetta not in ETICHETTE:
                    raise ValueError(f"etichetta {etichetta!r} sconosciuta (ammesse: {', '.join(ETICHETTE)})")
                if not edifici:
                    raise ValueError("manca l'edificio (A, B oppure A,B)")
                if edifici_validi is not None and not edifici <= set(edifici_validi):
                    raise ValueError(f"edificio {', '.join(sorted(edifici - set(edifici_validi)))} non in impostazioni.ini")
                if fine <= inizio:
                    raise ValueError("la fine viene prima dell'inizio")
                if (fine - inizio).total_seconds() > 3 * 3600:
                    raise ValueError("finestra piu' lunga di 3 ore: e' giusta?")
            except ValueError as errore:
                errori.append(f"  riga {n}: {errore}")
                continue
            prove.append({"riga": n, "inizio": inizio, "fine": fine, "edifici": edifici, "etichetta": etichetta,
                          "sessione": (r.get("sessione") or "").strip() or testo_locale(inizio)[:10]})
    if errori:
        raise SystemExit(f"{file.name} ha righe da correggere:\n" + "\n".join(errori))
    return prove


def aggiungi_prova(file, inizio, fine, edifici, etichetta, sessione, note=""):
    nuovo = not file.exists()
    with open(file, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter=";")
        if nuovo:
            w.writerow(COLONNE_PROVE)
        w.writerow([testo_locale(inizio), testo_locale(fine), ",".join(sorted(edifici)), etichetta, sessione, note])


def durata_scelta(secondi, caso):
    """secondi: un numero, oppure (minimo, massimo) per una durata a caso a ogni ripetizione."""
    if isinstance(secondi, tuple):
        return round(caso.uniform(*secondi))
    return secondi


def leggi_secondi(testo):
    """ "60" -> 60.0;  "30-90" -> (30.0, 90.0)."""
    if "-" in testo:
        a, b = (float(x) for x in testo.split("-", 1))
        if not 0 < a <= b:
            raise ValueError(testo)
        return (a, b)
    return float(testo)


def segna(etichetta, edifici, secondi=None, ripetizioni=1, sessione=None, file=FILE_PROVE, orologio=adesso, dormi=time.sleep,
          caso=None, nota=""):
    """Durante le prove: VIA, si fa la vibrazione per "secondi" (o per una durata a caso tra due valori), STOP, e la riga
    finisce in prove_telai.csv. nota: una frase in piu' per la colonna note (firmware, chi fa la prova...), facoltativa."""
    etichetta = etichetta.lower()
    if etichetta not in ETICHETTE:
        raise SystemExit(f"Etichetta {etichetta!r} sconosciuta: ammesse {', '.join(ETICHETTE)}.")
    edifici = {e.strip().upper() for e in edifici.split(",") if e.strip()}
    secondi = secondi or DURATE_CONSIGLIATE[etichetta]
    caso = caso or random.Random()
    sessione = sessione or testo_locale(orologio())[:10]
    quanto = f"da {secondi[0]:.0f} a {secondi[1]:.0f}" if isinstance(secondi, tuple) else f"{secondi:.0f}"
    print(f"=== Prova {etichetta} su {','.join(sorted(edifici))}: {ripetizioni} volte, {quanto} s ciascuna, sessione {sessione} ===")
    for n in range(1, ripetizioni + 1):
        durata = durata_scelta(secondi, caso)
        for s in (3, 2, 1):
            print(f"  {n}/{ripetizioni}: pronti... {s}")
            dormi(1)
        inizio = orologio()
        print(f"  VIA! ({etichetta} per {durata:.0f} s, dalle {inizio.astimezone():%H:%M:%S})")
        dormi(durata)
        fine = orologio()
        # il separatore ";" dentro la nota spezzerebbe la riga del file: diventa una virgola
        nota_pulita = nota.replace(";", ",").strip()
        aggiungi_prova(file, inizio, fine, edifici, etichetta, sessione, f"segna {n}/{ripetizioni} {nota_pulita}".strip())
        print(f"  STOP. Scritta in {file.name}.")
        if n < ripetizioni:
            print(f"  Fermi tutti per {PAUSA_S} s: il nodo chiude l'evento dopo 30 s di calma.")
            dormi(PAUSA_S)
    print("Finito. Dopo le prove:  esempi.py raccogli")


# ===================== 2. GLI EVENTI NEL DATABASE =====================

def domanda_eventi(nodo, da, a, simulati=False):
    """L'SQL per i messaggi di evento di un nodo tra due ore (tabella misure, contratto C.2)."""
    campi = ", ".join(c for c in CAMPI)
    formato = "%Y-%m-%dT%H:%M:%SZ"
    return (f"SELECT time, tipo, seq, rinforzato, {campi} FROM misure WHERE nodo = '{nodo}' "
            f"AND simulato = '{'true' if simulati else 'false'}' "
            f"AND tipo IN ('inizio_evento', 'aggiornamento', 'fine_evento') "
            f"AND time >= '{da.strftime(formato)}' AND time <= '{a.strftime(formato)}' ORDER BY time")


def vero(x):
    """Un vero/falso del database (True) o di un file ("true")."""
    return x is True or str(x).lower() == "true"


def evento_vuoto(edificio, nodo, simulati):
    return {"edificio": edificio, "nodo": nodo, "aggiornamenti": 0, "rinforzato": False, "simulato": simulati,
            "inizio_msg": None, "fine_msg": None, "inizio": None}


def ricostruisci_eventi(righe, edificio, nodo, simulati=False):
    """Le righe di un nodo (in ordine di tempo) -> gli eventi completi. Il nodo manda sempre inizio, aggiornamenti, fine:
    se l'inizio si e' perso l'evento resta (con i numeri della prima finestra mancanti); se manca la fine, no."""
    eventi, corrente = [], None
    for r in righe:
        tipo = r.get("tipo")
        if tipo == "inizio_evento":
            corrente = evento_vuoto(edificio, nodo, simulati)    # un evento senza fine (fine persa) viene lasciato cadere
            corrente["inizio_msg"] = r
        elif tipo == "aggiornamento":
            if corrente is None:
                corrente = evento_vuoto(edificio, nodo, simulati)
            corrente["aggiornamenti"] += 1
            corrente["rinforzato"] = corrente["rinforzato"] or vero(r.get("rinforzato"))
        elif tipo == "fine_evento":
            e = corrente or evento_vuoto(edificio, nodo, simulati)
            durata = float(r.get("durata_s") or 0)
            # la fine arriva circa durata + 25 s dopo l'inizio (30 s di calma, meno la prima finestra): oltre, non e' lo stesso
            if e["inizio_msg"] is not None and (r["time"] - e["inizio_msg"]["time"]).total_seconds() > durata + 60:
                e = evento_vuoto(edificio, nodo, simulati)     # l'inizio era di un altro evento (troppo lontano)
            e["fine_msg"] = r
            # l'ora dell'evento: quella del messaggio di inizio (alla fine della prima finestra). Se si e' perso, si risale
            # dalla fine: arriva circa 30 s di calma dopo l'ultima finestra sopra soglia, e la durata parte 5 s prima dell'inizio
            e["inizio"] = (e["inizio_msg"]["time"] if e["inizio_msg"] else
                           r["time"] - timedelta(seconds=durata + 30 - 5))
            for m in (e["inizio_msg"], r):
                e["rinforzato"] = e["rinforzato"] or vero((m or {}).get("rinforzato"))
            eventi.append(e)
            corrente = None
    return eventi


def riga_esempio(e):
    """Un evento -> una riga di esempi.csv (senza etichetta: la mette etichetta())."""
    riga = {"evento": f"{e['edificio']}-{ora_testo(e['inizio'])}", "edificio": e["edificio"], "nodo": e["nodo"],
            "inizio": ora_testo(e["inizio"]), "durata_s": (e["fine_msg"] or {}).get("durata_s"),
            "aggiornamenti": e["aggiornamenti"], "rinforzato": str(bool(e["rinforzato"])).lower(),
            "simulato": str(bool(e["simulato"])).lower()}
    for prefisso, m in (("i_", e["inizio_msg"]), ("f_", e["fine_msg"])):
        for c in CAMPI:
            v = (m or {}).get(c)
            riga[prefisso + c] = "" if v is None else v
    return riga


def leggi_esempi_salvati(file=FILE_ESEMPI):
    if not file.exists():
        return {}
    with open(file, encoding="utf-8-sig", newline="") as f:
        return {r["evento"]: r for r in csv.DictReader(f, delimiter=";") if r.get("evento")}


# ===================== 3. METTERE INSIEME PROVE ED EVENTI =====================

def etichetta(esempi, prove):
    """Mette a ogni esempio l'etichetta della sua prova. Restituisce (etichettati, senza_prova, in_due_prove)."""
    pronti, senza, doppi = [], [], []
    for r in esempi:
        inizio = ora_da_testo(r["inizio"])
        margine = timedelta(seconds=MARGINE_S)
        trovate = [p for p in prove if r["edificio"] in p["edifici"] and p["inizio"] - margine <= inizio <= p["fine"] + margine]
        if not trovate:
            senza.append(r)
            continue
        if len({p["etichetta"] for p in trovate}) > 1:
            doppi.append(r)
            continue
        p = trovate[0]
        pronti.append(dict(r, etichetta=p["etichetta"], sessione=p["sessione"], prova=str(p["riga"])))
    # i gruppi: gli eventi di edifici diversi nella stessa prova entro INSIEME_S sono la stessa scossa. Nella validazione
    # devono stare dalla stessa parte, se no il modello "vede" la risposta (lo stesso colpo misurato su due telai).
    pronti.sort(key=lambda r: r["inizio"])
    for r in pronti:
        r["gruppo"] = r["evento"]
        for altro in pronti:
            if altro is r:
                break
            if (altro["prova"] == r["prova"] and altro["edificio"] != r["edificio"]
                    and abs((ora_da_testo(altro["inizio"]) - ora_da_testo(r["inizio"])).total_seconds()) <= INSIEME_S):
                r["gruppo"] = altro["gruppo"]
                break
    return pronti, senza, doppi


def scrivi_esempi(righe, file=FILE_ESEMPI):
    with open(file, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLONNE_ESEMPI, delimiter=";", extrasaction="ignore")
        w.writeheader()
        for r in sorted(righe, key=lambda r: (r["inizio"], r["edificio"])):
            w.writerow(r)


def raccogli(imp, simulati=False, file_prove=FILE_PROVE, file_esempi=FILE_ESEMPI, chiedi=chiedi_influxdb):
    """Dal database a esempi.csv. chiedi: la funzione che fa la domanda a InfluxDB (nelle prove se ne usa una finta)."""
    edifici = leggi_edifici(imp)
    prove = leggi_prove(file_prove, edifici)
    if not prove:
        raise SystemExit(f"{file_prove.name} non ha ancora nessuna prova.")
    print(f"=== Esempi: {len(prove)} prove in {file_prove.name}, misure {'del SIMULATORE (solo per provare)' if simulati else 'vere'} ===")
    salvati = leggi_esempi_salvati(file_esempi)
    da = min(p["inizio"] for p in prove) - timedelta(seconds=PRIMA_S)
    a = max(p["fine"] for p in prove) + timedelta(seconds=DOPO_S)
    dal_database = {}
    for ed, info in edifici.items():
        if not any(ed in p["edifici"] for p in prove):
            continue
        try:
            righe = chiedi(imp, domanda_eventi(info["nodo"], da, a, simulati))
        except Exception as errore:
            raise SystemExit(f"InfluxDB: domanda non riuscita ({type(errore).__name__}). Niente e' stato cambiato.") from None
        eventi = ricostruisci_eventi(righe, ed, info["nodo"], simulati)
        print(f"[{ed}] nel database: {len(eventi)} eventi completi tra {testo_locale(da)} e {testo_locale(a)}")
        for e in eventi:
            r = riga_esempio(e)
            dal_database[r["evento"]] = r
    tenuti = {k: v for k, v in salvati.items() if k not in dal_database}
    tutti = list(tenuti.values()) + list(dal_database.values())
    pronti, senza, doppi = etichetta(tutti, prove)
    if tenuti:
        print(f"Esempi gia' in {file_esempi.name} e non piu' (o non ancora) letti dal database: {len(tenuti)}, conservati.")
    if senza:
        persi = [r for r in senza if r["evento"] in salvati]
        print(f"Eventi fuori da ogni prova: {len(senza)}, non usati" +
              (f" (di cui {len(persi)} erano in {file_esempi.name}: la loro riga in {file_prove.name} non c'e' piu')." if persi else "."))
    if doppi:
        print(f"Eventi in due prove con etichette diverse: {len(doppi)}, non usati. Controlla le ore in {file_prove.name}:")
        for r in doppi[:10]:
            print(f"   {r['evento']}")
    scrivi_esempi(pronti, file_esempi)
    print(f"Scritti {len(pronti)} esempi in {file_esempi.name}.")
    mostra(pronti, prove)
    return pronti


def mostra(esempi, prove=None):
    """Quanti esempi per tipo, edificio e sessione; e le prove che non hanno dato nessun evento."""
    conta = Counter((r["etichetta"], r["edificio"]) for r in esempi)
    sessioni = Counter(r["sessione"] for r in esempi)
    print("Esempi per tipo:  " + ", ".join(f"{t} {sum(n for (e, _), n in conta.items() if e == t)}" for t in ETICHETTE))
    edifici = sorted({r["edificio"] for r in esempi})
    for ed in edifici:
        print(f"  edificio {ed}: " + ", ".join(f"{t} {conta[(t, ed)]}" for t in ETICHETTE if conta[(t, ed)]))
    print("Sessioni: " + (", ".join(f"{s} ({n})" for s, n in sorted(sessioni.items())) or "nessuna"))
    rinforzati = sum(1 for r in esempi if r.get("rinforzato") == "true")
    if rinforzati:
        print(f"ATTENZIONE: {rinforzati} esempi in sorveglianza rinforzata (soglia del nodo piu' bassa): meglio rifarli in modo normale.")
    pochi = [t for t in ETICHETTE if 0 < sum(n for (e, _), n in conta.items() if e == t) < 20]
    if pochi:
        print(f"Da completare (meno di 20 esempi): {', '.join(pochi)}.")
    if len(sessioni) < 2 and esempi:
        print("Una sola sessione di prove: fatene almeno una seconda, un altro giorno.")
    if prove:
        vuote = [p for p in prove if not any(r["prova"] == str(p["riga"]) for r in esempi)]
        if vuote:
            print(f"Prove senza nessun evento: {len(vuote)} (vibrazione sotto la soglia del nodo, nodo spento, ore sbagliate?)")
            for p in vuote[:10]:
                print(f"   riga {p['riga']}: {p['etichetta']} {','.join(sorted(p['edifici']))} alle {p['inizio'].astimezone():%d/%m %H:%M:%S}")


def main():
    comando = sys.argv[1] if len(sys.argv) > 1 else ""
    argomenti = sys.argv[2:]
    if comando == "segna" and len(argomenti) >= 2:
        try:
            secondi = leggi_secondi(argomenti[2]) if len(argomenti) > 2 else None
            ripetizioni = int(argomenti[3]) if len(argomenti) > 3 else 1
        except ValueError:
            raise SystemExit("Secondi e ripetizioni vanno scritti come numeri, per esempio:  esempi.py segna lavori A 60 10") from None
        try:
            segna(argomenti[0], argomenti[1], secondi, ripetizioni, argomenti[4] if len(argomenti) > 4 else None,
                  nota=" ".join(argomenti[5:]))   # tutto quello che segue la sessione e' la nota
        except KeyboardInterrupt:
            print("\nInterrotto: la ripetizione in corso non e' stata scritta.")
    elif comando == "raccogli":
        raccogli(leggi_impostazioni(), simulati="simulati" in argomenti)
    elif comando == "mostra":
        esempi = list(leggi_esempi_salvati().values())
        mostra(esempi)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
