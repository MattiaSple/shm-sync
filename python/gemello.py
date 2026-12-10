"""SHM-Sync - Il "cervello": il gemello digitale di ogni edificio (formato del gemello: contratto F di INTERFACCE.md).

Cosa fa:
  1. si collega al broker EMQX (utente shm-python) e ascolta le misure dei nodi, gli esiti dei comandi
     e lo stato del gateway;
  2. per ogni edificio tiene un "gemello": un dizionario con chi e', com'e' adesso, il collegamento,
     la salute, l'ultimo evento e l'ultimo comando;
  3. a ogni novita' lo ripubblica su shm/gemelli/<edificio>, CONSERVATO dal broker (retained):
     chiunque si colleghi dopo lo riceve subito. Il gemello vive nel cloud, questo programma e' solo il "cervello";
  4. all'avvio riprende i gemelli conservati nel broker, cosi' non ripartono da zero;
  5. ogni 10 minuti chiede al database InfluxDB i messaggi persi nelle ultime 24 ore;
  6. lascia un testamento su shm/analisi/stato: se il programma si ferma, il broker lo dice a tutti;
  7. a ogni novita' da' il voto alla SALUTE dell'edificio, confrontandolo con la sua fotografia da sano
     (normalita.py): il voto parla solo del danno (frequenza, inclinazione) e cambia solo dopo 3 misure di fila;
     se il voto cambia lo scrive. I PROBLEMI TECNICI (nodo muto, sensore in errore, troppi messaggi persi, gateway
     spento) hanno un messaggio loro, "Problema tecnico": non sono un danno, ma qualcuno deve andare a vedere;
  8. confronta gli eventi degli edifici e, se sono comuni, chiede all'INGV se c'e' stato un terremoto (confronto.py);
  9. manda la storia di gemelli ed eventi su shm/analisi/registra: la scrive nel database la regola 5 di EMQX;
 10. avvisa su Telegram e risponde ai comandi del bot (avvisi.py);
 11. conserva nel gemello anche cio' che il voto deve ricordare (parte "memoria"): dopo un riavvio i "3 di fila", i colori
     di frequenza e inclinazione e l'ultima cosa comunicata non si perdono, e nessun avviso viene ripetuto;
 12. le spiegazioni nei messaggi sono frasi fisse, scritte da noi in avvisi.py (niente intelligenza artificiale generativa);
 13. a fine evento dice che tipo di vibrazione era (lavori, traffico, scossa) e con quanta sicurezza (classificatore.py):
     una volta sola per evento. Senza classificatore.joblib il tipo resta vuoto e tutto il resto funziona;
 14. RINFORZO AUTOMATICO (rinforzo.py): se una misura mostra la frequenza calata, o se una vibrazione comune a piu'
     edifici e' finita, manda da solo il comando "rinforzato" e alla fine da' il verdetto. L'ingegnere puo'
     mandare i comandi da Telegram (/rinforza A 10, /normale A, /misura A, /riparato A).
     Per una vibrazione comune Telegram parla SOLO se l'INGV conferma un terremoto o il verdetto trova un segno di danno:
     camion, traffico, lavori, "non riconosciuto" restano nel database (una vibrazione da sola non e' un problema).
     Per un possibile danno in frequenza il rinforzo parte IN SILENZIO (niente "attenzione" mentre si misura): il verdetto
     va su Telegram solo se il voto e' in attenzione ("ATTENZIONE ... confermata"). L'ALLARME invece parte subito, sempre,
     e il verdetto non lo ripete. L'inclinazione non ha rinforzo: e' una misura "ferma", bastano i 3 di fila.

 15. RILEVATORE DI ANOMALIE (anomalie.py, la seconda AI): ogni [anomalie] ogni_min minuti, in un filo a parte, impara dallo
     storico com'e' di solito ogni edificio; a ogni "sto bene" dice se la misura e' normale o strana e lo scrive nel gemello
     (parte "anomalia") e nella tabella anomalie; dopo un terremoto confermato confronta prima e dopo (parte "dopo_terremoto").
     Si vede con /anomalie. NON cambia il voto. Da solo manda solo una SEGNALAZIONE su Telegram (mai un allarme), con 3 regole
     di anomalie.prossimo_avviso: [anomalie] di_fila misure strane di fila, al massimo una ogni pausa_avvisi_min minuti
     per edificio, e "tornato normale" alla fine. Senza anomalie.joblib tutto il resto funziona.

Uso: dal Prompt dei comandi, nella cartella python di SHM-Sync:   .venv\\Scripts\\python gemello.py   (Ctrl+C per fermarlo).
"""
import json
import threading
import time
from collections import deque
from datetime import timedelta

from anomalie import Rilevatore, cambiato_dopo, prima_e_dopo, prossimo_avviso, riga_anomalia
from anomalie import impara as impara_anomalie
from anomalie import leggi_numeri as leggi_anomalie
from avvisi import (FiltroVoto, Telegram, bello, leggi_token, testo_anomalie, testo_comune, testo_gateway, testo_gemello,
                    testo_segnalazione, testo_edifici, testo_nuova_normalita, testo_riparato_conferma, testo_stato, testo_taratura_inizio,
                    testo_tecnico, testo_ultimi, testo_voto)
from classificatore import (DURATA_FINESTRA_S, FINESTRE_DI_CALMA, Classificatore, misura_piatta,
                            riga_classificazione)
from collegamenti import (adesso, chiedi_influxdb, leggi_edifici, leggi_impostazioni, nuovo_client_mqtt,
                          ora_da_testo, ora_testo)
from confronto import (Confronto, chiedi_ingv, edifici_gruppo, inizio_gruppo, leggi_confronto, riga_evento, risposta_di_prova, scarto_gruppo,
                       testo_ingv, testo_per_riga)
import normalita
import schermo
from normalita import FILE_NORMALITA, Salute, carica_fotografia, filtro_dati, leggi_soglie
from rinforzo import (NOMI_COMANDO, Rinforzi, argomento_comandi, aspetta_il_verdetto, e_virtuale, leggi_richiesta,
                      leggi_rinforzo, terremoto, testo_esito, testo_inizio_scossa, testo_verdetto, verdetto_da_mandare)

ARGOMENTO_STATO = "shm/analisi/stato"
ARGOMENTO_REGISTRA = "shm/analisi/registra"   # qui passa cio' che va nel database: la regola 5 di EMQX lo scrive cosi' com'e'
CONTROLLO_OGNI_S = 10              # ogni quanto si controlla se un nodo e' diventato muto
STATISTICHE_OGNI_S = 600           # ogni quanto si chiedono a InfluxDB i messaggi persi (24 ore)
PERIODI_DI_SILENZIO = 2.5          # nodo muto se tace per piu' di 2,5 periodi
STORIA_ALMENO_OGNI_S = 600         # la riga "gemelli" si scrive quando cambia qualcosa, e comunque ogni 10 minuti
NOMI_AVVISO = {"segnala": "Segnalazione", "ancora": "promemoria \"Ancora insolito\"", "normale": "\"Tornato normale\""}


def riassunto_foto(foto, n, da):
    """La nuova fotografia da sano in una riga, per lo schermo:
    "10 misure dalle 10:56 · inclinazione -1,65° / 0,42° · vibrazione 0,028 · frequenza non giudicata"."""
    def valore(chiave, cifre):
        v = (foto.get(chiave) or {}).get("normale")
        return "--" if v is None else f"{v:.{cifre}f}".replace(".", ",")
    f = foto.get("freq") or {}
    freq = f"frequenza {valore('freq', 2)} Hz" if f.get("affidabile", True) and f.get("normale") is not None else "frequenza non giudicata"
    return (f"{n} misure dalle {da.astimezone():%H:%M} · inclinazione {valore('roll', 2)}° / {valore('pitch', 2)}° · "
            f"vibrazione {valore('rms_fondo', 3)} · {freq}")


def data_ora(testo):
    """"2026-11-30T09:51:56Z" -> "30/11 10:51" (ora italiana), per lo schermo."""
    quando = ora_da_testo(testo)
    return f"{quando.astimezone():%d/%m %H:%M}" if quando else str(testo)


class Gemello:
    """Il gemello digitale di un edificio. self.dati e' esattamente il JSON del contratto F."""

    def __init__(self, edificio, info, quali_dati, soglie, classificatore=None, rilevatore=None, numeri_avvisi=None):
        self.edificio = edificio
        self.nodo = info["nodo"]
        self.virtuale = e_virtuale(info)              # l'edificio virtuale non passa dal gateway (rinforzo.py)
        self.soglie = soglie
        self.salute = Salute(soglie)                  # il voto alla salute (normalita.py)
        self.errori_sensore = deque(maxlen=soglie["di_fila"])   # gli ultimi messaggi: il sensore era in errore? (3 di fila)
        self.cambio_salute = None                     # (vecchio, nuovo) se il voto e' appena cambiato
        self.classificatore = classificatore          # il tipo di vibrazione (classificatore.py); None = non c'e'
        self.rilevatore = rilevatore                  # il rilevatore di anomalie (anomalie.py); None = non c'e'
        self.giudizi = deque()                        # (ora, strana) dei giudizi dell'ultima ora: per contare le strane
        self.nuova_anomalia = None                    # (ora, giudizio) appena calcolato, da scrivere nel database
        self.strane_prima = 0                         # le misure strane di fila prima di quest'ultima (solo per lo schermo)
        self.numeri_avvisi = numeri_avvisi            # [anomalie] di impostazioni.ini; None = il rilevatore non avvisa mai da solo
        self.nuovo_avviso = None                      # "segnala", "ancora" o "normale": da mandare su Telegram
        self.misura_inizio = None                     # il messaggio di inizio dell'evento in corso: serve al classificatore
        self.nuova_classificazione = None             # il risultato appena calcolato, da scrivere nel database
        self.ultima_storia = None                     # (riga, quando) dell'ultima riga "gemelli" mandata al database
        self.avviato = adesso()                       # all'avvio il silenzio si conta da qui: prima il programma non ascoltava
        self.dati = {
            "v": 1,
            "edificio": edificio,
            "nome": info["nome"],
            "nodo": info["nodo"],
            "posizione": {"lat": info["lat"], "lon": info["lon"]},
            "sensore_temperatura": info["sensore_temperatura"],
            "dati": quali_dati,                       # "simulati", "veri" o "misti"
            "aggiornato": None,
            "collegamento": {"nodo_online": False, "ultimo_messaggio": None, "rssi_dbm": None,
                             "persi_24h": None, "sensore_ok": None, "gateway_online": None},
            "adesso": {"rms": None, "picco": None, "freq": None, "temp": None, "roll": None, "pitch": None,
                       "modo": "normale", "evento_in_corso": False},
            "salute": {"stato": "sconosciuto", "freq_normale": None, "scostamento_freq_pct": None,
                       "variazione_incl_gradi": None, "livelli": None, "fotografia": None,
                       "motivo": "manca la fotografia da sano: lancia  normalita.py impara"},
            "ultimo_evento": None,
            "ultimo_comando": None,
            "anomalia": None,                         # l'ultimo giudizio del rilevatore di anomalie (anomalie.py)
            "dopo_terremoto": None,                   # il confronto prima/dopo l'ultimo terremoto confermato
            "memoria": {"fotografia": None, "scost_freq": [], "spost_incl": [], "livelli": None,
                        "voto_comunicato": None, "nodo_comunicato": None, "taratura_da": None,
                        "segnalazione": {}},          # il conto delle misure strane di fila (anomalie.prossimo_avviso)
        }

    # ---------- all'avvio: riprendere il gemello conservato nel broker ----------
    def riprendi(self, vecchio):
        """Copia dal gemello conservato le parti che cambiano nel tempo. Chi e' l'edificio (nome,
        posizione, sensore) resta quello di impostazioni.ini. Vero se lo ha ripreso."""
        if vecchio.get("v") != 1 or vecchio.get("dati") != self.dati["dati"]:
            return False                              # formato diverso, o dati simulati al posto di veri
        for parte in ("collegamento", "adesso", "salute"):
            if isinstance(vecchio.get(parte), dict):
                self.dati[parte].update({k: v for k, v in vecchio[parte].items() if k in self.dati[parte]})
        for parte in ("ultimo_evento", "ultimo_comando", "aggiornato", "anomalia", "dopo_terremoto"):
            self.dati[parte] = vecchio.get(parte)        # un gemello di un programma piu' vecchio non ha le ultime due: None
        if isinstance(self.dati["ultimo_evento"], dict):          # un gemello vecchio puo' avere questo campo, non piu' usato
            self.dati["ultimo_evento"].pop("tipo_provvisorio", None)
        memoria = vecchio.get("memoria") or {}
        self.dati["memoria"].update({k: v for k, v in memoria.items() if k in self.dati["memoria"]})
        # un gemello conservato da un programma piu' vecchio non ha la memoria: si ricava da com'era
        self.dati["memoria"]["voto_comunicato"] = memoria.get("voto_comunicato") or self.dati["salute"]["stato"]
        c = self.dati["collegamento"]
        com_era = None if not c["ultimo_messaggio"] else "ok" if c["nodo_online"] else "muto"   # senza misure non si sa
        nodo = memoria.get("nodo_comunicato") or com_era
        self.dati["memoria"]["nodo_comunicato"] = "ok" if nodo == "acceso" else nodo   # fino al 02/12 si scriveva "acceso"
        self.salute.riprendi(self.dati["memoria"], self.dati["salute"])
        return True

    # ---------- una misura del nodo (contratto B) ----------
    def da_misura(self, m):
        stato = m.get("stato", {})
        c = self.dati["collegamento"]
        c["nodo_online"] = True
        c["ultimo_messaggio"] = m.get("ts_ricezione")
        c["rssi_dbm"] = m.get("rssi_dbm")
        # il sensore cambia stato solo dopo 3 messaggi di fila uguali (la regola dei 3 di fila, come il voto)
        errore = bool(stato.get("errore_sensore", False))
        self.errori_sensore.append(errore)
        if c["sensore_ok"] is None or (len(self.errori_sensore) == self.errori_sensore.maxlen
                                       and all(e == errore for e in self.errori_sensore)):
            c["sensore_ok"] = not errore

        a = self.dati["adesso"]
        for campo in ("rms", "picco", "roll", "pitch"):
            a[campo] = m.get(campo)
        # frequenza e temperatura: si tiene l'ultimo valore VALIDO (null = non affidabile in questo messaggio)
        if m.get("freq") is not None:
            a["freq"] = m["freq"]
        if m.get("temp") is not None:
            a["temp"] = m["temp"]
        a["modo"] = "rinforzato" if stato.get("rinforzato") else "normale"
        a["evento_in_corso"] = bool(stato.get("evento_in_corso"))
        self.salute.da_misura(m, a["temp"])          # frequenza e inclinazione: per il voto alla salute

        tipo = m.get("tipo")
        if tipo == "periodico":
            self.giudica_anomalia(m)                 # il rilevatore guarda solo i "sto bene" (l'edificio a riposo)
        if tipo == "inizio_evento":
            self.dati["ultimo_evento"] = {"inizio": m.get("ts_evento"), "durata_s": None, "tipo": None,
                                          "sicurezza": None, "altri_edifici": [], "ingv": None}
            self.misura_inizio = misura_piatta(m)                # si tiene da parte: il tipo si decide alla fine
        elif tipo == "fine_evento":
            e = self.dati["ultimo_evento"]
            inizio = self.misura_inizio
            if e is None or e.get("durata_s") is not None:
                # l'inizio si e' perso (o il programma e' partito a evento in corso): lo ricaviamo dalla fine.
                # Il fine_evento parte dopo 6 finestre di calma (30,72 s) dall'ultima finestra sopra soglia; la durata va
                # dall'inizio della prima finestra sopra soglia all'ultima; l'inizio_evento porta l'ora della FINE della
                # prima finestra (+5,12 s). Quindi: inizio_evento = fine - durata - 30,72 + 5,12 (come esempi.py).
                # Togliendo solo la durata, l'inizio verrebbe circa 26 s troppo tardi e una scossa comune con
                # l'inizio perso per radio sembrerebbe "locale" (e' successo in una prova vera sui banchi).
                fine = ora_da_testo(m.get("ts_evento"))
                indietro = (m.get("durata_s") or 0) + FINESTRE_DI_CALMA * DURATA_FINESTRA_S - DURATA_FINESTRA_S
                inizio_ora = ora_testo(fine - timedelta(seconds=indietro)) if fine else None
                e = {"inizio": inizio_ora, "durata_s": None, "tipo": None, "sicurezza": None,
                     "altri_edifici": [], "ingv": None}
                self.dati["ultimo_evento"] = e
                inizio = None                                    # il messaggio di inizio non era di questo evento
            elif inizio is not None:
                # se fine e inizio sono troppo lontani, la fine di quell'evento e l'inizio di questo si sono persi
                da, a = ora_da_testo(e.get("inizio")), ora_da_testo(m.get("ts_evento"))
                if da and a and (a - da).total_seconds() > (m.get("durata_s") or 0) + 60:
                    inizio = None
            e["durata_s"] = m.get("durata_s")
            self.classifica(inizio, misura_piatta(m))            # l'evento intero: il tipo (una volta sola)
            self.misura_inizio = None
        self.segna_aggiornato()

    # ---------- il tipo di vibrazione dell'ultimo evento (classificatore.py) ----------
    def classifica(self, inizio, fine):
        """A fine evento chiede al classificatore il tipo di vibrazione e lo scrive nell'ultimo evento.
        Non si ferma mai per colpa sua."""
        if self.classificatore is None:
            return
        try:
            r = self.classificatore.classifica(inizio, fine)
        except Exception as errore:                              # un modello strano non deve fermare il gemello
            schermo.problema(f"classificatore: non riuscito ({type(errore).__name__})", self.edificio)
            return
        e = self.dati["ultimo_evento"]
        if r is None or e is None:
            return
        e.update(tipo=r["tipo"], sicurezza=r["sicurezza"])
        self.nuova_classificazione = r

    # ---------- il rilevatore di anomalie (anomalie.py): un "sto bene" e' normale o strano? ----------
    def giudica_anomalia(self, m):
        """Chiede il giudizio al rilevatore e lo scrive nel gemello, con quante misure strane nell'ultima ora.
        Non cambia il voto. Decide anche se serve una segnalazione (anomalie.prossimo_avviso). Non si ferma mai per colpa sua."""
        if self.rilevatore is None:
            return
        try:
            r = self.rilevatore.giudica(self.edificio, m)
        except Exception as errore:                              # un modello strano non deve fermare il gemello
            schermo.problema(f"rilevatore di anomalie: non riuscito ({type(errore).__name__})", self.edificio)
            return
        if r is None:
            self.dati["anomalia"] = {"pronto": False, "perche": self.rilevatore.perche_non_pronto(self.edificio)}
            return
        quando = ora_da_testo(m.get("ts_evento")) or adesso()
        self.giudizi.append((quando, r["strana"]))
        while self.giudizi and (quando - self.giudizi[0][0]).total_seconds() > 3600:
            self.giudizi.popleft()                               # si contano solo quelli dell'ultima ora
        self.dati["anomalia"] = {"pronto": True, **r, "ora": m.get("ts_evento"),
                                 "strane_ultima_ora": sum(1 for _, s in self.giudizi if s),
                                 "misure_ultima_ora": len(self.giudizi)}
        self.nuova_anomalia = (quando, r)
        self.strane_prima = self.dati["memoria"]["segnalazione"].get("strane_di_fila", 0)   # per lo schermo: "1 di 3"
        if self.numeri_avvisi:                                   # le 3 regole: di fila, pausa, "tornato normale"
            self.nuovo_avviso = prossimo_avviso(self.dati["memoria"]["segnalazione"], r["strana"], quando, self.numeri_avvisi)

    # ---------- l'esito di un comando (contratto D) ----------
    def da_esito(self, e):
        self.dati["ultimo_comando"] = {"cmd": e.get("cmd"), "minuti": e.get("minuti"), "esito": e.get("esito"),
                                       "id": e.get("id"), "ora": e.get("ora")}
        self.segna_aggiornato()

    # ---------- lo stato del gateway (contratto B.4 e testamento) ----------
    def da_gateway(self, online):
        if self.dati["collegamento"]["gateway_online"] == online:
            return False
        self.dati["collegamento"]["gateway_online"] = online
        self.segna_aggiornato()
        return True

    # ---------- i messaggi persi nelle ultime 24 ore (da InfluxDB) ----------
    def da_statistiche(self, persi):
        self.dati["collegamento"]["persi_24h"] = persi
        self.segna_aggiornato()

    # ---------- il nodo tace da troppo? ----------
    def controlla_silenzio(self, periodico_s, ora=None):
        """Segna il nodo come muto se l'ultimo messaggio e' troppo vecchio. Vero se e' cambiato qualcosa.
        Il silenzio si conta dall'ultimo messaggio, ma non da prima dell'avvio del programma: appena acceso, il gemello
        ripreso dal broker ha un ultimo messaggio vecchio (a programma spento nessuno ascoltava) e il nodo sembrerebbe
        muto per qualche secondo, fino al suo prossimo messaggio. Cosi' gli si lasciano i suoi 2,5 periodi."""
        c = self.dati["collegamento"]
        ultimo = ora_da_testo(c["ultimo_messaggio"])
        if ultimo is not None:
            ultimo = max(ultimo, self.avviato)
        muto = ultimo is None or ((ora or adesso()) - ultimo).total_seconds() > PERIODI_DI_SILENZIO * periodico_s
        if c["nodo_online"] and muto:
            c["nodo_online"] = False
            self.segna_aggiornato()
            return True
        return False

    def problemi_tecnici(self):
        """I problemi tecnici del nodo, come li dice Telegram (avvisi.testo_tecnico): "ok", oppure i problemi uniti da "+"
        ("muto", "sensore", "persi", "sensore+persi"). None se il nodo non ha ancora mandato niente.
        Il gateway spento ha un messaggio suo, uno solo per tutti (gemello.py, shm/gateway/stato)."""
        c = self.dati["collegamento"]
        if not c["ultimo_messaggio"]:
            return None
        if not c["nodo_online"]:
            return "muto"                             # se tace, il resto (sensore, radio) non si sa
        problemi = []
        if c["sensore_ok"] is False:
            problemi.append("sensore")
        if c["persi_24h"] is not None and c["persi_24h"] >= self.soglie["persi_attenzione"]:
            problemi.append("persi")
        return "+".join(problemi) or "ok"

    def gateway_spento(self):
        """Vero se il gateway e' spento e questo edificio passa da li' (quello virtuale no)."""
        return self.dati["collegamento"]["gateway_online"] is False and not self.virtuale

    def segna_aggiornato(self):
        """Dopo ogni novita': ora dell'aggiornamento e nuovo voto alla salute (normalita.py)."""
        self.dati["aggiornato"] = ora_testo()
        vecchio = self.dati["salute"]["stato"]
        self.dati["salute"] = self.salute.calcola(self.dati)
        self.dati["memoria"].update(self.salute.ricordi())
        if self.dati["salute"]["stato"] != vecchio:
            self.cambio_salute = (vecchio, self.dati["salute"]["stato"])

    def json(self):
        return json.dumps(self.dati, ensure_ascii=False)

    def riga_storia(self):
        """La riga della tabella "gemelli" (contratto C): senza ora, vale quella di arrivo al database."""
        d, c, a = self.dati, self.dati["collegamento"], self.dati["adesso"]
        return (f"gemelli,edificio={d['edificio']},dati={d['dati']} salute={testo_per_riga(d['salute']['stato'])},"
                f"nodo_online={str(bool(c['nodo_online'])).lower()},modo={testo_per_riga(a['modo'])},"
                f"evento_in_corso={str(bool(a['evento_in_corso'])).lower()}")

    def storia_da_scrivere(self, ora_s=None):
        """La riga "gemelli" da mandare al database, oppure None se non serve.
        Prima si scriveva a ogni novita' (circa ogni misura), ma il cruscotto legge solo l'ultima riga:
        ora si scrive solo se salute, nodo acceso, modo o evento in corso sono cambiati, e comunque
        ogni STORIA_ALMENO_OGNI_S secondi, cosi' "Aggiornato" nel cruscotto dice ancora se gemello.py e' acceso."""
        ora_s = time.monotonic() if ora_s is None else ora_s
        riga = self.riga_storia()
        if self.ultima_storia is not None:
            vecchia, quando = self.ultima_storia
            if riga == vecchia and ora_s - quando < STORIA_ALMENO_OGNI_S:
                return None                          # niente di nuovo: il database ha gia' questa riga
        self.ultima_storia = (riga, ora_s)
        return riga

    def segna_confronto(self, inizio_testo, altri=None, ingv=None):
        """Scrive nell'ultimo evento (se e' ancora quello) gli altri edifici e la risposta dell'INGV. Vero se l'ha fatto."""
        e = self.dati["ultimo_evento"]
        if e is None or e.get("inizio") != inizio_testo:
            return False                              # nel frattempo e' iniziato un altro evento
        if altri is not None:
            e["altri_edifici"] = altri
        if ingv is not None:
            e["ingv"] = ingv
        self.segna_aggiornato()
        return True

    def riga(self):
        """Una riga leggibile per il Prompt dei comandi."""
        a, c, s = self.dati["adesso"], self.dati["collegamento"], self.dati["salute"]
        def num(x, cifre):
            return "--" if x is None else f"{x:.{cifre}f}"
        return (f"[{self.edificio}] rms {num(a['rms'], 3)}  freq {num(a['freq'], 2)} Hz  temp {num(a['temp'], 1)} C  "
                f"| {a['modo']}{'  EVENTO' if a['evento_in_corso'] else ''} | nodo {'acceso' if c['nodo_online'] else 'MUTO'}"
                f" | salute {s['stato']}")


def main():
    schermo.attiva()                                       # colori e simboli nella finestra (schermo.py)
    imp = leggi_impostazioni()
    edifici = leggi_edifici(imp)
    quali = imp.get("dati", "quali", fallback="simulati").strip()
    periodico_s = imp.getint("dati", "periodico_s", fallback=30)
    if quali not in ("simulati", "veri", "misti"):
        raise SystemExit(f"impostazioni.ini: [dati] quali = {quali!r}, deve essere simulati, veri o misti")
    vuole_simulati = quali == "simulati"
    soglie = leggi_soglie(imp)
    confronto = Confronto(leggi_confronto(imp))   # il confronto tra edifici (confronto.py)
    classificatore = Classificatore.da_impostazioni(imp)   # il tipo di vibrazione (classificatore.py)
    rilevatore = Rilevatore()                              # il rilevatore di anomalie (anomalie.py): la seconda AI
    rilevatore.aggiorna()
    numeri_anomalie = leggi_anomalie(imp)
    terremoti_da_confrontare = []                          # terremoti confermati in attesa del confronto prima/dopo
    imparando = threading.Event()                          # acceso mentre il rilevatore sta imparando (in disparte)
    rinforzi = Rinforzi(leggi_rinforzo(imp), soglie, periodico_s)   # il rinforzo automatico (rinforzo.py)

    gemelli = {ed: Gemello(ed, info, quali, soglie, classificatore, rilevatore, numeri_anomalie) for ed, info in edifici.items()}
    per_nodo = {g.nodo: g for g in gemelli.values()}
    ripresi = set()                      # gemelli gia' ripresi dal broker (o gia' aggiornati da una misura)
    blocco = threading.Lock()            # i messaggi arrivano in un altro "filo" del programma: uno alla volta

    client, indirizzo, porta = nuovo_client_mqtt(imp, "gemello", (ARGOMENTO_STATO, json.dumps({"online": False})))

    # ---------- lo schermo (schermo.py): la lista di controllo all'avvio, poi le colonne ----------
    avvio = {"broker": False, "ripresi": [], "finito": False}

    def fine_avvio():
        """Alla fine dell'avvio: una riga sola per i gemelli ripresi dal broker, poi i titoli delle colonne (una volta sola)."""
        if avvio["finito"]:
            return
        avvio["finito"] = True
        if avvio["ripresi"]:
            schermo.avvio("Ripresi", True, f"{', '.join(sorted(avvio['ripresi']))} dal broker (com'erano prima)")
        schermo.intestazione()

    def mostra_classificatore(all_avvio):
        if classificatore.modello is None:
            testo = classificatore.descrizione().removeprefix("Classificatore: ")
        else:
            m = classificatore.modello
            testo = f"Random Forest, {m['esempi']} esempi · tipi: {', '.join(m['etichette'])}"
        if all_avvio:
            schermo.avvio("Classificatore", classificatore.modello is not None, testo, schermo.VIOLA)
        else:
            schermo.servizio(f"Classificatore aggiornato: {testo}")

    def mostra_rilevatore(all_avvio):
        """Chi e' pronto e chi no, in una riga: "B pronto · C pronto · A solo 92 misure buone, ne servono 100"."""
        n = rilevatore.normali
        if not n:
            parti, tutti = ["non ancora pronto (impara da solo ogni 30 minuti)"], False
        else:
            parti = [f"{ed} pronto" for ed in n["edifici"]]
            parti += [f"{ed} {p.replace(' (', ', ').rstrip(')')}" for ed, p in n.get("non_pronti", {}).items()]
            tutti = None if n.get("non_pronti") else True
        testo = " · ".join(parti)
        if all_avvio:
            schermo.avvio("Rilevatore", tutti, testo, schermo.VIOLA)
        else:
            schermo.servizio(f"Rilevatore aggiornato: {testo}")

    def risposta_stato():
        """Telegram, /stato: gateway ed edifici, adesso."""
        with blocco:
            acceso = any(g.dati["collegamento"]["gateway_online"] for g in gemelli.values())
            return testo_stato(acceso, [g.dati for g in gemelli.values()])

    def risposta_edifici():
        """Telegram, /edifici: una riga per edificio."""
        with blocco:
            acceso = any(g.dati["collegamento"]["gateway_online"] for g in gemelli.values())
            return testo_edifici(acceso, [g.dati for g in gemelli.values()])

    def risposta_anomalie():
        """Telegram, /anomalie: cosa dice il rilevatore di anomalie per ogni edificio."""
        with blocco:
            return testo_anomalie([g.dati for g in gemelli.values()])

    def risposta_ultimi():
        """Telegram, /ultimi: gli ultimi eventi confrontati, dal database."""
        righe = chiedi_influxdb(imp, "SELECT time, tipo, edifici, ingv, magnitudo, distanza_km FROM eventi ORDER BY time DESC LIMIT 5")
        return testo_ultimi(righe, {ed: info["nome"] for ed, info in edifici.items()})

    def manda_comando(g, cmd, minuti, chi):
        """Un comando del contratto D per il nodo dell'edificio g. chi: "auto" (le regole di rinforzo.py) o "ing" (l'ingegnere)."""
        corpo = {"cmd": cmd, "id": rinforzi.nuovo_id(chi)}
        if cmd == "rinforzato":
            corpo["minuti"] = minuti
        argomento = argomento_comandi(edifici[g.edificio])
        client.publish(argomento, json.dumps(corpo), qos=1)
        schermo.azione(g.edificio, f"comando \"{cmd}{f' {minuti} min' if cmd == 'rinforzato' else ''}\" mandato "
                                   f"({'automatico' if chi == 'auto' else 'dall ingegnere'})")

    def comando_ingegnere(cmd):
        """Telegram, /rinforza A 10, /normale A, /misura A: il comando lo decide l'ingegnere (contratto D)."""
        def azione(parole):
            try:
                ed, minuti = leggi_richiesta(parole, list(gemelli), rinforzi.numeri["minuti"])
            except ValueError as errore:
                return f"⚠️ {bello(str(errore))}"
            with blocco:
                g = gemelli[ed]
                manda_comando(g, cmd, minuti, "ing")
                acceso = g.dati["collegamento"]["nodo_online"]
            nome_cmd = NOMI_COMANDO[cmd] + (f" per {minuti} minuti" if cmd == "rinforzato" else "")
            testo = (f"\U0001F4E8 <b>Comando per {bello(g.dati['nome'])}</b>: {bello(nome_cmd)}\n"
                     f"• Parte con il prossimo messaggio del nodo (entro {periodico_s} s); ti dico quando lo riceve")
            if not acceso:
                testo += "\n• ⚠️ Il nodo sembra muto: il comando potrebbe non arrivare"
            return testo
        return azione

    def riparato(parole):
        """Telegram, /riparato A (poi /riparato A si): dopo un sopralluogo o una riparazione l'ingegnere dice "com'e' adesso
        e' il nuovo sano". Non si scrive "sano" a mano: si rifa' la fotografia con le misure da ora in poi."""
        if not parole:
            return "⚠️ Manca l'edificio. Per esempio:  /riparato A"
        ed = parole[0].upper()
        if ed not in gemelli:
            return f"⚠️ Non conosco l'edificio {bello(parole[0])}. Ci sono: {', '.join(gemelli)}"
        g = gemelli[ed]
        minuti = max(1, round(soglie["misure_minime"] * periodico_s / 60))   # una misura "sto bene" ogni periodo
        if len(parole) < 2 or parole[1].lower() not in ("si", "sì", "s"):
            return testo_riparato_conferma(g.dati["nome"], ed, minuti)
        with blocco:
            g.salute.inizia_taratura()
            g.segna_aggiornato()
            pubblica(g)
            # NIENTE misure fitte (rinforzo) qui: con la soglia al 60% un nodo su un banco vede un "evento" dopo l'altro e durante
            # gli eventi non manda i periodici, che sono proprio quelli che servono alla fotografia
            filtro_voto.comunicato.pop(ed, None)
            acceso = g.dati["collegamento"]["nodo_online"]
        schermo.fatto(ed, f"riparazione (/riparato): taratura iniziata, servono {soglie['misure_minime']} misure da fermo",
                      schermo.GIALLO)
        testo = testo_taratura_inizio(g.dati["nome"], soglie["misure_minime"])
        if not acceso:
            testo += "\n• ⚠️ Il nodo sembra muto: senza misure la taratura non finisce"
        return testo

    telegram = Telegram(leggi_token(imp), {"/stato": lambda parole: risposta_stato(), "/edifici": lambda parole: risposta_edifici(), "/ultimi": lambda parole: risposta_ultimi(),
                                           "/anomalie": lambda parole: risposta_anomalie(),
                                           "/rinforza": comando_ingegnere("rinforzato"), "/normale": comando_ingegnere("normale"),
                                           "/misura": comando_ingegnere("stato"), "/riparato": riparato})   # il bot: avvisi.py
    filtro_voto = FiltroVoto()
    filtro_nodo = FiltroVoto()                    # lo stesso filtro, per i problemi tecnici del nodo

    def controlla_voti():
        """Un voto cambiato, o un problema tecnico comparso o risolto, merita un messaggio? Lo decide il filtro (avvisi.FiltroVoto).
        Sono due messaggi diversi: "Attenzione"/"Allarme"/"Di nuovo SANO" per il danno, "Problema tecnico" per il nodo."""
        with blocco:
            for g in gemelli.values():
                m = g.dati["memoria"]
                spento = g.gateway_spento()              # a questo basta il messaggio del gateway, uno solo
                s = g.dati["salute"]
                if aspetta_il_verdetto(s, rinforzi.in_corso_per(g.edificio)):
                    cambio = None                        # giallo della sola frequenza, la si sta misurando meglio: parlera' il verdetto
                else:
                    cambio = filtro_voto.aggiorna(g.edificio, s["stato"], gateway_spento=spento)
                cambio_nodo = filtro_nodo.aggiorna(g.edificio, g.problemi_tecnici(), gateway_spento=spento)
                if cambio:
                    telegram.manda(testo_voto(g.dati["nome"], cambio[0], cambio[1], g.dati["salute"]["motivo"]))
                if cambio_nodo:
                    telegram.manda(testo_tecnico(g.dati["nome"], cambio_nodo[0], cambio_nodo[1]))
                # cio' che e' stato comunicato si conserva nel gemello, per non ripeterlo dopo un riavvio
                ora_comunicati = (filtro_voto.comunicato.get(g.edificio), filtro_nodo.comunicato.get(g.edificio))
                if ora_comunicati != (m["voto_comunicato"], m["nodo_comunicato"]):
                    m["voto_comunicato"], m["nodo_comunicato"] = ora_comunicati
                    pubblica(g)

    def registra(riga):
        """Una riga per il database: la scrive la regola 5 di EMQX (Python ha solo la chiave di lettura)."""
        client.publish(ARGOMENTO_REGISTRA, json.dumps({"riga": riga}), qos=1)

    def pubblica(g):
        client.publish(f"shm/gemelli/{g.edificio}", g.json(), qos=1, retain=True)
        riga = g.storia_da_scrivere()        # solo se e' cambiato qualcosa (o ogni 10 minuti)
        if riga:
            registra(riga)
        if g.cambio_salute:                  # il voto e' cambiato: lo scriviamo (a Telegram ci pensa controlla_voti)
            nuovo = g.cambio_salute[1]
            schermo.fatto(g.edificio, f"salute: {g.cambio_salute[0]} → {nuovo.upper()} ({g.dati['salute']['motivo']})",
                          schermo.COLORE_SALUTE.get(nuovo))
            g.cambio_salute = None
        if g.nuova_anomalia:                 # il rilevatore ha appena giudicato un "sto bene": va nella tabella anomalie
            quando, r = g.nuova_anomalia
            registra(riga_anomalia(g.edificio, quali, quando, r))
            di_fila = numeri_anomalie["di_fila"] if numeri_anomalie["avvisa"] else None
            if r["strana"]:
                conto = f" {g.dati['memoria']['segnalazione'].get('strane_di_fila', 0)} di {di_fila}" if di_fila else ""
                schermo.ia(g.edificio, f"rilevatore: misura strana{conto} (stranezza {r['stranezza']}, "
                                       f"più lontano dal solito: {r['valore']})")
            elif g.strane_prima:
                schermo.ia(g.edificio, "rilevatore: misura di nuovo normale (le strane di fila ripartono da 0)")
            g.nuova_anomalia = None
        if g.nuovo_avviso:                   # le 3 regole dicono che e' il momento di una segnalazione (anomalie.prossimo_avviso)
            s = g.dati["memoria"]["segnalazione"]
            telegram.manda(testo_segnalazione(g.nuovo_avviso, g.dati["nome"], g.dati["anomalia"], ora_da_testo(s.get("strana_dal")),
                                              g.dati["salute"]["stato"]))
            schermo.ia(g.edificio, f"rilevatore: {NOMI_AVVISO.get(g.nuovo_avviso, g.nuovo_avviso)} → mandata su Telegram")
            g.nuovo_avviso = None
        if g.nuova_classificazione:          # il classificatore ha appena detto il tipo di vibrazione
            r = g.nuova_classificazione
            registra(riga_classificazione(g.edificio, quali, g.dati["ultimo_evento"], r))
            forse = f", forse {r['probabile']}" if r["tipo"] != r["probabile"] else ""
            schermo.ia(g.edificio, f"classificatore: {r['tipo']} (sicurezza {r['sicurezza']:.0%}{forse})")
            g.nuova_classificazione = None

    def controlla_sospetto(g):
        """Dopo una misura: la regola 1 di rinforzo.py (una frequenza calata, non ancora confermata dal voto)."""
        perche = rinforzi.dopo_misura(g.edificio, g.dati["salute"], g.dati["adesso"]["modo"])
        if perche:
            minuti = rinforzi.numeri["minuti"]
            manda_comando(g, "rinforzato", minuti, "auto")
            rinforzi.ricorda("danno", [g.edificio])
            # in silenzio: sul telefono arriva solo il verdetto, e solo se il voto e' in attenzione
            schermo.fatto(g.edificio, f"POSSIBILE DANNO ({perche}): rinforzo di {minuti} min in silenzio, poi il verdetto",
                          schermo.GIALLO)

    def segna_gruppo(gruppo, ingv=None):
        """Scrive in tutti i gemelli del gruppo gli altri edifici e, se c'e', la risposta dell'INGV."""
        nomi = edifici_gruppo(gruppo)
        for e in gruppo["eventi"]:
            g = gemelli[e["edificio"]]
            if g.segna_confronto(e["testo"], [n for n in nomi if n != e["edificio"]], ingv):
                pubblica(g)

    def evento_annotato(g):
        """Un messaggio di evento e' appena arrivato: forse e' comune con un altro edificio (confronto.py)."""
        gruppo = confronto.nuovo_evento(g.edificio, g.dati["ultimo_evento"]["inizio"])
        if gruppo:
            nomi = edifici_gruppo(gruppo)
            inizio = inizio_gruppo(gruppo)
            schermo.fatto(", ".join(nomi), f"EVENTO COMUNE alle {inizio.astimezone():%H:%M:%S} "
                                           f"(scarto {scarto_gruppo(gruppo):.1f} s): chiedo all'INGV", schermo.GIALLO)
            segna_gruppo(gruppo)
            registra(riga_evento("comune", inizio, nomi, quali))
            rinforzi.scossa(nomi)                # regola 2 di rinforzo.py: si aspetta che finisca, poi si rinforza

    def controlla_rinforzi():
        """Le scosse finite fanno partire il rinforzo; i rinforzi finiti mandano il verdetto (rinforzo.py)."""
        with blocco:
            in_evento = {ed: g.dati["adesso"]["evento_in_corso"] for ed, g in gemelli.items()}
            for nomi, finita in rinforzi.scosse_finite(in_evento):
                accesi = [e for e in nomi if gemelli[e].dati["collegamento"]["nodo_online"]]
                spenti = [e for e in nomi if e not in accesi]
                minuti = rinforzi.numeri["minuti"]
                dati = [gemelli[e].dati for e in nomi]
                for e in accesi:
                    manda_comando(gemelli[e], "rinforzato", minuti, "auto")
                if accesi:
                    rinforzi.ricorda("scossa", accesi)
                if accesi and terremoto(dati):   # su Telegram solo per un terremoto: camion, lavori... in silenzio
                    # l'evento e' finito: qui il tipo di vibrazione e' quello definitivo, e va nel messaggio
                    telegram.manda(testo_inizio_scossa([gemelli[e].dati["nome"] for e in accesi],
                                                       [gemelli[e].dati["nome"] for e in spenti], minuti, finita,
                                                       [(d["nome"], d["ultimo_evento"]) for d in dati]))
                schermo.fatto(", ".join(nomi), f"scossa {'finita' if finita else 'senza fine ricevuta'}: rinforzo di "
                                               f"{', '.join(accesi) or 'nessuno (nodi muti)'}", schermo.GIALLO)
            for r in rinforzi.verdetti_pronti():
                dati_r = {e: gemelli[e].dati for e in r["edifici"]}
                if verdetto_da_mandare(r, dati_r, filtro_voto.comunicato):
                    telegram.manda(testo_verdetto(r, dati_r, filtro_voto.comunicato))
                    for e in r["edifici"]:               # il verdetto ha gia' detto com'e': niente "attenzione" ripetuto dopo
                        if dati_r[e]["salute"]["stato"] != "sconosciuto":
                            filtro_voto.comunicato[e] = dati_r[e]["salute"]["stato"]
                    schermo.azione(", ".join(r["edifici"]), f"VERDETTO dopo il rinforzo ({r['motivo']}) → mandato su Telegram",
                                   schermo.GIALLO)
                else:
                    schermo.fatto(", ".join(r["edifici"]), f"verdetto dopo il rinforzo ({r['motivo']}): nessun terremoto, "
                                                          f"nessun segno di danno nuovo: niente su Telegram", schermo.VERDE)

    def controlla_confronto():
        """Gli eventi rimasti soli sono locali; per quelli comuni si chiede all'INGV (confronto.py)."""
        with blocco:
            for e in confronto.senza_compagno():
                # si puo' dire "locale" solo se almeno un altro edificio era acceso e avrebbe sentito la stessa cosa
                accesi = [g for g in gemelli.values() if g.edificio != e["edificio"] and g.dati["collegamento"]["nodo_online"]]
                tipo = "locale" if accesi else "non_confrontabile"
                schermo.fatto(e["edificio"], f"evento {'locale' if accesi else 'non confrontabile (gli altri nodi tacciono)'}"
                                             f" alle {e['inizio'].astimezone():%H:%M:%S}")
                registra(riga_evento(tipo, e["inizio"], [e["edificio"]], quali))
            domande = confronto.domande_da_fare()
        for gruppo in domande:               # fuori dal blocco: la risposta puo' metterci qualche secondo
            primo = edifici[gruppo["eventi"][0]["edificio"]]
            prima = gruppo["ingv"]
            try:
                # scenari.py: terremoto finto, solo per gruppi di edifici tutti virtuali (o la scena del video di nodo_virtuale.py)
                risposta = (risposta_di_prova([edifici[n] for n in edifici_gruppo(gruppo)])
                            or chiedi_ingv(primo["lat"], primo["lon"], inizio_gruppo(gruppo), confronto.numeri))
            except Exception as errore:      # senza rete il programma va avanti lo stesso
                schermo.problema(f"INGV: domanda non riuscita ({errore})")
                risposta = None
            with blocco:
                confronto.risposta(gruppo, risposta)
                nomi_veri = [edifici[n]["nome"] for n in edifici_gruppo(gruppo)]

                if risposta is not None and risposta != prima:
                    schermo.azione(", ".join(edifici_gruppo(gruppo)), f"INGV: {testo_ingv(risposta)}")
                    segna_gruppo(gruppo, risposta)
                    if risposta["terremoto"]:    # su Telegram SOLO un terremoto confermato; il resto in silenzio
                        telegram.manda(testo_comune(nomi_veri, inizio_gruppo(gruppo), testo_ingv(risposta)))
                        # il rilevatore confrontera' prima e dopo, quando il "dopo" sara' completo (piu' un minuto di margine)
                        terremoti_da_confrontare.append({"quando": time.monotonic() + numeri_anomalie["minuti_terremoto"] * 60 + 60,
                                                         "ora": inizio_gruppo(gruppo), "edifici": edifici_gruppo(gruppo)})
                elif gruppo["ingv"] is None and gruppo["domande"] >= 2:     # due tentativi, nessuna risposta
                    schermo.azione(", ".join(edifici_gruppo(gruppo)), "INGV: nessuna risposta (se c'è un danno lo dice il verdetto)")
                if risposta is not None or gruppo["ingv"] is None:
                    registra(riga_evento("comune", inizio_gruppo(gruppo), edifici_gruppo(gruppo),
                                         quali, gruppo["ingv"], chiesto=True))

    def controlla_tarature():
        """/riparato: per ogni edificio in taratura conta le misure da fermo arrivate da allora. Quando bastano
        ([salute] misure_minime), rifa' la fotografia di quell'edificio con quelle sole, la confronta con la vecchia
        e lo scrive su Telegram."""
        nonlocal ora_normalita
        with blocco:
            in_taratura = [(g, g.salute.taratura_da) for g in gemelli.values() if g.salute.taratura_da is not None]
        for g, da in in_taratura:
            secondi = (adesso() - da).total_seconds()
            minuti = int(secondi // 60)              # minuti interi: mai una misura di prima del comando
            if minuti < 1:
                continue
            sql = (f"SELECT count(*) AS n FROM misure WHERE nodo = '{g.nodo}' AND tipo = 'periodico' AND {filtro_dati(quali)}"
                   f"time >= now() - INTERVAL '{minuti} minutes'")
            try:
                righe = chiedi_influxdb(imp, sql)
            except Exception as errore:
                schermo.problema(f"taratura: domanda al database non riuscita ({errore})", g.edificio)
                continue
            n = int(righe[0]["n"]) if righe else 0
            schermo.fatto(g.edificio, f"taratura: {n} misure da fermo su {soglie['misure_minime']}", schermo.GIALLO)
            if n < soglie["misure_minime"]:
                continue
            vecchia = dict(g.salute.foto) if g.salute.foto else None
            try:
                normalita.impara(imp, g.edificio, minuti / 60, stampa=False)   # il resoconto: una riga sola, qui sotto
            except Exception as errore:
                schermo.problema(f"taratura: fotografia non riuscita ({errore}): riprovo tra un minuto", g.edificio)
                continue
            tutto = carica_fotografia()
            nuova = tutto["edifici"][g.edificio]
            if nuova.get("roll") is None:
                schermo.fatto(g.edificio, "taratura: fotografia senza inclinazione, aspetto altre misure", schermo.GIALLO)
                continue
            if vecchia:                              # la normalita' di prima resta scritta dentro la nuova
                nuova["precedente"] = {k: v for k, v in vecchia.items() if k != "precedente"}
                FILE_NORMALITA.write_text(json.dumps(tutto, indent=2, ensure_ascii=False), encoding="utf-8")
            with blocco:
                g.salute.fine_taratura()
                ora_normalita = carica_normalita(None)          # niente riga: la dice "NUOVA NORMALITÀ" qui sotto
                g.segna_aggiornato()
                pubblica(g)
                filtro_voto.comunicato.pop(g.edificio, None)     # si riparte da capo: da sano, come la fotografia
                prima = (vecchia or {}).get("pitch") or {}
                dopo = nuova.get("pitch") or {}
                registra(f"riparazioni,edificio={g.edificio},dati={quali} misure={n}i,"
                         f"pitch_prima={float(prima.get('normale') or 0)},pitch_dopo={float(dopo.get('normale') or 0)},"
                         f"roll_prima={float(((vecchia or {}).get('roll') or {}).get('normale') or 0)},"
                         f"roll_dopo={float((nuova.get('roll') or {}).get('normale') or 0)}")
            telegram.manda(testo_nuova_normalita(g.dati["nome"], vecchia, nuova, da))
            schermo.fatto(g.edificio, f"NUOVA NORMALITÀ pronta ({riassunto_foto(nuova, n, da)})", schermo.VERDE)

    def carica_normalita(come="servizio"):
        """Passa a ogni gemello la sua fotografia da sano (normalita.json). Restituisce l'ora del file.
        come: "avvio" (riga della lista di controllo), "servizio" (riga grigia, a lavoro iniziato) o None (nessuna riga)."""
        foto = carica_fotografia()
        if foto is None:
            if come == "avvio":
                schermo.avvio("Salute", False, "manca la fotografia da sano (normalita.json): lancia  normalita.py impara")
            else:
                schermo.problema("salute: manca la fotografia da sano (normalita.json): lancia  normalita.py impara")
            return None
        if foto["dati"] != quali:
            testo = f"la fotografia è stata fatta con dati {foto['dati']}, ora i dati sono {quali}"
            schermo.avvio("Salute", None, testo) if come == "avvio" else schermo.problema(f"salute: {testo}")
        for g in gemelli.values():
            f = foto["edifici"].get(g.edificio)       # ogni edificio puo' avere la sua (normalita.py impara A)
            g.salute.usa_fotografia(f, f.get("creata", foto["creata"]) if f else None)
        if come == "avvio":
            schermo.avvio("Salute", True, f"fotografia da sano del {data_ora(foto['creata'])}")
        elif come == "servizio":
            schermo.servizio(f"Fotografia da sano ricaricata (del {data_ora(foto['creata'])})")
        return FILE_NORMALITA.stat().st_mtime

    def collegato(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            schermo.problema(f"broker: collegamento rifiutato ({reason_code}). Utente e password in impostazioni.ini?")
            return
        if avvio["broker"]:
            schermo.fatto(None, "broker di nuovo collegato", schermo.VERDE)
        else:
            avvio["broker"] = True
            schermo.avvio("Broker", True, f"collegato ({indirizzo})")
        client.subscribe([("shm/gemelli/+", 1), ("shm/nodi/+/misure", 1), ("shm/esiti/+", 1), ("shm/gateway/stato", 1)])
        client.publish(ARGOMENTO_STATO, json.dumps({"online": True, "ora": ora_testo(), "programma": "gemello.py"}),
                       qos=1, retain=True)

    def scollegato(client, userdata, flags, reason_code, properties):
        if getattr(reason_code, "value", reason_code) == 0:      # chiusura normale (Ctrl+C): non e' un problema
            schermo.servizio("Broker scollegato (chiusura normale)")
        else:
            schermo.problema(f"broker scollegato ({reason_code}), riprovo da solo...")

    def messaggio(client, userdata, msg):
        try:
            dati = json.loads(msg.payload)
        except ValueError:
            schermo.problema(f"messaggio non in JSON su {msg.topic}: ignorato")
            return
        try:
            parti = msg.topic.split("/")
            with blocco:
                if parti[1] == "gemelli":                       # all'avvio: i gemelli conservati nel broker
                    g = gemelli.get(parti[2])
                    if g and g.edificio not in ripresi:
                        ripresi.add(g.edificio)
                        if g.riprendi(dati):
                            filtro_voto.riprendi(g.edificio, g.dati["memoria"]["voto_comunicato"])
                            filtro_nodo.riprendi(g.edificio, g.dati["memoria"]["nodo_comunicato"])
                            avvio["ripresi"].append(g.edificio)
                        if len(ripresi) == len(gemelli):
                            fine_avvio()
                elif parti[1] == "nodi":                        # shm/nodi/<id>/misure
                    if quali != "misti" and dati.get("simulato") != vuole_simulati:
                        return                                  # misure dell'altro tipo (simulate o vere)
                    g = per_nodo.get(dati.get("nodo"))
                    if g:
                        ripresi.add(g.edificio)                 # da qui in poi conta la misura nuova
                        g.da_misura(dati)
                        fine_avvio()                            # se qualche gemello non era nel broker
                        schermo.misura(g.edificio, dati.get("tipo"), dati.get("seq"), g.dati["adesso"], g.dati["salute"]["stato"],
                                       dati.get("freq"))         # la frequenza di questo messaggio: "--" se non c'e'
                        pubblica(g)                             # dopo la riga della misura: i fatti che ne seguono vanno sotto
                        controlla_sospetto(g)                   # una frequenza calata? (regola 1 del rinforzo)
                        if dati.get("tipo") in ("inizio_evento", "fine_evento"):
                            evento_annotato(g)
                elif parti[1] == "esiti":                       # shm/esiti/<id>
                    g = per_nodo.get(dati.get("nodo"))
                    if g:
                        g.da_esito(dati)
                        pubblica(g)
                        esito = dati.get("esito")
                        buono = esito == "consegnato"
                        schermo.azione(g.edificio, f"comando \"{dati.get('cmd')}\": {esito}{' ✓' if buono else ''}",
                                       schermo.ROSSO if esito in ("scaduto", "rifiutato") else schermo.AZZURRO)
                        rinforzi.esito(g.edificio, esito)
                        # su Telegram: i comandi dell'ingegnere arrivati, e qualunque comando non consegnato
                        if esito in ("scaduto", "rifiutato") or (esito == "consegnato" and str(dati.get("id", "")).startswith("ing-")):
                            testo = testo_esito(g.dati["nome"], dati.get("cmd"), dati.get("minuti"), esito)
                            if esito == "consegnato" and dati.get("cmd") == "stato":
                                testo += "\n\n" + testo_gemello(g.dati)      # la misura appena arrivata
                            telegram.manda(testo)
                elif parti[1] == "gateway":                     # shm/gateway/stato
                    online = bool(dati.get("online"))
                    gia_noto = any(g.dati["collegamento"]["gateway_online"] is not None for g in gemelli.values())
                    cambiati = [g for g in gemelli.values() if g.da_gateway(online)]
                    for g in cambiati:
                        pubblica(g)
                    if cambiati:
                        schermo.fatto(None, f"gateway {'acceso' if online else 'SPENTO'}", schermo.VERDE if online else schermo.ROSSO)
                        if gia_noto:                            # non all'avvio del programma: e' cambiato davvero
                            telegram.manda(testo_gateway(online))
        except Exception as errore:                             # un messaggio strano non deve fermare tutto
            schermo.problema(f"errore con il messaggio su {msg.topic}: {errore!r}")

    def statistiche():
        """I messaggi persi nelle ultime 24 ore, per nodo, chiesti al database."""
        sql = ("SELECT nodo, count(*) AS messaggi, sum(persi) AS persi FROM misure "
               f"WHERE {filtro_dati(quali)}time >= now() - INTERVAL '24 hours' GROUP BY nodo")
        try:
            righe = chiedi_influxdb(imp, sql)
        except Exception as errore:
            schermo.problema(f"database: domanda non riuscita ({errore}). Il gemello va avanti lo stesso")
            return
        parti = []
        with blocco:
            for r in righe:
                g = per_nodo.get(int(r["nodo"]))
                if g:
                    persi = int(r["persi"] or 0)
                    g.da_statistiche(persi)
                    pubblica(g)
                    parti.append(f"{g.edificio} {r['messaggi']} messaggi, {persi} {'perso' if persi == 1 else 'persi'}")
        if parti:                                     # una riga sola per tutti gli edifici
            schermo.servizio("Database, ultime 24 ore: " + " · ".join(sorted(parti)))

    def impara_in_disparte():
        """Il rilevatore impara di nuovo dallo storico, in un filo a parte: il gemello intanto continua a lavorare.
        Quando ha finito salva anomalie.joblib; il ciclo principale se ne accorge (rilevatore.aggiorna) e lo usa."""
        try:
            impara_anomalie(imp, stampa=False)       # lo schermo lo dice quando il ciclo principale carica il file nuovo
        except Exception as errore:                   # senza database si riprova al giro dopo
            schermo.problema(f"rilevatore di anomalie: non sono riuscito a imparare ({type(errore).__name__}). Riprovo più tardi")
        finally:
            imparando.clear()

    def controlla_terremoti():
        """Per i terremoti confermati di cui e' passato il "dopo": quante misure strane prima e dopo, edificio per edificio.
        Il risultato va nel gemello (parte "dopo_terremoto") e si vede con /anomalie: nessun avviso nuovo."""
        pronti = [t for t in terremoti_da_confrontare if time.monotonic() >= t["quando"]]
        for t in pronti:
            terremoti_da_confrontare.remove(t)
            for ed in t["edifici"]:
                try:                                  # fuori dal blocco: il database puo' metterci qualche secondo
                    pd = prima_e_dopo(imp, ed, quali, t["ora"], numeri_anomalie["minuti_terremoto"])
                except Exception as errore:
                    schermo.problema(f"confronto prima/dopo il terremoto non riuscito ({type(errore).__name__})", ed)
                    continue
                with blocco:
                    g = gemelli[ed]
                    g.dati["dopo_terremoto"] = {"ora_evento": ora_testo(t["ora"]), "minuti": numeri_anomalie["minuti_terremoto"],
                                                "prima": pd["prima"], "dopo": pd["dopo"], "cambiato": cambiato_dopo(pd)}
                    pubblica(g)
                schermo.ia(ed, f"rilevatore dopo il terremoto: strane prima {pd['prima'][0]}/{pd['prima'][1]}, "
                               f"dopo {pd['dopo'][0]}/{pd['dopo'][1]}")

    client.on_connect = collegato
    client.on_disconnect = scollegato
    client.on_message = messaggio
    schermo.titolo(f"SHM-Sync · gemelli digitali {', '.join(gemelli)} (dati {quali})")
    ora_normalita = carica_normalita("avvio")
    mostra_classificatore(True)
    mostra_rilevatore(True)
    telegram.parti()
    client.connect_async(indirizzo, porta, keepalive=30)
    client.loop_start()                  # da qui i messaggi arrivano da soli, in un altro filo

    try:
        prossime_statistiche = time.monotonic() + 5    # la prima volta poco dopo l'avvio
        prossima_taratura = time.monotonic() + 30
        prossimo_rilevatore = time.monotonic() + 60     # la prima volta un minuto dopo l'avvio, poi ogni [anomalie] ogni_min
        while True:
            time.sleep(CONTROLLO_OGNI_S)
            if FILE_NORMALITA.exists() and FILE_NORMALITA.stat().st_mtime != ora_normalita:
                with blocco:                     # e' stata fatta una fotografia nuova (normalita.py impara)
                    ora_normalita = carica_normalita()
            with blocco:                         # e' stato addestrato un classificatore nuovo (classificatore.py addestra)
                if classificatore.aggiorna():
                    mostra_classificatore(False)
            with blocco:                         # il rilevatore ha appena imparato di nuovo (anomalie.joblib nuovo)
                if rilevatore.aggiorna():
                    mostra_rilevatore(False)
            if time.monotonic() >= prossimo_rilevatore and client.is_connected() and not imparando.is_set():
                imparando.set()
                threading.Thread(target=impara_in_disparte, daemon=True).start()
                prossimo_rilevatore = time.monotonic() + numeri_anomalie["ogni_min"] * 60
            controlla_terremoti()
            with blocco:
                for g in gemelli.values():
                    if g.controlla_silenzio(periodico_s):
                        pubblica(g)
                        schermo.problema(f"nodo {g.nodo} MUTO: tace da più di {PERIODI_DI_SILENZIO * periodico_s:.0f} s", g.edificio)
            controlla_confronto()
            controlla_voti()
            controlla_rinforzi()
            if time.monotonic() >= prossima_taratura:
                controlla_tarature()
                prossima_taratura = time.monotonic() + 60
            # solo da collegati: prima bisogna aver ripreso i gemelli dal broker, per non pubblicarne uno vuoto al loro posto
            if time.monotonic() >= prossime_statistiche and client.is_connected():
                statistiche()
                prossime_statistiche = time.monotonic() + STATISTICHE_OGNI_S
    except KeyboardInterrupt:
        schermo.servizio("Chiusura: avviso il broker che il programma si ferma")
        # uscendo in modo pulito il testamento non scatta: lo scriviamo noi
        info = client.publish(ARGOMENTO_STATO, json.dumps({"online": False, "ora": ora_testo()}), qos=1, retain=True)
        info.wait_for_publish(timeout=5)
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
