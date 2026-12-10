"""SHM-Sync - Gli scenari di prova: due edifici virtuali che "recitano" i casi che il sistema deve gestire.

A che cosa serve: per ogni caso (danno, falso allarme, terremoto, camion, guasti, temperatura...) si sa in anticipo che cosa
DEVE arrivare su Telegram. Si lancia lo scenario, si guarda il telefono e si controlla che arrivi esattamente quello.

Gli edifici "Prova 1" (P1, nodo 11) e "Prova 2" (P2, nodo 12) sono virtuali come C (sensore "simulato" in impostazioni.ini):
i loro messaggi hanno "simulato": true. Tutto il resto (broker, database, gemello.py, voto, rinforzo, Telegram) e' quello vero.

Uso, dalla cartella python di SHM-Sync (con gemello.py acceso in un'altra finestra):
  .venv\\Scripts\\python scenari.py          il MOTORE: fa vivere P1 e P2 (sani, una misura ogni 10 s), risponde ai comandi
                                            come un nodo vero e aspetta gli scenari. Lo si lascia acceso; Ctrl+C per fermarlo.
  .venv\\Scripts\\python scenari.py lista    l'elenco degli scenari
  .venv\\Scripts\\python scenari.py 3        chiede al motore acceso di eseguire lo scenario 3 (si puo' anche scrivere 3 + Invio
                                            nella finestra del motore)

Ogni scenario: rifa' la fotografia da sano degli edifici che usa (calcolata qui, senza il database: cosi' parte pulito),
stampa che cosa deve succedere, recita la storia, alla fine rimette gli edifici sani.
Scenari 6 e 7: accendono per qualche minuto l'INGV DI PROVA (confronto.FILE_INGV_PROVA), che vale solo per gruppi di
edifici tutti virtuali: A e B veri non lo vedono mai.
Quando le prove sono finite: fermare il motore e togliere [edificio P1] e [edificio P2] da impostazioni.ini, altrimenti
P1 e P2 risultano "muti".
"""
import json
import random
import math
import sys
import threading
import time
import uuid
from datetime import timedelta

import normalita
import nodo_virtuale as nv
from collegamenti import adesso, leggi_edifici, leggi_impostazioni, nuovo_client_mqtt, ora_testo
from confronto import FILE_INGV_PROVA

ARGOMENTO_SCENARIO = "shm/prova/scenario"      # qui "scenari.py 3" chiede al motore lo scenario 3
ARGOMENTO_RISPOSTA = "shm/prova/risposta"      # e qui il motore risponde
PERIODO_S = 10                                 # una misura ogni 10 s: ogni caso dura minuti, non ore
ATTESA_FOTOGRAFIA_S = 20                       # gemello.py rilegge normalita.json ogni 10 s
EDIFICI_PROVA = ("P1", "P2")

# Le vibrazioni degli scenari: numeri fissi, scritti a mano. (Dal 02/12 il picco non conta piu' nel voto.)
# (Il nodo virtuale C invece le calcola dalla fisica, con vibrazioni.py:
# qui restano fisse perche' ogni scenario deve dare sempre lo stesso risultato.)
CALMA_S = 30                                   # come il nodo vero: l'evento si chiude dopo 30 s di calma
EVENTI = {
    "colpetto": {"rms": 0.15, "picco": 0.9, "durata_s": 5, "sopra": 30,
                 "bande": {"lenta": 0.02, "media": 0.05, "veloce": 0.07, "molto_veloce": 0.04}},
    "scossa": {"rms": 0.9, "picco": 8.0, "durata_s": 15, "sopra": 80,
               "bande": {"lenta": 0.35, "media": 0.25, "veloce": 0.2, "molto_veloce": 0.1}},
    "camion": {"rms": 0.35, "picco": 1.6, "durata_s": 12, "sopra": 60,
               "bande": {"lenta": 0.10, "media": 0.15, "veloce": 0.08, "molto_veloce": 0.04}},
    "terremoto": {"rms": 0.8, "picco": 2.5, "durata_s": 20, "sopra": 85,
                  "bande": {"lenta": 0.40, "media": 0.25, "veloce": 0.10, "molto_veloce": 0.03}},
    "lavori": {"rms": 0.25, "picco": 1.2, "durata_s": 25, "sopra": 50,
               "bande": {"lenta": 0.03, "media": 0.06, "veloce": 0.12, "molto_veloce": 0.10}},
    "colpo": {"rms": 0.5, "picco": 5.0, "durata_s": 3, "sopra": 20,
              "bande": {"lenta": 0.05, "media": 0.10, "veloce": 0.15, "molto_veloce": 0.12}},
}


class Edificio(nv.EdificioVirtuale):
    """L'edificio virtuale di nodo_virtuale, con quattro cose in piu' per gli scenari."""

    def ripara(self):
        super().ripara()
        self.muto = False             # il nodo non manda piu' niente
        self.temp_guasta = False      # la temperatura non arriva (temp null, "temp_non_valida")
        self.strana_pct = None        # la PROSSIMA misura avra' questo calo di frequenza, poi torna com'era
        self.ogni_misura = None       # funzione(edificio, secondi dall'inizio) chiamata prima di ogni misura

    def _ritocca(self, m):
        if self.temp_guasta:
            m["temp"] = None
            m["stato"]["temp_non_valida"] = True
        return m

    def periodico(self, ora=None):
        if self.strana_pct is None:
            return self._ritocca(super().periodico(ora))
        vero, self.danno_pct = self.danno_pct, self.strana_pct
        try:
            return self._ritocca(super().periodico(ora))
        finally:
            self.danno_pct, self.strana_pct = vero, None

    def _evento(self, tipo, tipo_evento, ora, inizio):
        """Un messaggio d'evento con i numeri fissi di EVENTI (un po' di rumore, come prima) e la frequenza della struttura."""
        e = EVENTI[tipo_evento]
        rms = e["rms"] if inizio else e["rms"] * 0.5
        riassunto = {"rms": random.gauss(rms, rms * 0.03), "picco": random.gauss(e["picco"], e["picco"] * 0.05),
                     "bande": e["bande"], "sopra_soglia_pct": e["sopra"] if inizio else e["sopra"] // 2,
                     "durata_s": 0 if inizio else e["durata_s"],
                     "freq": self.frequenza(self.temperatura()) + random.gauss(0, 0.015)}
        return self._ritocca(self.messaggio_evento(tipo, riassunto, ora))

    def inizio_evento(self, tipo_evento, ora=None, danno_pct=None):
        """danno_pct: la frequenza "sporcata" durante la vibrazione (solo in questo messaggio)."""
        if danno_pct is None:
            return self._evento("inizio_evento", tipo_evento, ora, True)
        vero, self.danno_pct = self.danno_pct, danno_pct
        try:
            return self._evento("inizio_evento", tipo_evento, ora, True)
        finally:
            self.danno_pct = vero

    def fine_evento(self, tipo_evento, ora=None):
        return self._evento("fine_evento", tipo_evento, ora, False)


# ===================== GLI SCENARI =====================
# Ogni passo: (secondi dall'inizio, che cosa succede in parole, funzione(motore)).

def imposta(ed, **valori):
    def f(m):
        for k, v in valori.items():
            setattr(m.edifici[ed], k, v)
    return f


def evento(*eds, tipo, danno_pct=None):
    def f(m):
        for i, ed in enumerate(eds):
            m.evento(ed, tipo, danno_pct if i == 0 else None)
    return f


def cresce(ed, gradi_per_misura, fino_a=None):
    """L'inclinazione cresce un poco a ogni misura (cedimento, assestamento), eventualmente fino a un limite."""
    def passo(e, secondi):
        if fino_a is None or e.inclina_gradi < fino_a:
            e.inclina_gradi += gradi_per_misura
    return imposta(ed, ogni_misura=passo)


def sole(ed, periodo_s=360, caldo=5.0, gradi=0.08):
    """Un "giorno" accelerato: il sole scalda un lato, l'edificio si piega un poco e torna (e la temperatura sale e scende)."""
    def passo(e, secondi):
        fase = math.sin(2 * math.pi * secondi / periodo_s)
        e.caldo_gradi = caldo * fase
        e.inclina_gradi = gradi * fase
    return imposta(ed, ogni_misura=passo)


def alterna(ed, pct):
    """Una misura strana si e una no."""
    def passo(e, secondi):
        e.n_alterna = getattr(e, "n_alterna", 0) + 1
        if e.n_alterna % 2:
            e.strana_pct = pct
    return imposta(ed, ogni_misura=passo)


# Dal 02/12 (normalita.py): il voto cambia solo dopo 3 misure di fila, anche per tornare sano. P1 e P2 mandano una misura
# ogni 10 s, quindi "3 di fila" = circa 30 s. Il verdetto arriva circa 3,5 minuti dopo l'inizio del rinforzo (2 minuti
# piu' il margine di 1,5 periodi del gemello, [dati] periodico_s = 60).
DI_NUOVO_SANO = "quando lo rimetto sano: Di nuovo SANO dopo circa 30 s (3 misure normali di fila)"

SCENARI = {
    1: {"titolo": "Danno improvviso", "edifici": ["P1"], "durata_s": 300,
        "passi": [(0, "la frequenza di Prova 1 cala del 12% e resta", imposta("P1", danno_pct=12))],
        "atteso": ["subito NIENTE (alla prima misura parte il rinforzo, in silenzio)",
                   "dopo circa 30 s (3 misure di fila): ALLARME (rosso) Prova 1, frequenza circa -12%, con cosa vuol dire e cosa controllare",
                   "a fine rinforzo NIENTE: l'allarme e' gia' stato detto e non si ripete",
                   DI_NUOVO_SANO]},
    2: {"titolo": "Edificio che si piega", "edifici": ["P1"], "durata_s": 300,
        "passi": [(0, "Prova 1 si inclina di 1,5 gradi e resta", imposta("P1", inclina_gradi=1.5))],
        "atteso": ["dopo circa 30 s (3 misure di fila): ALLARME (rosso) Prova 1, inclinazione spostata di circa 1,5 gradi",
                   "nessun rinforzo (l'inclinazione non ne ha bisogno), nessun verdetto", DI_NUOVO_SANO]},
    3: {"titolo": "Falso allarme (una misura strana)", "edifici": ["P1"], "durata_s": 300,
        "passi": [(0, "UNA misura di Prova 1 a -7%, poi tutto normale", imposta("P1", strana_pct=7))],
        "atteso": ["NIENTE su Telegram, per tutto lo scenario",
                   "nella finestra di gemello.py: POSSIBILE DANNO ... in silenzio, poi 'verdetto ... niente su Telegram'"]},
    4: {"titolo": "Danno moderato", "edifici": ["P1"], "durata_s": 300,
        "passi": [(0, "la frequenza di Prova 1 cala del 7% e resta", imposta("P1", danno_pct=7))],
        "atteso": ["all'inizio NIENTE (rinforzo in silenzio: l'ATTENZIONE aspetta la fine)",
                   "dopo circa 3 minuti e mezzo: ATTENZIONE (giallo) Prova 1, frequenza circa -7%, 'Confermata dopo 2 minuti di misure più fitte'",
                   "nessun ALLARME (siamo sotto il -10%)", DI_NUOVO_SANO]},
    # Il numero 5 non c'e': era il "cedimento lento", che serviva alla tendenza, non piu' usata dal voto (normalita.py).
    6: {"titolo": "Terremoto senza danni", "edifici": ["P1", "P2"], "durata_s": 330, "ingv": True,
        "passi": [(0, "Prova 1 e Prova 2 vibrano insieme (terremoto, picco 2,5 m/s2)", evento("P1", "P2", tipo="terremoto"))],
        "atteso": ["dopo pochi secondi: TERREMOTO sentito da Prova 1, Prova 2 (INGV DI PROVA, magnitudo 3,8 a 25 km)",
                   "dopo circa 1 minuto (fine della vibrazione): Rinforzo dopo il terremoto",
                   "dopo circa 4 minuti: Verdetto dopo il terremoto: nessun segno di danno per tutti e due"]},
    7: {"titolo": "Terremoto con danno", "edifici": ["P1", "P2"], "durata_s": 360, "ingv": True,
        "passi": [(0, "Prova 1 e Prova 2 vibrano insieme (terremoto)", evento("P1", "P2", tipo="terremoto")),
                  (55, "dopo la scossa la frequenza di Prova 1 e' calata del 12%", imposta("P1", danno_pct=12))],
        "atteso": ["dopo pochi secondi: TERREMOTO sentito da Prova 1, Prova 2 (INGV DI PROVA)",
                   "dopo circa 1 minuto: Rinforzo dopo il terremoto",
                   "circa 30 s dopo il calo: ALLARME (rosso) Prova 1, frequenza circa -12%",
                   "dopo circa 4 minuti: Verdetto dopo il terremoto: Prova 1 ALLARME (già segnalato), Prova 2 nessun segno di danno",
                   DI_NUOVO_SANO + " (Prova 1)"]},
    8: {"titolo": "Camion (vibrazione comune senza terremoto)", "edifici": ["P1", "P2"], "durata_s": 300,
        "passi": [(0, "Prova 1 e Prova 2 vibrano insieme (camion)", evento("P1", "P2", tipo="camion"))],
        "atteso": ["NIENTE su Telegram", "con /ultimi: un evento comune, INGV nessun terremoto",
                   "nella finestra di gemello.py: EVENTO COMUNE, rinforzo di P1 e P2, verdetto senza messaggio"]},
    9: {"titolo": "Lavori in un edificio (evento locale)", "edifici": ["P1"], "durata_s": 120,
        "passi": [(0, "solo Prova 1 vibra (lavori)", evento("P1", tipo="lavori"))],
        "atteso": ["NIENTE su Telegram", "nella finestra di gemello.py: [P1] evento locale"]},
    10: {"titolo": "Colpo forte", "edifici": ["P2"], "durata_s": 120,
         "passi": [(0, "Prova 2 riceve un colpo da 5 m/s2", evento("P2", tipo="colpo"))],
         "atteso": ["NIENTE su Telegram: un colpo da solo non e' un danno (se avesse fatto danni, lo direbbero frequenza e inclinazione)",
                    "nella finestra di gemello.py: [P2] evento locale; il picco si vede in Grafana"]},
    11: {"titolo": "Nodo muto", "edifici": ["P1"], "durata_s": 330,
         "passi": [(0, "il nodo di Prova 1 smette di mandare", imposta("P1", muto=True)),
                   (240, "il nodo di Prova 1 riprende", imposta("P1", muto=False))],
         "atteso": ["dopo circa 2 minuti e mezzo (2,5 periodi di silenzio): PROBLEMA TECNICO Prova 1, il nodo tace",
                    "il voto diventa 'sconosciuto' (non posso giudicare), nessun ATTENZIONE",
                    "subito dopo la ripresa: Problema tecnico RISOLTO Prova 1, il nodo è di nuovo acceso"]},
    12: {"titolo": "Sensore guasto", "edifici": ["P1"], "durata_s": 200,
         "passi": [(0, "il sensore di Prova 1 segnala un errore", imposta("P1", errore_sensore=True)),
                   (120, "il sensore di Prova 1 torna a posto", imposta("P1", errore_sensore=False))],
         "atteso": ["dopo circa 30 s (3 messaggi di fila): PROBLEMA TECNICO Prova 1, il sensore segnala un errore",
                    "il voto diventa 'sconosciuto' (non posso giudicare), nessun ATTENZIONE",
                    "circa 30 s dopo la riparazione: Problema tecnico RISOLTO Prova 1, il sensore funziona di nuovo"]},
    13: {"titolo": "Caldo (la correzione per la temperatura)", "edifici": ["P1"], "durata_s": 240,
         "passi": [(0, "fa 8 gradi piu' caldo: la frequenza cala solo per il caldo (circa -2,4%)", imposta("P1", caldo_gradi=8))],
         "atteso": ["NIENTE su Telegram: Prova 1 resta sano (la correzione per la temperatura funziona)"]},
    14: {"titolo": "Voto ballerino", "edifici": ["P1"], "durata_s": 360,
         "passi": [(0, "una misura di Prova 1 a -7% si' e una no", alterna("P1", 7)),
                   (240, "le misure tornano tutte normali", imposta("P1", ogni_misura=None))],
         "atteso": ["NIENTE su Telegram: le misure strane non sono mai 3 di fila, il voto resta sano",
                    "nella finestra di gemello.py: rinforzi in silenzio (con il freno), verdetti senza messaggio"]},
    15: {"titolo": "Riparazione (/riparato)", "edifici": ["P1"], "durata_s": 600,
         "passi": [(0, "la frequenza di Prova 1 cala del 12% e resta", imposta("P1", danno_pct=12)),
                   (60, "ADESSO scrivi su Telegram:  /riparato P1  e poi  /riparato P1 si", lambda m: None)],
         "atteso": ["dopo circa 30 s: ALLARME Prova 1", "con /riparato P1: la richiesta di conferma; con /riparato P1 si: in taratura",
                    "dopo circa 2 minuti: Nuova normalita' Prova 1, frequenza circa 88% di prima",
                    "nessun verdetto: l'allarme e' gia' stato detto (e in taratura non si giudica)"]},
    16: {"titolo": "Camion che sporca la frequenza", "edifici": ["P1", "P2"], "durata_s": 330,
         "passi": [(0, "Prova 1 e Prova 2 vibrano insieme (camion); durante la vibrazione la frequenza di P1 esce -15%",
                    evento("P1", "P2", tipo="camion", danno_pct=15))],
         "atteso": ["NIENTE su Telegram (una misura sporcata non basta: servono 3 di fila)",
                    "nella finestra di gemello.py: POSSIBILE DANNO ... in silenzio, EVENTO COMUNE, verdetti senza messaggio"]},
    17: {"titolo": "Danno nascosto dal freddo", "edifici": ["P1"], "durata_s": 300,
         "passi": [(0, "fa 10 gradi piu' freddo (la frequenza salirebbe del 3%) e c'e' un danno del 6%",
                    imposta("P1", caldo_gradi=-10, danno_pct=6))],
         "atteso": ["all'inizio niente (rinforzo in silenzio)",
                    "dopo circa 3 minuti e mezzo: ATTENZIONE Prova 1, frequenza circa -6% (senza correzione sembrerebbe -3%), confermata",
                    DI_NUOVO_SANO]},
    18: {"titolo": "Sole sull'edificio (ciclo giorno/notte accelerato)", "edifici": ["P1"], "durata_s": 900,
         "passi": [(0, "un 'giorno' ogni 6 minuti: +-5 gradi e +-0,08 gradi d'inclinazione", sole("P1"))],
         "atteso": ["niente su Telegram: +-0,08 gradi restano sotto la soglia d'attenzione (0,3 gradi)"]},
    19: {"titolo": "Gelo (la frequenza sale)", "edifici": ["P1"], "durata_s": 240,
         "passi": [(0, "la frequenza di Prova 1 SALE del 5%", imposta("P1", danno_pct=-5))],
         "atteso": ["NIENTE su Telegram (conta solo un calo)"]},
    20: {"titolo": "Neve sul tetto (peso, non danno)", "edifici": ["P1"], "durata_s": 420,
         "passi": [(0, "il peso della neve abbassa la frequenza del 6%", imposta("P1", danno_pct=6)),
                   (300, "la neve si scioglie: la frequenza torna normale", imposta("P1", danno_pct=0))],
         "atteso": ["dopo circa 3 minuti e mezzo: ATTENZIONE Prova 1, confermata (il sistema NON distingue il peso da un danno: limite vero)",
                    "circa 30 s dopo lo scioglimento: Di nuovo SANO Prova 1"]},
    21: {"titolo": "La temperatura non arriva", "edifici": ["P1"], "durata_s": 300,
         "passi": [(0, "il sensore di temperatura non manda piu' niente, e intanto fa 6 gradi piu' caldo",
                    imposta("P1", temp_guasta=True, caldo_gradi=6))],
         "atteso": ["NIENTE su Telegram: si usa l'ultima temperatura valida, la frequenza cala solo dell'1,8% (sotto il 5%)"]},
    22: {"titolo": "Assestamento (si inclina e poi si ferma)", "edifici": ["P1"], "durata_s": 480,
         "passi": [(0, "Prova 1 si inclina di 0,01 gradi a misura, fino a 0,45 gradi, poi si ferma", cresce("P1", 0.01, 0.45))],
         "atteso": ["dopo circa 5 minuti e mezzo (0,3 gradi, poi 3 misure di fila): ATTENZIONE Prova 1, inclinazione circa 0,32 gradi",
                    "nessun rinforzo e nessun ALLARME (resta sotto 1 grado)", DI_NUOVO_SANO]},
}


# ===================== IL MOTORE =====================

class Motore:
    def __init__(self, imp, client, info):
        self.imp, self.client, self.info = imp, client, info
        self.quali = imp.get("dati", "quali", fallback="misti").strip()
        self.edifici = {ed: Edificio(info[ed]["nodo"]) for ed in EDIFICI_PROVA}
        self.per_nodo = {e.nodo: ed for ed, e in self.edifici.items()}
        self.prossimo = {ed: None for ed in EDIFICI_PROVA}
        self.evento_aperto = {ed: None for ed in EDIFICI_PROVA}      # (tipo, quando chiuderlo)
        self.passi, self.scenario, self.inizio, self.fine = [], None, None, None
        self.voti = {}
        self.numero_comando = 0
        self.blocco = threading.Lock()

    def scrivi(self, testo):
        print(f"{adesso().astimezone():%H:%M:%S}  {testo}", flush=True)

    def pubblica(self, ed, m):
        self.client.publish(f"shm/nodi/{self.edifici[ed].nodo}/misure", json.dumps(m), qos=1)

    # ---------- la fotografia da sano, calcolata qui (senza database) ----------
    def fotografa(self, ed):
        e = self.edifici[ed]
        righe = e.storico()                              # 60 misure da sano, con la temperatura che sale e scende
        foto = normalita.fotografa(righe, normalita.leggi_soglie(self.imp))
        foto.update(nodo=e.nodo, creata=ora_testo(), ore=0.0)   # ore 0: la fotografia e' di adesso
        tutto = normalita.carica_fotografia() or {"v": 1, "creata": ora_testo(), "dati": self.quali, "ore": 0.0, "edifici": {}}
        tutto["edifici"][ed] = foto
        normalita.FILE_NORMALITA.write_text(json.dumps(tutto, indent=2, ensure_ascii=False), encoding="utf-8")

    # ---------- eventi e comandi ----------
    def evento(self, ed, tipo, danno_pct=None):
        e = self.edifici[ed]
        if e.muto or self.evento_aperto[ed]:
            return
        self.pubblica(ed, e.inizio_evento(tipo, danno_pct=danno_pct))
        self.evento_aperto[ed] = (tipo, adesso() + timedelta(seconds=EVENTI[tipo]["durata_s"] + CALMA_S))

    def comando(self, nodo, dati):
        ed = self.per_nodo.get(nodo)
        if ed is None:
            return
        with self.blocco:
            e = self.edifici[ed]
            if e.muto:
                self.scrivi(f"[{ed}] comando {dati.get('cmd')} ignorato: il nodo e' muto")
                return
            esito, motivo = e.esegui(dati)
            cmd = dati.get("cmd")
            risposta = {"id": str(dati.get("id", ""))[:16], "nodo": nodo, "cmd": cmd,
                        "minuti": dati.get("minuti") if cmd == "rinforzato" else 0, "numero": self.numero_comando,
                        "esito": esito, "tentativi": 1, "ora": nv.ora_con_decimi(adesso())}
            if motivo:
                risposta["motivo"] = motivo
            self.numero_comando = (self.numero_comando + 1) % 256
            if esito == "consegnato" and not self.evento_aperto[ed]:
                self.pubblica(ed, e.periodico())             # una misura subito, come il nodo vero
                self.prossimo[ed] = adesso() + timedelta(seconds=PERIODO_S)
            self.client.publish(f"shm/esiti/{nodo}", json.dumps(risposta), qos=1)
            self.scrivi(f"[{ed}] COMANDO {cmd}{' ' + str(dati.get('minuti')) + ' min' if cmd == 'rinforzato' else ''}: {esito}")

    # ---------- gli scenari ----------
    def avvia(self, numero):
        with self.blocco:
            if self.scenario is not None:
                return f"C'e' gia' lo scenario {self.scenario} in corso: aspetta che finisca."
            s = SCENARI.get(numero)
            if s is None:
                return f"Non c'e' lo scenario {numero}: scrivi  scenari.py lista"
            for ed in s["edifici"]:
                self.edifici[ed].ripara()
                self.fotografa(ed)
            if s.get("ingv"):
                FILE_INGV_PROVA.write_text(json.dumps({"fino_a": ora_testo(adesso() + timedelta(minutes=12)),
                                                       "magnitudo": 3.8, "distanza_km": 25}), encoding="utf-8")
            self.scenario = numero
            self.inizio = adesso() + timedelta(seconds=ATTESA_FOTOGRAFIA_S)
            self.fine = self.inizio + timedelta(seconds=s["durata_s"])
            self.passi = sorted([(self.inizio + timedelta(seconds=t), testo, f) for t, testo, f in s["passi"]], key=lambda p: p[0])
        righe = [f"=== SCENARIO {numero}: {s['titolo']} ({', '.join(s['edifici'])}) ===",
                 f"Fotografia da sano rifatta. Parte tra {ATTESA_FOTOGRAFIA_S} s, dura circa {s['durata_s'] // 60} minuti.",
                 "COSA DEVE SUCCEDERE:"] + [f"   - {a}" for a in s["atteso"]]
        for r in righe:
            self.scrivi(r)
        return "\n".join(righe)

    def concludi(self):
        s = SCENARI[self.scenario]
        for ed in s["edifici"]:
            self.edifici[ed].ripara()
        if s.get("ingv"):
            FILE_INGV_PROVA.unlink(missing_ok=True)
        self.scrivi(f"=== FINE SCENARIO {self.scenario}: {s['titolo']}. Edifici rimessi sani. Controlla che sia arrivato: ===")
        for a in s["atteso"]:
            self.scrivi(f"   - {a}")
        self.scenario = None

    # ---------- il battito ----------
    def battito(self):
        with self.blocco:
            ora = adesso()
            while self.passi and ora >= self.passi[0][0]:
                _, testo, f = self.passi.pop(0)
                f(self)
                self.scrivi(f">> {testo}")
            for ed, e in self.edifici.items():
                aperto = self.evento_aperto[ed]
                if aperto and ora >= aperto[1]:
                    if not e.muto:
                        self.pubblica(ed, e.fine_evento(aperto[0]))
                    self.evento_aperto[ed] = None
                    self.prossimo[ed] = ora + timedelta(seconds=PERIODO_S)
                if e.muto or self.evento_aperto[ed]:
                    continue
                if self.prossimo[ed] is None or ora >= self.prossimo[ed]:
                    if e.ogni_misura:
                        e.ogni_misura(e, (ora - self.inizio).total_seconds() if self.inizio else 0)
                    m = e.periodico(ora)
                    self.pubblica(ed, m)
                    self.prossimo[ed] = ora + timedelta(seconds=PERIODO_S)
            if self.scenario is not None and ora >= self.fine:
                self.concludi()

    def voto(self, ed, gemello):
        s = gemello.get("salute", {})
        stato = s.get("stato")
        if self.voti.get(ed) != stato:
            if ed in self.voti:
                self.scrivi(f"[{ed}] voto del gemello: {str(stato).upper()}: {s.get('motivo', '')}")
            self.voti[ed] = stato


def motore():
    imp = leggi_impostazioni()
    info = leggi_edifici(imp)
    mancano = [ed for ed in EDIFICI_PROVA if ed not in info or info[ed]["sensore_temperatura"] != "simulato"]
    if mancano:
        raise SystemExit(f"In impostazioni.ini mancano [edificio P1] e [edificio P2] con sensore_temperatura = simulato ({mancano}).")
    client, indirizzo, porta = nuovo_client_mqtt(imp, "scenari")
    m = Motore(imp, client, info)

    def collegato(client, userdata, flags, reason_code, properties):
        argomenti = [(ARGOMENTO_SCENARIO, 1)] + [(f"shm/virtuale/comandi/{info[ed]['nodo']}", 1) for ed in EDIFICI_PROVA]
        client.subscribe(argomenti + [(f"shm/gemelli/{ed}", 1) for ed in EDIFICI_PROVA])
        m.scrivi("Broker collegato.")

    def messaggio(client, userdata, msg):
        try:
            dati = json.loads(msg.payload)
        except ValueError:
            return
        parti = msg.topic.split("/")
        if msg.topic == ARGOMENTO_SCENARIO:
            testo = m.avvia(int(dati.get("numero", 0)))
            client.publish(ARGOMENTO_RISPOSTA, json.dumps({"id": dati.get("id"), "testo": testo}), qos=1)
        elif parti[1] == "virtuale":
            m.comando(int(parti[3]), dati)
        elif parti[1] == "gemelli":
            m.voto(parti[2], dati)

    client.on_connect = collegato
    client.on_message = messaggio
    client.connect_async(indirizzo, porta)
    client.loop_start()

    def tastiera():
        for riga in sys.stdin:
            riga = riga.strip()
            if riga.isdigit():
                m.avvia(int(riga))
            elif riga:
                elenco()

    threading.Thread(target=tastiera, daemon=True).start()
    m.scrivi("Motore degli scenari acceso: Prova 1 e Prova 2 sani, una misura ogni 10 s. Scrivi un numero + Invio "
             "(o  scenari.py <numero>  da un'altra finestra). Ctrl+C per fermare.")
    try:
        while True:
            m.battito()
            time.sleep(0.5)
    except KeyboardInterrupt:
        FILE_INGV_PROVA.unlink(missing_ok=True)
        m.scrivi("Motore fermato. P1 e P2 diventeranno 'muti': togli le loro sezioni da impostazioni.ini se hai finito.")
    finally:
        client.loop_stop()
        client.disconnect()


def elenco():
    print("Gli scenari (numero: titolo, edifici, durata):")
    for n, s in SCENARI.items():
        print(f"  {n:>2}: {s['titolo']}  ({', '.join(s['edifici'])}, circa {s['durata_s'] // 60} min)")


def chiedi(numero):
    """scenari.py 3: chiede al motore acceso lo scenario 3 e stampa la sua risposta."""
    imp = leggi_impostazioni()
    client, indirizzo, porta = nuovo_client_mqtt(imp, "scenari-richiesta")
    richiesta = str(uuid.uuid4())[:8]
    risposta = {}

    def collegato(client, userdata, flags, reason_code, properties):
        client.subscribe(ARGOMENTO_RISPOSTA, 1)
        client.publish(ARGOMENTO_SCENARIO, json.dumps({"numero": numero, "id": richiesta}), qos=1)

    def messaggio(client, userdata, msg):
        dati = json.loads(msg.payload)
        if dati.get("id") == richiesta:
            risposta["testo"] = dati.get("testo")

    client.on_connect = collegato
    client.on_message = messaggio
    client.connect(indirizzo, porta)
    client.loop_start()
    for _ in range(40):
        if risposta:
            break
        time.sleep(0.25)
    client.loop_stop()
    client.disconnect()
    print(risposta.get("testo") or "Il motore non risponde: e' acceso?  (.venv\\Scripts\\python scenari.py)")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        motore()
    elif sys.argv[1] == "lista":
        elenco()
    elif sys.argv[1].isdigit():
        chiedi(int(sys.argv[1]))
    else:
        raise SystemExit(__doc__)
