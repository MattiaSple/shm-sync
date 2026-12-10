"""SHM-Sync - i collegamenti comuni a tutti i programmi Python.

Qui ci sono le cose che servono a tutti:
  1. leggere impostazioni.ini (password e chiavi stanno solo li', mai nel codice);
  2. collegarsi al broker EMQX nel cloud, cifrato come il gateway (porta 8883);
  3. fare una domanda in SQL al database InfluxDB, con la chiave di sola lettura;
  4. leggere e scrivere le ore nel formato dei messaggi ("2026-11-02T10:00:04.1Z", sempre in UTC).
Le librerie paho-mqtt e influxdb3-python si caricano solo quando servono: cosi' i calcoli
dei gemelli si possono provare anche su un computer dove non sono ancora installate.
"""
import configparser
import os
import ssl
from datetime import datetime, timezone
from pathlib import Path

CARTELLA = Path(__file__).parent
FILE_IMPOSTAZIONI = CARTELLA / "impostazioni.ini"


# ===================== LE IMPOSTAZIONI =====================

def leggi_impostazioni():
    """Legge impostazioni.ini; se manca o non e' compilato, spiega cosa fare e si ferma."""
    if not FILE_IMPOSTAZIONI.exists():
        raise SystemExit("Manca impostazioni.ini: copia impostazioni_esempio.ini con questo nome "
                         "e scrivi i valori veri.")
    imp = configparser.ConfigParser()
    imp.read(FILE_IMPOSTAZIONI, encoding="utf-8")
    for sezione, chiave in [("emqx", "password"), ("influxdb", "chiave_lettura")]:
        if imp.get(sezione, chiave, fallback="la-").startswith("la-"):
            raise SystemExit(f"In impostazioni.ini manca ancora il valore vero di [{sezione}] {chiave}.")
    return imp


def leggi_edifici(imp):
    """Le sezioni [edificio A], [edificio B]... diventano {"A": {...}, "B": {...}}."""
    edifici = {}
    for sezione in imp.sections():
        if not sezione.startswith("edificio "):
            continue
        nome = sezione.split(" ", 1)[1].strip()
        s = imp[sezione]
        edifici[nome] = {
            "nodo": s.getint("nodo"),
            "nome": s.get("nome", nome),
            "lat": s.getfloat("lat"),
            "lon": s.getfloat("lon"),
            "sensore_temperatura": s.get("sensore_temperatura", ""),
        }
    if not edifici:
        raise SystemExit("In impostazioni.ini non c'e' nessuna sezione [edificio ...].")
    return edifici


# ===================== LE ORE =====================

def adesso():
    return datetime.now(timezone.utc)


def ora_testo(quando=None):
    """datetime -> "2026-11-02T10:00:05Z" (UTC, al secondo). Senza argomento: adesso."""
    return (quando or adesso()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ora_da_testo(testo):
    """"2026-11-02T10:00:04.1Z" -> datetime in UTC; None se il testo manca."""
    if not testo:
        return None
    return datetime.fromisoformat(testo.replace("Z", "+00:00")).astimezone(timezone.utc)


# ===================== IL BROKER EMQX =====================

def nuovo_client_mqtt(imp, nome_programma, testamento=None):
    """Prepara il collegamento a EMQX (non lo apre ancora).
    testamento = (argomento, testo): il broker lo pubblica al posto nostro se il programma sparisce di colpo.
    Restituisce (client, indirizzo, porta)."""
    import paho.mqtt.client as mqtt           # libreria paho-mqtt (requirements.txt)

    e = imp["emqx"]
    # un nome diverso per ogni programma acceso: due client con lo stesso nome si butterebbero fuori a vicenda
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"shm-{nome_programma}-{os.getpid()}")
    client.username_pw_set(e.get("utente"), e.get("password"))
    client.tls_set(cert_reqs=ssl.CERT_REQUIRED)  # cifrato, con il certificato del broker controllato
    if testamento:
        client.will_set(testamento[0], testamento[1], qos=1, retain=True)
    client.reconnect_delay_set(min_delay=1, max_delay=30)   # se cade la rete riprova da solo, sempre piu' di rado
    return client, e.get("indirizzo"), e.getint("porta", fallback=8883)


# ===================== IL DATABASE INFLUXDB =====================

def chiedi_influxdb(imp, sql):
    """Una domanda in SQL al database (bucket shm). Restituisce una lista di righe,
    ogni riga e' un dizionario {colonna: valore}. Le ore arrivano come datetime in UTC."""
    from influxdb_client_3 import InfluxDBClient3   # libreria influxdb3-python (requirements.txt)

    i = imp["influxdb"]
    db = InfluxDBClient3(host=i.get("indirizzo"), token=i.get("chiave_lettura"), database=i.get("database", "shm"))
    try:
        righe = db.query(sql, language="sql").to_pylist()
    finally:
        db.close()
    for riga in righe:
        for chiave, valore in riga.items():
            if isinstance(valore, datetime):
                if hasattr(valore, "to_pydatetime"):    # la libreria da' ore di pandas: le rendiamo ore normali di Python
                    valore = valore.to_pydatetime(warn=False)
                # se manca il fuso: InfluxDB da' le ore in UTC
                riga[chiave] = valore.replace(tzinfo=timezone.utc) if valore.tzinfo is None else valore
    return righe
