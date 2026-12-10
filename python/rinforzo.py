"""SHM-Sync - Il rinforzo automatico e i comandi dell'ingegnere (formato dei comandi: contratto D di INTERFACCE.md).

"Rinforzo" = sorveglianza rinforzata: per qualche minuto il nodo diventa piu' sensibile (soglia al 60%) e manda le misure piu'
spesso (demo: ogni 40 s invece che ogni minuto; uso vero: ogni minuto invece che ogni 10). Poi torna normale DA SOLO. Il programma decide solo QUANTO guardare, mai niente sull'edificio:
cosa fare lo decide l'ingegnere. Niente intelligenza artificiale generativa: sono regole fisse, sempre uguali, che si possono
spiegare e prevedere.

Le due regole:
  1. POSSIBILE DANNO IN FREQUENZA. UNA misura con la frequenza calata oltre la soglia d'attenzione (il voto la conferma solo
     dopo 3 di fila). Solo la frequenza: e' lei che dipende dalle vibrazioni, e piu' misure (anche piu' sensibili) aiutano.
     L'inclinazione no: e' una misura "ferma", basta ripeterla, e il voto la conferma con i 3 di fila (decisione del 02/12).
     -> rinforzo di quell'edificio per [rinforzo] minuti, IN SILENZIO (niente messaggio all'inizio e
        niente "attenzione" mentre si misura, lo ferma gemello.py);
     -> alla fine, il VERDETTO: se il voto e' in attenzione arriva "ATTENZIONE ... confermata dopo il rinforzo";
        se e' rientrato (sano) niente: era un disturbo, resta nel database.
        L'allarme vero (3 misure di fila oltre la soglia d'allarme) parte subito, come sempre, e il verdetto non lo ripete.
     Freno: al massimo un rinforzo automatico per edificio ogni [rinforzo] pausa_min minuti.
  2. SCOSSA. Un evento comune a piu' edifici (confronto.py). Si ASPETTA CHE FINISCA: il nodo manda "fine evento" dopo
     30 s di calma. Finito in tutti gli edifici del gruppo (o dopo attesa_fine_max_s, se una fine si perde):
     -> rinforzo di tutti gli edifici accesi, per catturare le repliche e misurare la frequenza dopo la scossa;
     -> alla fine, il verdetto edificio per edificio. Non si aspetta l'INGV: la sua risposta arriva a parte.
     Su Telegram solo se l'INGV conferma un terremoto o il verdetto trova un segno di danno non ancora detto.
     Camion, traffico, lavori, "non riconosciuto" con gli edifici come prima: rinforzo e verdetto IN SILENZIO.

L'ingegnere, da Telegram, puo' sempre fare da se': /rinforza A 10, /normale A, /misura A. Il suo rinforzo non ha verdetto:
i messaggi arrivano normali, appena il voto cambia.

Il comando parte sull'argomento shm/comandi/<nodo> (lo prende il gateway e lo trasmette via radio); per l'edificio virtuale
su shm/virtuale/comandi/<nodo> (lo prende nodo_virtuale.py: il gateway non deve tenerlo in attesa per un nodo che non esiste).
Gli esiti tornano in ogni caso su shm/esiti/<nodo>.

Questo file non parla con il broker ne' con Telegram: decide e prepara i testi. Lo collega gemello.py.
"""
import itertools
from datetime import timedelta

from avvisi import PALLINO, bello, elenco, testo_tipo_evento, testo_voto
from collegamenti import adesso

VALORI = {"minuti": 2, "pausa_min": 1, "attesa_fine_max_s": 600}   # i valori per la DEMO (uso vero: 30, 60, 600)
MINUTI_MAX = 30                     # il limite del contratto D: il gateway rifiuta di piu'
NOMI_COMANDO = {"rinforzato": "sorveglianza rinforzata", "normale": "ritorno al modo normale", "stato": "una misura subito"}


def leggi_rinforzo(imp):
    """I numeri della sezione [rinforzo] di impostazioni.ini; se una riga manca vale quello di VALORI."""
    numeri = {k: imp.getfloat("rinforzo", k, fallback=v) for k, v in VALORI.items()}
    numeri["minuti"] = max(1, min(MINUTI_MAX, int(numeri["minuti"])))
    return numeri


def e_virtuale(info):
    """L'edificio virtuale (nodo_virtuale.py) si riconosce dal sensore di temperatura "simulato" in impostazioni.ini."""
    return info.get("sensore_temperatura") == "simulato"


def argomento_comandi(info):
    return f"shm/{'virtuale/' if e_virtuale(info) else ''}comandi/{info['nodo']}"


def segno_di_danno(salute, soglie=None):
    """Il voto parla di un danno? Restituisce il perche' in parole, oppure None.
    Dal 02/12 il voto e' "attenzione" o "allarme" SOLO per frequenza e inclinazione (i problemi tecnici danno "sconosciuto"):
    basta guardare il colore."""
    if salute.get("stato") not in ("attenzione", "allarme"):
        return None
    return salute.get("motivo")


def aspetta_il_verdetto(salute, rinforzo_in_corso):
    """Vero se l'«Attenzione» di questo voto va tenuta per il verdetto, invece di mandarla subito.
    Solo se c'e' un rinforzo automatico in corso E il giallo viene SOLO dalla frequenza: e' la misura che il rinforzo
    sta controllando. Un giallo dell'inclinazione parte subito ("se si inclina, si inclina"), anche durante un rinforzo.
    L'allarme non aspetta mai."""
    livelli = salute.get("livelli") or {}
    return (rinforzo_in_corso and salute.get("stato") == "attenzione"
            and livelli.get("frequenza") == "attenzione" and livelli.get("inclinazione") != "attenzione")


def sospetto_frequenza(salute, soglie):
    """La regola 1: l'ultima frequenza e' calata oltre la soglia d'attenzione, ma il voto non l'ha ancora confermata
    (3 di fila)? Restituisce il perche' in parole, oppure None."""
    if salute.get("stato") == "sconosciuto" or (salute.get("livelli") or {}).get("frequenza", "sano") != "sano":
        return None                                       # non si puo' giudicare, o la frequenza e' gia' confermata
    scost = salute.get("scostamento_freq_pct")
    if scost is None or -scost < soglie["freq_attenzione_pct"]:
        return None
    return f"frequenza {scost:+.1f}% in una misura"


class Rinforzi:
    """Ricorda i rinforzi in corso e le scosse da aspettare. Tutte le funzioni restituiscono cosa fare: gemello.py lo fa."""

    def __init__(self, numeri, soglie, periodico_s):
        self.numeri = numeri
        self.soglie = soglie
        self.periodico_s = periodico_s
        self.in_corso = []            # [{"motivo", "edifici", "minuti", "verdetto_alle", "non_consegnati"}]
        self.ultimo_auto = {}         # edificio -> quando e' partito l'ultimo rinforzo automatico per danno
        self.scosse = []              # [{"edifici": set, "da": quando}]: eventi comuni di cui si aspetta la fine
        self.contatore = itertools.count(1)

    def nuovo_id(self, chi, ora=None):
        """L'etichetta del comando (al massimo 16 caratteri, contratto D): "auto-3-104512" o "ing-4-104530"."""
        return f"{chi}-{next(self.contatore)}-{(ora or adesso()).astimezone():%H%M%S}"

    def ricorda(self, motivo, edifici, ora=None):
        """Un rinforzo automatico e' appena partito: alla fine ci sara' il verdetto.
        Il margine di un periodo e mezzo copre l'attesa del comando (parte dopo il prossimo messaggio del nodo)."""
        ora = ora or adesso()
        attesa = self.numeri["minuti"] * 60 + 1.5 * self.periodico_s
        self.in_corso.append({"motivo": motivo, "edifici": list(edifici), "minuti": self.numeri["minuti"],
                              "verdetto_alle": ora + timedelta(seconds=attesa), "non_consegnati": set()})

    # ---------- regola 1: possibile danno in frequenza ----------
    def dopo_misura(self, edificio, salute, modo, ora=None):
        """E' arrivata una misura. Restituisce il perche' del rinforzo da far partire, oppure None."""
        ora = ora or adesso()
        perche = sospetto_frequenza(salute, self.soglie)
        if perche is None or modo == "rinforzato":
            return None                                   # niente danno, o il nodo e' gia' in sorveglianza rinforzata
        if any(edificio in r["edifici"] for r in self.in_corso):
            return None                                   # un rinforzo e' gia' in corso: si aspetta il suo verdetto
        ultimo = self.ultimo_auto.get(edificio)
        if ultimo and (ora - ultimo).total_seconds() < self.numeri["pausa_min"] * 60:
            return None                                   # il freno: non accenderlo in continuazione
        self.ultimo_auto[edificio] = ora
        return perche

    # ---------- regola 2: scossa ----------
    def scossa(self, edifici, ora=None):
        """Un evento comune (confronto.py): si aspetta che finisca. Se e' lo stesso di prima (un edificio in piu'), si allarga il gruppo."""
        ora = ora or adesso()
        for s in self.scosse:
            if s["edifici"] & set(edifici):
                s["edifici"] |= set(edifici)
                return
        self.scosse.append({"edifici": set(edifici), "da": ora})

    def scosse_finite(self, in_evento, ora=None):
        """in_evento: {edificio: True se il suo evento e' ancora in corso}. Restituisce [(edifici, finita_davvero)] delle
        scosse finite in tutti gli edifici, o aspettate troppo a lungo (una fine persa non deve bloccare il rinforzo)."""
        ora = ora or adesso()
        finite = []
        for s in list(self.scosse):
            finita = not any(in_evento.get(e) for e in s["edifici"])
            if finita or (ora - s["da"]).total_seconds() >= self.numeri["attesa_fine_max_s"]:
                self.scosse.remove(s)
                finite.append((sorted(s["edifici"]), finita))
        return finite

    def in_corso_per(self, edificio):
        """Vero se c'e' un rinforzo automatico in corso che comprende questo edificio."""
        return any(edificio in r["edifici"] for r in self.in_corso)

    # ---------- gli esiti e il verdetto ----------
    def esito(self, edificio, esito):
        """Un comando automatico non e' arrivato al nodo: il verdetto lo dira'."""
        if esito in ("scaduto", "rifiutato"):
            for r in self.in_corso:
                if edificio in r["edifici"]:
                    r["non_consegnati"].add(edificio)

    def verdetti_pronti(self, ora=None):
        """I rinforzi finiti: e' ora del verdetto."""
        ora = ora or adesso()
        pronti = [r for r in self.in_corso if ora >= r["verdetto_alle"]]
        self.in_corso = [r for r in self.in_corso if r not in pronti]
        return pronti


# ===================== I TESTI PER TELEGRAM =====================

def testo_inizio_scossa(nomi, spenti, minuti, finita, eventi=None):
    """eventi: [(nome dell'edificio, il suo ultimo_evento del gemello)]. L'evento e' finito, quindi il tipo di vibrazione del
    classificatore e' quello definitivo: lo si scrive qui. Si manda SOLO se l'INGV ha confermato un terremoto (gemello.py):
    per camion, lavori e simili il rinforzo parte in silenzio."""
    quando = "è finita" if finita else "non ho ricevuto la fine da tutti, procedo lo stesso"
    righe = [f"\U0001F30D <b>Rinforzo dopo il terremoto · {bello(elenco(nomi))}</b>",
             f"• La vibrazione {quando}"]
    tipi = [(nome, testo_tipo_evento(e)) for nome, e in (eventi or [])]
    riga_tipi = "; ".join(f"{bello(nome)}: {bello(t)}" for nome, t in tipi if t)    # chi non ha il tipo non compare
    if riga_tipi:
        righe.append(f"\U0001F3F7 Tipo di vibrazione: {riga_tipi}")
    righe += [f"• Misure più fitte per {minuti} minuti: repliche e frequenza dopo la scossa",
              "• Alla fine ti mando il verdetto edificio per edificio"]
    if spenti:
        righe.append(f"• Non raggiungibili (nodo muto): {bello(elenco(spenti))}")
    return "\n".join(righe)


def giudizio(dati):
    """Il verdetto di un edificio, guardando il suo gemello adesso: (voto per il pallino, frase)."""
    s = dati["salute"]
    if s["stato"] in ("attenzione", "allarme"):
        return s["stato"], f"{s['stato'].upper()}: {s['motivo']}"
    if s["stato"] == "sano":
        return "sano", "nessun segno di danno"
    return "sconosciuto", f"non giudicabile: {s['motivo']}"


def terremoto(dati_edifici):
    """Vero se l'INGV ha confermato un terremoto per l'ultimo evento di almeno uno di questi edifici (gemelli, contratto F)."""
    return any(((d.get("ultimo_evento") or {}).get("ingv") or {}).get("terremoto") for d in dati_edifici)


def danno_nuovo(edificio, dati, comunicato):
    """Vero se l'edificio e' in attenzione o in allarme e non e' gia' stato detto su Telegram (comunicato: avvisi.FiltroVoto)."""
    stato = dati["salute"]["stato"]
    return stato in ("attenzione", "allarme") and comunicato.get(edificio) != stato


def verdetto_da_mandare(r, gemelli_dati, comunicato):
    """Il verdetto va su Telegram? Una vibrazione, da sola, non e' un problema: il problema e' il danno. E cio' che e' gia'
    stato detto (l'allarme parte subito) non si ripete.
    - dopo un POSSIBILE DANNO: solo se il voto e' in attenzione (o allarme) e non e' ancora stato detto; se e' rientrato,
      silenzio (il rinforzo e' partito in silenzio, quindi nessuno aspetta la risposta);
    - dopo una VIBRAZIONE COMUNE: se l'INGV ha confermato un terremoto (il riepilogo dice anche chi sta bene), o se un
      edificio ha un danno non ancora detto. Camion, traffico, lavori... con gli edifici come prima: silenzio."""
    nuovi = any(danno_nuovo(e, gemelli_dati[e], comunicato) for e in r["edifici"])
    if r["motivo"] == "danno":
        return nuovi
    return terremoto([gemelli_dati[e] for e in r["edifici"]]) or nuovi


def testo_verdetto(r, gemelli_dati, comunicato):
    """r: un rinforzo finito (Rinforzi.verdetti_pronti); gemelli_dati: {edificio: gemello (contratto F)};
    comunicato: l'ultimo voto detto su Telegram per ogni edificio (avvisi.FiltroVoto), per non ripeterlo."""
    if r["motivo"] == "danno":                     # un edificio solo: e' l'ATTENZIONE, confermata dopo il rinforzo
        e = r["edifici"][0]
        d = gemelli_dati[e]
        nota = f"Confermata dopo {r['minuti']} minuti di misure più fitte"
        if e in r["non_consegnati"]:
            nota += " (il nodo non ha ricevuto il rinforzo: misure normali)"
        return testo_voto(d["nome"], comunicato.get(e) or "sconosciuto", d["salute"]["stato"], d["salute"]["motivo"], nota=nota)
    titolo = "dopo il terremoto" if terremoto([gemelli_dati[e] for e in r["edifici"]]) else "dopo la vibrazione comune"
    righe = [f"\U0001F4CB <b>Verdetto {titolo}</b> ({r['minuti']} minuti di misure più fitte)"]
    for e in r["edifici"]:
        d = gemelli_dati[e]
        voto, frase = giudizio(d)
        gia = " · <i>già segnalato</i>" if voto in ("attenzione", "allarme") and not danno_nuovo(e, d, comunicato) else ""
        nota = " · <i>il nodo non ha ricevuto il rinforzo</i>" if e in r["non_consegnati"] else ""
        righe.append(f"{PALLINO.get(voto, chr(0x26AA))} <b>{bello(d['nome'])}</b>: {bello(frase)}{gia}{nota}")
    righe.append("<i>Cosa fare lo decide l'ingegnere.</i>")
    return "\n".join(righe)


def testo_esito(nome, cmd, minuti, esito):
    """Per i comandi dell'ingegnere (consegnato, scaduto, rifiutato) e per quelli automatici non consegnati."""
    nome_cmd = NOMI_COMANDO.get(cmd, cmd or "?") + (f" per {minuti} minuti" if cmd == "rinforzato" and minuti else "")
    if esito == "consegnato":
        return f"✅ <b>{bello(nome)}</b> ha ricevuto il comando: {bello(nome_cmd)}"
    spiegazione = {"scaduto": "il nodo non ha risposto (spento, batteria o radio?)", "rifiutato": "comando non valido"}.get(esito, esito)
    return f"⚠️ <b>{bello(nome)}</b>: comando non consegnato ({bello(nome_cmd)}): {bello(spiegazione)}"


AIUTO_COMANDI = ("/rinforza A 10  misure più fitte per 10 minuti (da 1 a 30)\n"
                 "/normale A  torna al modo normale\n"
                 "/misura A  una misura subito")


def leggi_richiesta(parole, edifici, minuti_predefiniti):
    """Dalle parole dopo il comando ("A 10") a (edificio, minuti), oppure solleva ValueError con la frase da rispondere."""
    if not parole:
        raise ValueError("Manca l'edificio. Per esempio:\n" + AIUTO_COMANDI)
    ed = parole[0].upper()
    if ed not in edifici:
        raise ValueError(f"Non conosco l'edificio {parole[0]}. Ci sono: {', '.join(edifici)}")
    minuti = minuti_predefiniti
    if len(parole) > 1:
        try:
            minuti = int(parole[1])
        except ValueError:
            raise ValueError("I minuti vanno scritti con un numero, per esempio /rinforza A 10") from None
        if not 1 <= minuti <= MINUTI_MAX:
            raise ValueError(f"I minuti vanno da 1 a {MINUTI_MAX}")
    return ed, minuti
