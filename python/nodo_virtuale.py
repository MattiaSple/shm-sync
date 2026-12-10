"""SHM-Sync - L'edificio C: un palazzo virtuale con il suo nodo e i suoi scenari.

A che cosa serve: i nodi veri stanno sui banchi, e un banco non si danneggia e non ha lavori o traffico intorno. Questo
programma fa finta di essere un nodo appoggiato su un palazzo con una sua frequenza propria (5,7 Hz). Il nodo
finto e' "fisico": inventa la vibrazione 100 volte al secondo e la analizza con gli stessi conti del nodo vero
(vibrazioni.py). Tutto il resto (broker, database, Grafana, gemello, voto, classificatore, Telegram) e' quello vero e tratta
C come gli altri edifici. I messaggi hanno "simulato": true (contratto B): i suoi dati sono dichiarati simulati.

Si usa cosi', dalla cartella python di SHM-Sync (serve [edificio C] in impostazioni.ini, con nodo = 3):
  .venv\\Scripts\\python nodo_virtuale.py

Nella finestra:
  a sinistra   il palazzo (trema quando la vibrazione supera la soglia), il voto atteso, quello del gemello e il tipo di
               vibrazione detto dal classificatore;
  al centro    gli SCENARI (lavori in casa, lavori in strada, traffico, vibrazione strana; la scossa per le prove), che
               cosa misura il nodo (danno, inclinazione, caldo), i guasti, "Prepara C" e l'ALLENAMENTO del classificatore.
I numeri delle misure (vibrazione, frequenza, bande...) si guardano su Grafana: dal 03/12 la finestra non ha piu' i grafici.
La prima volta: "Prepara C" (storico e fotografia da sano), poi si accende gemello.py in un'altra finestra.

L'allenamento del classificatore: con gemello.py SPENTO, "Genera gli esempi" crea due sessioni di eventi variati di lavori, traffico e
scossa, datati nell'ultima ora o due, li manda al broker (finiscono in InfluxDB e su Grafana, come quelli veri) e scrive le
etichette in prove_telai.csv. Poi, dal Prompt dei comandi: esempi.py raccogli simulati, classificatore.py addestra.

I comandi (contratto D): il nodo virtuale li riceve su shm/virtuale/comandi/<nodo> (non su shm/comandi: il gateway
li terrebbe in attesa per un nodo radio che non esiste) e risponde su shm/esiti/<nodo> come il gateway. "rinforzato" = una
misura ogni 40 s per i minuti chiesti (e soglia al 60%), poi torna normale da solo; "stato" = una misura subito;
"normale" = torna al modo normale.
"""
import json
import math
import queue
import random
import threading
import time
import tkinter as tk
from collections import deque
from datetime import timedelta
from tkinter import messagebox, ttk

import numpy as np

import normalita
import vibrazioni as vb
from collegamenti import adesso, leggi_edifici, leggi_impostazioni, nuovo_client_mqtt, ora_testo
from confronto import FILE_INGV_PROVA

NOME_EDIFICIO = "C"
FREQ_SANA_HZ = 5.7              # la frequenza propria della struttura inventata
FREQ_PER_GRADO = -0.003         # cala dello 0,3% per ogni grado in piu', come le strutture vere
TEMP_DI_PARTENZA = 21.0
RSSI_FINTO = -40                # non c'e' nessuna radio: il database vuole comunque un numero
PERIODO_VELOCE_S = 10           # con "Invio veloce": l'allarme arriva dopo circa 30 s invece che dopo 3 minuti
PERIODO_RINF_S = 40             # in sorveglianza rinforzata: come il nodo vero in modo prova (PERIODICO_RINF_MS)
MINUTI_MAX = 30                 # come il gateway: "rinforzato" da 1 a 30 minuti
STORICO_MISURE = 60             # "Prepara C": quante misure da sano...
STORICO_PASSO_S = 30            # ...e a quale distanza: coprono gli ultimi 30 minuti
ATTESA_DATABASE_S = 15          # il tempo per far arrivare lo storico nel database, prima della fotografia
GRAFICO_S = 30                  # le ultime letture tenute per far tremare il palazzo: gli ultimi 30 secondi
PUNTI_AL_SECONDO = 20           # ...con 20 punti al secondo (il piu' alto di ogni gruppo di 5 letture)
SESSIONI_ALLENAMENTO = (("virtuale1", 1.0), ("virtuale2", 0.85))   # due "giorni" con una mano un po' diversa
ESEMPI_PER_TIPO = 15            # per sessione: 15 x 3 tipi x 2 sessioni = 90 eventi
SCENA_MINUTI = 5                # la scena del video: per quanti minuti l'INGV risponde "terremoto" (poi si spegne da solo)
SCENA_CONTO = ("3", "2", "1", "VIA!")

SCENARI = (                     # (testo del pulsante, tipo per vibrazioni.py, variante, spiegazione nel registro)
    ("Lavori in casa (trapano, martello)", "lavori", "dentro", "il vicino trapana o martella: colpi o ronzio veloce, forte"),
    ("Lavori in strada", "lavori", "in strada", "lavori fuori: arrivano dal terreno, piu' deboli e senza le frequenze piu' alte"),
    ("Traffico (auto e camion)", "traffico", None, "veicoli che passano: vibrazione lenta che sale e scende"),
    ("Vibrazione strana", "strana", None, "un tono che scivola dal basso all'alto: non somiglia a niente di noto"),
)


def ora_con_decimi(quando):
    """datetime -> "2026-11-06T10:00:05.1Z", lo stesso formato del gateway (contratto B)."""
    return quando.strftime("%Y-%m-%dT%H:%M:%S.") + f"{quando.microsecond // 100000}Z"


class EdificioVirtuale:
    """Cio' che il nodo finto "misura" e i messaggi che manda. Niente rete e niente finestra: si puo' provare da solo."""

    def __init__(self, nodo):
        self.nodo = nodo
        self.seq = 0
        self.temp_lenta = TEMP_DI_PARTENZA     # si muove piano, come una stanza
        self.rinforzato_fino = None            # sorveglianza rinforzata: fino a quando (None = modo normale)
        self.ripara()

    def rinforzato(self, ora=None):
        """Vero se e' in sorveglianza rinforzata. Finito il tempo torna normale da solo, come il nodo vero."""
        if self.rinforzato_fino and (ora or adesso()) >= self.rinforzato_fino:
            self.rinforzato_fino = None
        return self.rinforzato_fino is not None

    def esegui(self, comando, ora=None):
        """Un comando del contratto D: {"cmd", "minuti", "id"}. Restituisce (esito, motivo) come il gateway."""
        ora = ora or adesso()
        cmd, minuti = comando.get("cmd"), comando.get("minuti")
        if cmd == "rinforzato":
            if not isinstance(minuti, int) or isinstance(minuti, bool) or not 1 <= minuti <= MINUTI_MAX:
                return "rifiutato", "minuti fuori dai limiti (da 1 a 30)"
            self.rinforzato_fino = ora + timedelta(minutes=minuti)
        elif cmd == "normale":
            self.rinforzato_fino = None
        elif cmd != "stato":
            return "rifiutato", "comando non nella lista (normale, rinforzato, stato)"
        return "consegnato", None

    def ripara(self):
        """Tutto torna come da sano."""
        self.danno_pct = 0.0
        self.inclina_gradi = 0.0
        self.caldo_gradi = 0.0
        self.errore_sensore = False

    def temperatura(self):
        return self.temp_lenta + self.caldo_gradi

    def frequenza(self, temp=None, danno=True):
        """Il danno abbassa la frequenza; anche il caldo, ma poco e senza colpa della struttura."""
        temp = self.temperatura() if temp is None else temp
        calo = self.danno_pct / 100 if danno else 0.0
        return FREQ_SANA_HZ * (1 - calo) * (1 + FREQ_PER_GRADO * (temp - TEMP_DI_PARTENZA))

    def inclinazione(self):
        return self.inclina_gradi

    def _messaggio(self, tipo, ora, riassunto, in_evento, temp=None, freq=None):
        """Un messaggio del contratto B. riassunto: rms, picco, bande, sopra_soglia_pct, durata_s (da vibrazioni.py).
        freq: quella misurata; None = "non affidabile". Se non si passa, vale quella della struttura (+ un po' di rumore)."""
        temp = self.temperatura() if temp is None else temp
        if freq == "struttura":
            freq = self.frequenza(temp) + random.gauss(0, 0.015)      # il rumore di una misura vera: circa lo 0,3%
        messaggio = {
            "v": 1, "tipo": tipo, "nodo": self.nodo, "seq": self.seq,
            "ts_evento": ora_con_decimi(ora - timedelta(seconds=0.3)),
            "ts_ricezione": ora_con_decimi(ora),
            "rms": round(max(0.001, riassunto["rms"]), 3),
            "picco": round(max(0.001, riassunto["picco"]), 3),
            "freq": None if freq is None else round(freq, 2),
            "roll": round(self.inclinazione() + random.gauss(0, 0.01), 2),
            "pitch": round(random.gauss(0, 0.01), 2),
            "temp": round(temp, 2),
            "bande": {b: round(v, 4) for b, v in riassunto["bande"].items()},
            "sopra_soglia_pct": int(riassunto["sopra_soglia_pct"]), "durata_s": int(riassunto.get("durata_s", 0)),
            "stato": {"freq_non_affidabile": freq is None, "errore_sensore": self.errore_sensore, "temp_non_valida": False,
                      "evento_in_corso": in_evento, "rinforzato": self.rinforzato(ora)},
            "rssi_dbm": RSSI_FINTO, "persi": 0,
            "simulato": True,
        }
        self.seq += 1
        return messaggio

    def periodico(self, ora=None, riassunto=None):
        """Il messaggio "sto bene". La frequenza e' quella della struttura: un palazzo vero vibra sempre un poco
        (vento, persone), e il nodo la misura."""
        ora = ora or adesso()
        self.temp_lenta = min(TEMP_DI_PARTENZA + 2, max(TEMP_DI_PARTENZA - 2, self.temp_lenta + random.uniform(-0.03, 0.03)))
        riassunto = riassunto or {"rms": random.gauss(0.035, 0.002), "picco": random.gauss(0.11, 0.01), "sopra_soglia_pct": 0,
                                  "bande": {"lenta": 0.005, "media": 0.009, "veloce": 0.010, "molto_veloce": 0.012}}
        return self._messaggio("periodico", ora, riassunto, False, freq="struttura")

    def messaggio_evento(self, tipo, riassunto, ora=None):
        """inizio_evento, aggiornamento o fine_evento, con i numeri calcolati da vibrazioni.py."""
        return self._messaggio(tipo, ora or adesso(), riassunto, tipo != "fine_evento", freq=riassunto.get("freq"))

    def storico(self, ora=None):
        """Le misure da sano degli ultimi 30 minuti, dalla piu' vecchia. La temperatura sale e scende di 1,5 gradi:
        cosi' la fotografia impara anche quanto la frequenza dipende dal caldo. Da usare con C sano."""
        ora = ora or adesso()
        misure = []
        for i in range(STORICO_MISURE):
            quando = ora - timedelta(seconds=STORICO_PASSO_S * (STORICO_MISURE - i))
            temp = TEMP_DI_PARTENZA + 1.5 * math.sin(2 * math.pi * i / STORICO_MISURE)
            riassunto = {"rms": random.gauss(0.035, 0.002), "picco": random.gauss(0.11, 0.01), "sopra_soglia_pct": 0,
                         "bande": {"lenta": 0.005, "media": 0.009, "veloce": 0.010, "molto_veloce": 0.012}}
            misure.append(self._messaggio("periodico", quando, riassunto, False, temp=temp, freq="struttura"))
        return misure


def voto_atteso(edificio, soglie):
    """Che voto dovrebbe dare il gemello, secondo le soglie. Restituisce (voto, spiegazione).
    Come normalita.py dal 02/12: il voto parla solo del danno (frequenza, inclinazione) e cambia dopo 3 misure di fila;
    la scossa non conta; il sensore in errore e' un problema tecnico (voto "sconosciuto", su Telegram "Problema tecnico")."""
    n = soglie["di_fila"]
    if edificio.errore_sensore:
        return "sconosciuto", f"sensore in errore: non giudicabile (dopo {n} messaggi di fila; su Telegram: Problema tecnico)"
    motivi = []
    if edificio.danno_pct >= soglie["freq_allarme_pct"]:
        motivi.append(("allarme", f"frequenza -{edificio.danno_pct:g}%"))
    elif edificio.danno_pct >= soglie["freq_attenzione_pct"]:
        motivi.append(("attenzione", f"frequenza -{edificio.danno_pct:g}% (prima il rinforzo, poi il verdetto)"))
    spostamento = abs(edificio.inclinazione())
    if spostamento >= soglie["incl_allarme_gradi"]:
        motivi.append(("allarme", f"inclinazione {spostamento:.2f} gradi"))
    elif spostamento >= soglie["incl_attenzione_gradi"]:
        motivi.append(("attenzione", f"inclinazione {spostamento:.2f} gradi"))
    if not motivi:
        return "sano", "nessuna soglia superata"
    voto = "allarme" if any(livello == "allarme" for livello, _ in motivi) else "attenzione"
    return voto, ", ".join(t for _, t in motivi) + f" (dopo {n} misure di fila)"


# ===================== L'ALLENAMENTO DEL CLASSIFICATORE =====================

def eventi_allenamento(per_tipo=ESEMPI_PER_TIPO, sessioni=SESSIONI_ALLENAMENTO, seme=None, freq_hz=FREQ_SANA_HZ):
    """Gli eventi per allenare il classificatore, senza aspettare: per ogni sessione e tipo, per_tipo eventi variati,
    in giri con i tipi in ordine mescolato (come si farebbe sui banchi). Restituisce una lista di
    {"sessione", "etichetta", "messaggi": [(secondi dall'inizio, tipo di messaggio, riassunto)], "info"}.
    Gli eventi troppo deboli per far scattare il nodo (capita con i lavori in strada) restano senza messaggi."""
    caso = np.random.default_rng(seme)
    eventi = []
    for sessione, forza in sessioni:
        for giro in range(per_tipo):
            tipi = list(vb.TIPI[:3])
            caso.shuffle(tipi)
            for tipo in tipi:
                messaggi, info = vb.evento_completo(tipo, caso, freq_hz, forza=forza * caso.uniform(0.85, 1.15))
                eventi.append({"sessione": sessione, "etichetta": tipo, "messaggi": messaggi, "info": info})
    return eventi


def piano_allenamento(eventi, fine):
    """Mette gli eventi in fila nel tempo, finendo un minuto prima di "fine" (un datetime). Restituisce
    [(evento, ora di partenza)]: i messaggi di un evento hanno ora = partenza + i loro secondi."""
    durate = [(e["messaggi"][-1][0] if e["messaggi"] else 0) + 20 for e in eventi]
    partenza = fine - timedelta(seconds=sum(durate) + 60)
    piano = []
    for e, d in zip(eventi, durate):
        piano.append((e, partenza))
        partenza += timedelta(seconds=d)
    return piano


# ===================== LA FINESTRA =====================

COLORI_VOTO = {"sano": ("#E1F5EE", "#085041"), "attenzione": ("#FAEEDA", "#633806"), "allarme": ("#FBE3E0", "#8E1F14"),
               "sconosciuto": ("#EEEDEA", "#444441")}
SFONDO_GRAFICO = "#FBFBFA"
GRIGLIA = "#E3E2DC"
TESTO_GRAFICO = "#5F5E5A"


class Finestra:
    """La finestra di comando. Il client MQTT le arriva da fuori: nelle prove se ne puo' passare uno finto."""

    def __init__(self, root, imp, client, nodo):
        self.root = root
        self.imp = imp
        self.client = client
        self.edificio = EdificioVirtuale(nodo)
        self.soglie = normalita.leggi_soglie(imp)
        self.periodo_s = imp.getint("dati", "periodico_s", fallback=60)
        self.argomento = f"shm/nodi/{nodo}/misure"
        self.argomento_esiti = f"shm/esiti/{nodo}"
        self.numero_comando = 0                # come il gateway: un numero per ogni comando (0-255)
        self.coda = queue.Queue()              # cio' che arriva dagli altri fili: la finestra si tocca solo da questo
        self.prossimo_invio = None
        self.preparazione_in_corso = False
        self.allenamento_in_corso = False
        self.gemello_acceso = None
        # il nodo simulato (vibrazioni.py): una finestra di 5,12 s alla volta, "suonata" in tempo reale
        self.nodo_sim = vb.NodoSimulato()
        self.finestra_corrente = None          # (letture da mostrare, riassunto, messaggi, quando e' cominciata)
        self.mostrate = 0                      # quante letture della finestra corrente sono gia' state "suonate"
        self.punti = deque(maxlen=GRAFICO_S * PUNTI_AL_SECONDO)   # (secondi, distanza dal riposo in m/s2)
        self.orologio_grafico = 0.0
        self.ultima_finestra = None
        self.ultimo_inviato = None             # l'ultimo messaggio mandato
        self.scenario_in_corso = None
        self.aggregato_quiete = None
        self._costruisci()
        self._aggiorna_scenario()

    # ---------- la finestra: costruzione ----------
    def _costruisci(self):
        self.root.title("SHM-Sync: edificio C, palazzo virtuale (dati simulati)")
        stile = ttk.Style(self.root)
        stile.configure("TLabelframe.Label", font=("Segoe UI", 10, "bold"))
        stile.configure("Scenario.TButton", font=("Segoe UI", 10))
        principale = ttk.Frame(self.root, padding=8)
        principale.pack(fill="both", expand=True)
        for c, peso in ((0, 0), (1, 1)):
            principale.columnconfigure(c, weight=peso)
        principale.rowconfigure(1, weight=1)

        self.etichetta_collegamento = ttk.Label(principale, text="Collegamento al broker...", font=("Segoe UI", 9))
        self.etichetta_collegamento.grid(row=0, column=0, columnspan=2, sticky="w")

        # --- colonna 1: il palazzo e i voti ---
        sinistra = ttk.Frame(principale)
        sinistra.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=(6, 0))
        self.disegno = tk.Canvas(sinistra, width=270, height=346, bg=SFONDO_GRAFICO, highlightthickness=1,
                                 highlightbackground=GRIGLIA)
        self.disegno.pack()
        self.riquadro_atteso = self._riquadro_voto(sinistra, "Voto atteso")
        self.riquadro_vero = self._riquadro_voto(sinistra, "Voto del gemello (gemello.py)")
        tipo = ttk.LabelFrame(sinistra, text="Il classificatore dice", padding=6)
        tipo.pack(fill="x", pady=(6, 0))
        self.testo_tipo = tk.Label(tipo, text="-", font=("Segoe UI", 15, "bold"))
        self.testo_tipo.pack(fill="x")
        self.testo_tipo_dettaglio = ttk.Label(tipo, text="dopo la fine di un evento", font=("Segoe UI", 9))
        self.testo_tipo_dettaglio.pack(fill="x")

        # --- colonna 2: i comandi ---
        centro = ttk.Frame(principale)
        centro.grid(row=1, column=1, sticky="nsew", padx=(0, 8), pady=(6, 0))
        scenari = ttk.LabelFrame(centro, text="Che cosa succede intorno al palazzo (scenari)", padding=6)
        scenari.pack(fill="x")
        self.bottoni_scenario = []
        for i, (testo, tipo_vb, variante, _) in enumerate(SCENARI):
            b = ttk.Button(scenari, text=testo, style="Scenario.TButton",
                           command=lambda k=i: self.scenario(k))
            b.grid(row=i // 2, column=i % 2, sticky="ew", padx=2, pady=2)
            self.bottoni_scenario.append(b)
        scenari.columnconfigure(0, weight=1)
        scenari.columnconfigure(1, weight=1)
        prove = ttk.Frame(scenari)
        prove.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.bottone_scossa = ttk.Button(prove, text="Scossa (per le prove: dal vivo si fa sui nodi veri)",
                                         command=lambda: self.scenario(None, "scossa"))
        self.bottone_scossa.pack(fill="x", padx=2)
        ttk.Label(scenari, text="Per l'evento comune: premi Scossa mentre un nodo vero sente un colpo (entro 5 s).",
                  font=("Segoe UI", 8)).grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 0))

        scena = ttk.LabelFrame(centro, text="Scena del video (parte business)", padding=6)
        scena.pack(fill="x", pady=(6, 0))
        self.bottone_scena = ttk.Button(scena, text="Terremoto (scena del video)", command=self.scena_terremoto)
        self.bottone_scena.pack(side="left", padx=2)
        self.testo_scena = tk.Label(scena, text="", font=("Segoe UI", 16, "bold"), fg="#A32D2D")
        self.testo_scena.pack(side="left", padx=8)

        misura = ttk.LabelFrame(centro, text="Che cosa misura il nodo", padding=6)
        misura.pack(fill="x", pady=(6, 0))
        misura.columnconfigure(1, weight=1)
        s = self.soglie
        self.var_danno = tk.DoubleVar(value=0)
        self.var_incl = tk.DoubleVar(value=0)
        self.var_caldo = tk.DoubleVar(value=0)
        self.testo_danno = self._cursore(misura, 0, "Danno (calo freq.)", self.var_danno, 0, 30, [
            ("Sano", 0), ("Attenz.", s["freq_attenzione_pct"] + 2), ("Allarme", s["freq_allarme_pct"] + 2)])
        self.testo_incl = self._cursore(misura, 2, "Inclinazione", self.var_incl, -3, 3, [
            ("Sano", 0), ("Attenz.", s["incl_attenzione_gradi"] + 0.2), ("Allarme", s["incl_allarme_gradi"] + 0.5)])
        self.testo_caldo = self._cursore(misura, 4, "Caldo in più", self.var_caldo, 0, 25, [("Normale", 0), ("Caldo", 15)])

        guasti = ttk.LabelFrame(centro, text="Guasti", padding=6)
        guasti.pack(fill="x", pady=(6, 0))
        self.var_errore = tk.BooleanVar(value=False)
        self.var_spento = tk.BooleanVar(value=False)
        self.var_veloce = tk.BooleanVar(value=False)
        for i, (testo, variabile) in enumerate((("Sensore in errore", self.var_errore), ("Nodo spento (poi «il nodo tace»)", self.var_spento),
                                                (f"Invio veloce: una misura ogni {PERIODO_VELOCE_S} s", self.var_veloce))):
            ttk.Checkbutton(guasti, text=testo, variable=variabile, command=self._aggiorna_scenario).grid(
                row=i // 2, column=i % 2, sticky="w", padx=(0, 8))

        comandi = ttk.Frame(centro)
        comandi.pack(fill="x", pady=(6, 0))
        comandi.columnconfigure(0, weight=1)
        comandi.columnconfigure(1, weight=1)
        self.bottone_prepara = ttk.Button(comandi, text="Prepara C: storico e fotografia", command=self.prepara)
        self.bottone_prepara.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        ttk.Button(comandi, text="Riporta a sano", command=self.ripara).grid(row=0, column=1, sticky="ew", padx=(3, 0))

        allena = ttk.LabelFrame(centro, text="Allenamento del classificatore (con gemello.py spento)", padding=6)
        allena.pack(fill="x", pady=(6, 0))
        riga = ttk.Frame(allena)
        riga.pack(fill="x")
        ttk.Label(riga, text="Esempi per tipo e per sessione:").pack(side="left")
        self.var_esempi = tk.IntVar(value=ESEMPI_PER_TIPO)
        ttk.Spinbox(riga, from_=5, to=40, width=4, textvariable=self.var_esempi).pack(side="left", padx=4)
        self.bottone_allena = ttk.Button(riga, text="Genera gli esempi", command=self.allena)
        self.bottone_allena.pack(side="right")
        self.testo_allena = ttk.Label(allena, text="2 sessioni x 3 tipi (lavori, traffico, scossa), datati nell'ultima ora o due.",
                                      font=("Segoe UI", 8), wraplength=390, justify="left")
        self.testo_allena.pack(fill="x", pady=(4, 0))

        # --- il registro, sotto tutto ---
        registro = ttk.LabelFrame(principale, text="Che cosa sta succedendo", padding=4)
        registro.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(6, 0))
        registro.columnconfigure(0, weight=1)
        self.testo_registro = tk.Text(registro, height=6, font=("Consolas", 9), wrap="word", state="disabled")
        self.testo_registro.grid(row=0, column=0, sticky="nsew")
        barra = ttk.Scrollbar(registro, command=self.testo_registro.yview)
        barra.grid(row=0, column=1, sticky="ns")
        self.testo_registro.configure(yscrollcommand=barra.set)
        self.root.update_idletasks()
        self.root.minsize(self.root.winfo_reqwidth(), self.root.winfo_reqheight())

    def _riquadro_voto(self, genitore, titolo):
        riquadro = ttk.LabelFrame(genitore, text=titolo, padding=6)
        riquadro.pack(fill="x", pady=(6, 0))
        voto = tk.Label(riquadro, text="-", font=("Segoe UI", 14, "bold"), height=1)
        voto.pack(fill="x")
        motivo = ttk.Label(riquadro, text="", font=("Segoe UI", 9), wraplength=260, justify="left")
        motivo.pack(fill="x", pady=(3, 0))
        return voto, motivo

    def _cursore(self, genitore, riga, titolo, variabile, minimo, massimo, scelte):
        ttk.Label(genitore, text=titolo).grid(row=riga, column=0, sticky="w")
        ttk.Scale(genitore, from_=minimo, to=massimo, variable=variabile, command=lambda _: self._aggiorna_scenario()).grid(
            row=riga, column=1, sticky="ew", padx=6)
        valore = ttk.Label(genitore, text="", width=19)
        valore.grid(row=riga, column=2, sticky="w")
        bottoni = ttk.Frame(genitore)
        bottoni.grid(row=riga + 1, column=1, columnspan=2, sticky="w", pady=(0, 4))
        for testo, numero in scelte:
            ttk.Button(bottoni, text=testo, width=8, command=lambda n=numero, v=variabile: self._scegli(v, n)).pack(side="left", padx=1)
        return valore

    def _scegli(self, variabile, numero):
        variabile.set(numero)
        self._aggiorna_scenario()

    def _mostra_voto(self, riquadro, voto, motivo):
        sfondo, testo = COLORI_VOTO.get(voto, COLORI_VOTO["sconosciuto"])
        riquadro[0].configure(text=voto.upper(), bg=sfondo, fg=testo)
        riquadro[1].configure(text=motivo)

    def scrivi(self, testo):
        self.testo_registro.configure(state="normal")
        self.testo_registro.insert("end", f"{adesso().astimezone():%H:%M:%S}  {testo}\n")
        self.testo_registro.see("end")
        self.testo_registro.configure(state="disabled")

    # ---------- dai comandi all'edificio ----------
    def _aggiorna_scenario(self):
        e = self.edificio
        e.danno_pct = round(self.var_danno.get(), 1)
        e.inclina_gradi = round(self.var_incl.get(), 2)
        e.caldo_gradi = round(self.var_caldo.get(), 1)
        e.errore_sensore = self.var_errore.get()
        self.testo_danno.configure(text=f"-{e.danno_pct:g}%  ({e.frequenza():.2f} Hz)")
        self.testo_incl.configure(text=f"{e.inclinazione():+.2f} gradi")
        self.testo_caldo.configure(text=f"+{e.caldo_gradi:g} gradi ({e.temperatura():.1f} °C)")
        voto, motivo = voto_atteso(e, self.soglie)
        if self.var_spento.get():
            voto, motivo = "sconosciuto", "il nodo tace: non giudicabile (dopo circa 2,5 periodi senza messaggi; su Telegram: Problema tecnico)"
        self._mostra_voto(self.riquadro_atteso, voto, motivo)
        self._disegna_palazzo(0.0)

    def ripara(self):
        for v in (self.var_danno, self.var_incl, self.var_caldo):
            v.set(0)
        for v in (self.var_errore, self.var_spento):
            v.set(False)
        self.edificio.ripara()
        self._aggiorna_scenario()
        self.scrivi("Tutto riportato a sano. Il voto torna sano dopo 3 misure normali di fila.")

    # ---------- la scena del video: un terremoto "confermato" anche per A e B ----------
    def scena_terremoto(self):
        """Conto alla rovescia, poi al VIA: C fa la sua scossa e per SCENA_MINUTI l'INGV di prova risponde "terremoto"
        anche per i gruppi con A e B veri (confronto.risposta_di_prova, "scena_video"). Al VIA scuotete A e B."""
        if self.var_spento.get() or self.nodo_sim.occupato():
            self.scrivi("Scena: C deve essere acceso e calmo (nessuna vibrazione in corso).")
            return
        if FILE_INGV_PROVA.exists():
            self.scrivi("Scena: l'INGV di prova e' gia' acceso (scenari.py o una scena precedente): riprova tra qualche minuto.")
            return
        if not messagebox.askyesno("Scena del video",
                                   f"Per {SCENA_MINUTI} minuti un evento comune (anche con A e B veri) risultera' un TERREMOTO "
                                   "confermato, su Telegram e nel database.\n\nSolo per girare il video. Al VIA scuotete A e B.\n\n"
                                   "Continuare?", parent=self.root):
            return
        self.bottone_scena.configure(state="disabled")
        fino_a = adesso() + timedelta(minutes=SCENA_MINUTI)
        FILE_INGV_PROVA.write_text(json.dumps({"fino_a": ora_testo(fino_a), "magnitudo": 3.8, "distanza_km": 25,
                                               "scena_video": True}), encoding="utf-8")
        # Il VIA cade quando C manda il suo "inizio evento" (3/12, prima prova: C arrivava 10 s dopo il VIA e A e B,
        # con 5,5 s di tolleranza, restavano eventi locali). La scossa entra nella PROSSIMA finestra di 5,12 s e
        # l'inizio evento parte quando quella finestra finisce: quindi tra una o due finestre da adesso.
        self.scenario(None, "scossa")
        ora_s = time.monotonic()
        inizio = self.finestra_corrente[3] if self.finestra_corrente else ora_s
        if ora_s - inizio >= vb.DURATA_FINESTRA_S:
            # la finestra di conferma ha fermato la simulazione (3/12, terza prova: VIA subito): la finestra in corso e'
            # gia' scaduta, il prossimo battito la chiude e ne apre una nuova adesso, con dentro la scossa
            via_tra_s = vb.DURATA_FINESTRA_S
        else:
            via_tra_s = inizio + 2 * vb.DURATA_FINESTRA_S - ora_s             # tra 5,1 e 10,2 s: c'e' tempo per 3-2-1
        self.testo_scena.configure(text="Pronti...")
        for i, testo in enumerate(SCENA_CONTO):
            prima_s = len(SCENA_CONTO) - 1 - i                                  # "3" 3 s prima del VIA, ... "VIA!" al VIA
            self.root.after(max(0, int((via_tra_s - prima_s) * 1000)), self.testo_scena.configure, {"text": testo})
        self.scrivi(f"SCENA DEL VIDEO: terremoto finto acceso fino alle {fino_a.astimezone():%H:%M:%S}, poi si spegne da solo. "
                    "Al VIA scuotete A e B.")
        self.root.after(SCENA_MINUTI * 60 * 1000, self.spegni_scena)

    def spegni_scena(self):
        """Spegne l'INGV di prova della scena (solo se e' quello della scena: quello di scenari.py non si tocca)."""
        try:
            if FILE_INGV_PROVA.exists() and json.loads(FILE_INGV_PROVA.read_text(encoding="utf-8")).get("scena_video") is True:
                FILE_INGV_PROVA.unlink(missing_ok=True)
                self.scrivi("SCENA DEL VIDEO: terremoto finto spento. Da ora l'INGV e' di nuovo quello vero.")
        except (OSError, ValueError):
            pass
        self.testo_scena.configure(text="")
        self.bottone_scena.configure(state="normal")

    def _pubblica(self, messaggio):
        self.client.publish(self.argomento, json.dumps(messaggio), qos=1)

    def scenario(self, indice, tipo=None):
        """Un pulsante degli scenari: la vibrazione entra nel nodo simulato dalla prossima finestra."""
        if self.var_spento.get():
            self.scrivi("Il nodo e' spento: niente eventi.")
            return
        if self.nodo_sim.occupato():
            self.scrivi("C'e' gia' una vibrazione in corso: aspetta che il nodo chiuda l'evento (30 s di calma).")
            return
        if indice is None:
            testo, variante, spiegazione = "Scossa", None, "il terreno si muove: forte, irregolare, lenta"
        else:
            testo, tipo, variante, spiegazione = SCENARI[indice]
        info = self._evento_variante(tipo, variante)
        self.scenario_in_corso = testo
        self.testo_tipo.configure(text="...", bg=SFONDO_GRAFICO)
        self.testo_tipo_dettaglio.configure(text="il classificatore risponde dopo la fine dell'evento")
        self.scrivi(f"SCENARIO: {testo.lower()} per {info['durata_s']:.0f} s ({spiegazione}).")

    def _evento_variante(self, tipo, variante):
        """Un evento del tipo chiesto; per i lavori si sceglie anche dentro o in strada (riprova finche' esce quella)."""
        for _ in range(30):
            segnale, info = vb.eccitazione(tipo, self.nodo_sim.caso, calma_iniziale=False)
            if variante is None or info.get("variante") == variante:
                self.nodo_sim.coda = np.concatenate([self.nodo_sim.coda, segnale]) if len(self.nodo_sim.coda) else segnale
                return info
        return self.nodo_sim.aggiungi_evento(tipo, calma_iniziale=False)

    # ---------- un comando (contratto D) ----------
    def comando(self, dati):
        """Esegue il comando, risponde con una misura subito (come la "risposta a comando" del nodo vero) e pubblica l'esito."""
        if self.var_spento.get():
            self.scrivi(f"Comando {dati.get('cmd')} ignorato: il nodo e' spento.")
            return
        esito, motivo = self.edificio.esegui(dati)
        cmd, minuti = dati.get("cmd"), dati.get("minuti")
        risposta = {"id": str(dati.get("id", ""))[:16], "nodo": self.edificio.nodo, "cmd": cmd,
                    "minuti": minuti if cmd == "rinforzato" else 0, "numero": self.numero_comando, "esito": esito,
                    "tentativi": 1, "ora": ora_con_decimi(adesso())}
        if motivo:
            risposta["motivo"] = motivo
        self.numero_comando = (self.numero_comando + 1) % 256
        if esito == "consegnato" and not self.nodo_sim.campanello.in_evento and not self.preparazione_in_corso:
            self._manda_periodico(adesso())            # la misura subito, prima dell'esito: come il nodo vero
        self.client.publish(self.argomento_esiti, json.dumps(risposta), qos=1)
        dettagli = f" per {minuti} minuti (una misura ogni {PERIODO_RINF_S} s, soglia al 60%)" if cmd == "rinforzato" and esito == "consegnato" else ""
        self.scrivi(f"COMANDO {cmd}{dettagli}: {esito}{f' ({motivo})' if motivo else ''}")

    # ---------- "Prepara C" ----------
    def prepara(self):
        if self.preparazione_in_corso or not self.client.is_connected():
            self.scrivi("Prima deve esserci il collegamento al broker.")
            return
        self.ripara()
        self.preparazione_in_corso = True
        self.bottone_prepara.configure(state="disabled")
        misure = self.edificio.storico()
        self.scrivi(f"Mando {len(misure)} misure da sano e faccio la fotografia: circa {ATTESA_DATABASE_S + 5} secondi.")
        threading.Thread(target=self._prepara_in_sottofondo, args=(misure,), daemon=True).start()

    def _prepara_in_sottofondo(self, misure):
        try:
            for m in misure:
                self.client.publish(self.argomento, json.dumps(m), qos=1)
                time.sleep(0.08)
            time.sleep(ATTESA_DATABASE_S)
            normalita.impara(self.imp, NOME_EDIFICIO, STORICO_MISURE * STORICO_PASSO_S / 3600)
            foto = normalita.carica_fotografia()["edifici"][NOME_EDIFICIO]
            f = foto["freq"]
            if f and f["affidabile"] and foto["roll"]:
                self.coda.put(("registro", f"Fotografia fatta: {f['normale']} Hz, {foto['roll']['normale']} gradi. "
                                           "Se gemello.py e' acceso la usa da subito; altrimenti accendilo ora."))
            else:
                self.coda.put(("registro", f"La fotografia non e' completa: {foto['note']}. Riprova tra qualche secondo."))
        except Exception as errore:                  # la finestra deve restare aperta e dire che cosa e' successo
            self.coda.put(("registro", f"Preparazione non riuscita: {type(errore).__name__}: {errore}"))
        self.coda.put(("preparato", None))

    # ---------- l'allenamento ----------
    def allena(self):
        if self.allenamento_in_corso:
            return
        if not self.client.is_connected():
            self.scrivi("Prima deve esserci il collegamento al broker.")
            return
        if self.gemello_acceso:
            self.scrivi("ALLENAMENTO: prima spegni gemello.py (Ctrl+C). Gli esempi sono datati nel passato e il gemello "
                        "li prenderebbe per eventi veri di adesso.")
            return
        try:
            per_tipo = max(5, min(40, int(self.var_esempi.get())))
        except (tk.TclError, ValueError):
            per_tipo = ESEMPI_PER_TIPO
        self.allenamento_in_corso = True
        self.bottone_allena.configure(state="disabled")
        self.testo_allena.configure(text="Preparo gli eventi (qualche decina di secondi)...")
        threading.Thread(target=self._allena_in_sottofondo, args=(per_tipo,), daemon=True).start()

    def _allena_in_sottofondo(self, per_tipo):
        import esempi
        try:
            eventi = eventi_allenamento(per_tipo)
            piano = piano_allenamento(eventi, adesso())
            mandati, deboli = 0, 0
            for i, (e, partenza) in enumerate(piano):
                if not e["messaggi"]:
                    deboli += 1
                    continue
                prima = None
                for secondi, tipo_msg, riassunto in e["messaggi"]:
                    ora = partenza + timedelta(seconds=secondi)
                    m = self.edificio.messaggio_evento(tipo_msg, riassunto, ora)
                    self.client.publish(self.argomento, json.dumps(m), qos=1)
                    prima = prima or ora
                    mandati += 1
                    time.sleep(0.03)
                esempi.aggiungi_prova(esempi.FILE_PROVE, partenza, prima + timedelta(seconds=5), {NOME_EDIFICIO},
                                      e["etichetta"], e["sessione"], f"virtuale {e['info'].get('variante', '')}".strip())
                if i % 10 == 0:
                    self.coda.put(("allena", f"Mandati {i + 1} eventi su {len(piano)}..."))
            testo = (f"Fatto: {len(piano) - deboli} eventi ({mandati} messaggi) in {esempi.FILE_PROVE.name}; {deboli} troppo deboli "
                     "per far scattare il nodo. Ora, dal Prompt dei comandi:  esempi.py raccogli simulati  poi  classificatore.py addestra")
            self.coda.put(("registro", "ALLENAMENTO: " + testo))
            self.coda.put(("allena", testo))
        except Exception as errore:
            self.coda.put(("registro", f"Allenamento non riuscito: {type(errore).__name__}: {errore}"))
            self.coda.put(("allena", "Non riuscito: guarda il registro."))
        self.coda.put(("allenato", None))

    # ---------- il battito: 5 volte al secondo ----------
    def battito(self):
        self._leggi_coda()
        collegato = self.client.is_connected()
        testo = "Broker: collegato" if collegato else "Broker: NON collegato, riprovo..."
        if self.gemello_acceso is not None:
            testo += " | gemello.py: " + ("acceso" if self.gemello_acceso else "SPENTO")
        modo = " | sorveglianza RINFORZATA" if self.edificio.rinforzato() else ""
        self.etichetta_collegamento.configure(text=testo + modo + "  |  dati simulati (edificio C)")

        self._avanza_simulazione(collegato)

        ora = adesso()
        spento = self.var_spento.get()
        in_evento = self.nodo_sim.campanello.in_evento
        if collegato and not spento and not in_evento and not self.preparazione_in_corso:
            if self.prossimo_invio is None or ora >= self.prossimo_invio:
                self._manda_periodico(ora)
            elif (self.prossimo_invio - ora).total_seconds() > self._periodo():
                self.prossimo_invio = ora + timedelta(seconds=self._periodo())   # "veloce" o "rinforzato" valgono da subito
        self.root.after(200, self.battito)

    def _avanza_simulazione(self, collegato):
        """Suona le letture della finestra in corso; a finestra finita manda i messaggi di evento e ne prepara un'altra."""
        adesso_s = time.monotonic()
        if self.finestra_corrente is None:
            self._nuova_finestra(adesso_s)
        letture, riassunto, messaggi, inizio = self.finestra_corrente
        da_mostrare = min(len(letture), int((adesso_s - inizio) / vb.DURATA_FINESTRA_S * len(letture)))
        passo = vb.LETTURE_AL_SECONDO // PUNTI_AL_SECONDO
        while self.mostrate + passo <= da_mostrare:
            pezzo = letture[self.mostrate: self.mostrate + passo]
            self.orologio_grafico += passo / vb.LETTURE_AL_SECONDO
            self.punti.append((self.orologio_grafico, float(pezzo.max())))
            self.mostrate += passo
        ultimo = max((v for _, v in list(self.punti)[-4:]), default=0.0)
        self._disegna_palazzo(ultimo)
        if adesso_s - inizio >= vb.DURATA_FINESTRA_S:
            self._chiudi_finestra(riassunto, messaggi, collegato)
            self._nuova_finestra(adesso_s)

    def _nuova_finestra(self, adesso_s):
        self.nodo_sim.campanello.rinforzato = self.edificio.rinforzato()
        acc, riassunto, messaggi = self.nodo_sim.prossima_finestra(self.edificio.frequenza())
        riposo = acc.mean(axis=0)
        distanza = np.sqrt(np.sum((acc - riposo) ** 2, axis=1))      # quanto si allontana dal riposo (3 assi), m/s2
        self.finestra_corrente = (distanza, riassunto, messaggi, adesso_s)
        self.mostrate = 0

    def _chiudi_finestra(self, riassunto, messaggi, collegato):
        self.ultima_finestra = riassunto
        if not self.nodo_sim.campanello.in_evento and not messaggi:          # finestra tranquilla: va nel "sto bene"
            a = self.aggregato_quiete or vb.Campanello._nuovo()
            vb.Campanello()._aggiungi(a, riassunto, False)
            self.aggregato_quiete = a
        spento = self.var_spento.get()
        for tipo_msg, r in messaggi:
            if collegato and not spento:
                m = self.edificio.messaggio_evento(tipo_msg, r)
                self._pubblica(m)
                self.ultimo_inviato = m
            nome = self.scenario_in_corso or "vibrazione"
            if tipo_msg == "inizio_evento":
                self.scrivi(f"EVENTO: il nodo ha superato la soglia ({r['rms']:.3f} > {self.nodo_sim.campanello.soglia():.3f} m/s2): "
                            f"messaggio di inizio evento.")
            elif tipo_msg == "aggiornamento":
                self.scrivi(f"Evento lungo: messaggio di aggiornamento (RMS {r['rms']:.3f} m/s2).")
            else:
                self.scrivi(f"FINE EVENTO ({nome}): 30 s di calma. Durata {r['durata_s']} s, picco {r['picco']:.2f} m/s2. "
                            "Il gemello ora chiede al classificatore che cos'era.")
                self.scenario_in_corso = None
                self.prossimo_invio = adesso() + timedelta(seconds=self._periodo())

    def _manda_periodico(self, ora):
        a = self.aggregato_quiete
        riassunto = vb.Campanello.riassunto(a) if a and a["n"] else None
        self.aggregato_quiete = None
        m = self.edificio.periodico(ora, riassunto)
        self._pubblica(m)
        self.ultimo_inviato = m
        modo = "  [rinforzato]" if m["stato"]["rinforzato"] else ""
        self.scrivi(f"n.{m['seq']} sto bene: {m['freq']} Hz, roll {m['roll']} gradi, {m['temp']} °C{modo}")
        self.prossimo_invio = ora + timedelta(seconds=self._periodo())
        self._aggiorna_scenario()

    def _periodo(self):
        """Il piu' corto tra: il periodo normale, "Invio veloce" e la sorveglianza rinforzata."""
        periodi = [self.periodo_s]
        if self.var_veloce.get():
            periodi.append(PERIODO_VELOCE_S)
        if self.edificio.rinforzato():
            periodi.append(PERIODO_RINF_S)
        return min(periodi)

    def _leggi_coda(self):
        while True:
            try:
                tipo, dato = self.coda.get_nowait()
            except queue.Empty:
                return
            if tipo == "registro":
                self.scrivi(dato)
            elif tipo == "preparato":
                self.preparazione_in_corso = False
                self.bottone_prepara.configure(state="normal")
                self.prossimo_invio = None
            elif tipo == "allena":
                self.testo_allena.configure(text=dato)
            elif tipo == "allenato":
                self.allenamento_in_corso = False
                self.bottone_allena.configure(state="normal")
            elif tipo == "gemello":
                self._dal_gemello(dato)
            elif tipo == "programma":
                self.gemello_acceso = dato
            elif tipo == "comando":
                self.comando(dato)

    def _dal_gemello(self, dato):
        salute = dato.get("salute", {})
        vecchio = self.riquadro_vero[0].cget("text")
        self._mostra_voto(self.riquadro_vero, salute.get("stato", "sconosciuto"), salute.get("motivo", ""))
        nuovo = self.riquadro_vero[0].cget("text")
        if vecchio != nuovo and vecchio != "-":
            self.scrivi(f"VOTO DEL GEMELLO: {nuovo.lower()}: {salute.get('motivo', '')}")
        e = dato.get("ultimo_evento") or {}
        tipo, sicurezza = e.get("tipo"), e.get("sicurezza")
        if tipo:
            testo = "NON RICONOSCIUTO" if tipo == "non_riconosciuto" else tipo.upper()
            colore = ("#EEEDEA", "#444441") if tipo == "non_riconosciuto" else ("#EEEDFE", "#3C3489")
            prima = self.testo_tipo.cget("text")
            self.testo_tipo.configure(text=testo, bg=colore[0], fg=colore[1])
            dettaglio = f"sicurezza {sicurezza:.0%}" if isinstance(sicurezza, (int, float)) else ""
            if tipo == "non_riconosciuto":
                dettaglio += " (sotto la soglia: non tira a indovinare)"
            self.testo_tipo_dettaglio.configure(text=dettaglio)
            if prima != testo:
                self.scrivi(f"IL CLASSIFICATORE DICE: {testo.lower()} ({dettaglio}).")

    # ---------- i disegni ----------
    def _disegna_palazzo(self, vibrazione):
        c = self.disegno
        c.delete("all")
        e = self.edificio
        soglia = self.nodo_sim.campanello.soglia()
        trema = vibrazione > soglia
        dx = random.uniform(-1, 1) * min(7.0, 3.0 * vibrazione / max(soglia, 1e-6)) if trema else 0.0
        inclina = math.tan(math.radians(e.inclinazione() * 8))        # l'inclinazione si vede, esagerata 8 volte
        c.create_rectangle(10, 300, 260, 312, fill="#D3D1C7", outline="")
        c.create_text(135, 322, text="terreno", fill=TESTO_GRAFICO, font=("Segoe UI", 8))
        base_y, alto_y, sx, dx_base = 300, 70, 75, 195
        sposta = lambda y: dx * (base_y - y) / (base_y - alto_y) + inclina * (base_y - y)
        punti = [sx + sposta(base_y), base_y, dx_base + sposta(base_y), base_y, dx_base + sposta(alto_y), alto_y, sx + sposta(alto_y), alto_y]
        c.create_polygon(punti, fill="#F1EFE8", outline="#888780", width=2)
        for piano in range(5):
            y = alto_y + 14 + piano * 44
            for x in (90, 125, 160):
                xx = x + sposta(y)
                c.create_rectangle(xx, y, xx + 20, y + 22, fill="#B5D4F4", outline="#888780")
        if e.danno_pct > 0:                                            # le crepe: piu' danno, piu' crepe
            for k in range(min(6, 1 + int(e.danno_pct / 4))):
                y = 120 + k * 28
                x0 = 100 + (k % 3) * 22 + sposta(y)
                c.create_line(x0, y, x0 + 8, y + 9, x0 + 3, y + 17, x0 + 12, y + 26, fill="#A32D2D", width=2)
        xs, ys = 135 + sposta(alto_y), alto_y - 10
        colore = "#E24B4A" if trema else "#1D9E75"
        c.create_oval(xs - 8, ys - 8, xs + 8, ys + 8, fill=colore, outline="")
        c.create_text(xs + 34, ys, text="nodo 3", fill=TESTO_GRAFICO, font=("Segoe UI", 8))
        if self.nodo_sim.campanello.in_evento:
            c.create_text(135, 22, text="EVENTO IN CORSO", fill="#A32D2D", font=("Segoe UI", 12, "bold"))
            if self.scenario_in_corso:
                c.create_text(135, 42, text=self.scenario_in_corso.lower(), fill=TESTO_GRAFICO, font=("Segoe UI", 9))
        else:
            c.create_text(135, 22, text="calmo", fill="#085041", font=("Segoe UI", 12, "bold"))
        if e.danno_pct > 0 or abs(e.inclinazione()) > 0.01:
            c.create_text(135, 338, text=f"danno -{e.danno_pct:g}%  ·  inclinazione {e.inclinazione():+.2f}° (disegno x8)",
                          fill=TESTO_GRAFICO, font=("Segoe UI", 8))


def finestra_nitida():
    """Su Windows con lo schermo ingrandito la finestra verrebbe sfocata. Se non si riesce, pazienza: funziona lo stesso."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def main():
    imp = leggi_impostazioni()
    edifici = leggi_edifici(imp)
    if NOME_EDIFICIO not in edifici:
        raise SystemExit("In impostazioni.ini manca [edificio C] con nodo = 3 (la sezione e' in impostazioni_esempio.ini).")
    nodo = edifici[NOME_EDIFICIO]["nodo"]
    argomento_comandi = f"shm/virtuale/comandi/{nodo}"   # lo stesso di rinforzo.argomento_comandi() per l'edificio virtuale

    client, indirizzo, porta = nuovo_client_mqtt(imp, "nodo-virtuale")
    finestra_nitida()
    root = tk.Tk()
    finestra = Finestra(root, imp, client, nodo)

    def collegato(client, userdata, flags, reason_code, properties):
        client.subscribe([(f"shm/gemelli/{NOME_EDIFICIO}", 1), ("shm/analisi/stato", 1), (argomento_comandi, 1)])

    def messaggio(client, userdata, msg):
        try:
            dati = json.loads(msg.payload)
        except ValueError:
            return
        if msg.topic == argomento_comandi:
            finestra.coda.put(("comando", dati))       # la finestra si tocca solo dal suo filo: passa dalla coda
        elif msg.topic == "shm/analisi/stato":
            finestra.coda.put(("programma", bool(dati.get("online"))))
        else:
            finestra.coda.put(("gemello", dati))

    client.on_connect = collegato
    client.on_message = messaggio
    client.connect_async(indirizzo, porta)
    client.loop_start()
    finestra.scrivi("Edificio C acceso. La prima volta premi «Prepara C», poi accendi gemello.py.")
    finestra.battito()
    try:
        root.mainloop()
    finally:
        try:
            finestra.spegni_scena()                    # se la finestra si chiude durante la scena, il terremoto finto si spegne
        except tk.TclError:
            pass
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
