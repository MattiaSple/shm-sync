"""SHM-Sync - Gli avvisi su Telegram e i comandi del bot.

Telegram e' il modo piu' semplice per far arrivare un avviso sul telefono: serve solo un "bot" (lo si crea con @BotFather,
che da' un token, la sua password). Per mandare un messaggio basta chiamare un indirizzo web di Telegram, con la libreria requests.

Cosa fa:
  1. manda un messaggio quando il voto alla salute di un edificio cambia ("Attenzione", "Allarme", "Di nuovo SANO"): il voto
     parla solo del danno, e cambia solo dopo 3 misure di fila uguali (normalita.py), quindi il messaggio parte SUBITO,
     senza attese (fino al 02/12 c'era un'attesa di 60 s per i voti che oscillavano: i 3 di fila fanno gia' quel lavoro);
  2. manda un "PROBLEMA TECNICO" quando il nodo tace o torna, il sensore e' in errore, la radio perde troppi messaggi,
     il gateway si spegne o torna (uno solo: finche' il gateway e' spento non si parla dei singoli edifici, tranne l'allarme),
     e un messaggio per il TERREMOTO confermato dall'INGV;
  3. dice anche il tipo di vibrazione riconosciuto dal classificatore, negli eventi comuni e in /stato;
  3b. manda la SEGNALAZIONE del rilevatore di anomalie (testo_segnalazione): quando decide anomalie.prossimo_avviso;
  4. risponde a /stato, /edifici, /ultimi, /anomalie (il rilevatore di anomalie), /aiuto e /help, e ai comandi dell'ingegnere /rinforza, /normale, /misura, /riparato (li esegue
     gemello.py), e a qualunque altro messaggio dice che non conosce il comando: non resta mai
     muto. A ogni messaggio mostra "sta scrivendo...". Su Telegram mette anche il menu dei comandi (setMyCommands).
     Il bot ascolta solo chi si e' registrato: la prima chat che gli scrive /start. Le altre vengono ignorate. Per farlo
     sentire a due persone: un gruppo Telegram con il bot, e /start nel gruppo.
I testi usano il grassetto di Telegram (formato HTML): tutto cio' che arriva da fuori passa da bello(), che lo protegge.

Il programma non si ferma mai per colpa di Telegram: messaggi e ascolto stanno in due "fili" separati.
Il token sta solo in impostazioni.ini, sezione [telegram]. MAI stamparlo: per questo gli errori di rete si scrivono senza
il loro testo, che conterrebbe l'indirizzo con dentro il token.
"""
import html
import json
import queue
import re
import threading
import time
from contextlib import contextmanager

import schermo
from collegamenti import CARTELLA, adesso, ora_da_testo

FILE_CHAT = CARTELLA / "telegram_chat.json"    # chi si e' registrato con /start
URL_TELEGRAM = "https://api.telegram.org/bot"
ATTESA_ASCOLTO_S = 25                          # Telegram tiene aperta la domanda fino a 25 s, se non c'e' niente di nuovo
ATTESA_ERRORE_S = 10
TENTATIVI_INVIO = 3
RINNOVA_SCRITTURA_S = 4                        # "sta scrivendo..." dura circa 5 s: finche' si lavora, lo si richiede
PALLINO = {"allarme": "\U0001F534", "attenzione": "\U0001F7E1", "sano": "\U0001F7E2"}   # rosso, giallo, verde
ICONA_EVENTO = {"comune": "\U0001F30D", "locale": "\U0001F4CD"}                         # il mondo, la puntina


def leggi_token(imp):
    """Il token del bot, oppure None se non c'e' ancora: senza token il gemello funziona lo stesso, senza avvisi."""
    token = imp.get("telegram", "token", fallback="").strip()
    return None if not token or token.startswith("la-") else token


# ===================== 1. QUANDO UN VOTO MERITA UN MESSAGGIO =====================

class FiltroVoto:
    """Ricorda l'ultima cosa comunicata per ogni edificio e decide se ora serve un messaggio: se e' cambiata, si avvisa.
    Lo stesso filtro serve per il voto alla salute e per i problemi tecnici del nodo ("ok", "muto", "sensore+persi"...).
    Nessuna attesa: ogni cosa che arriva qui e' gia' confermata (il voto con i 3 di fila, il nodo muto con 2,5 periodi
    di silenzio, il sensore con 3 messaggi di fila)."""

    def __init__(self):
        self.comunicato = {}       # edificio -> ultima cosa comunicata

    def riprendi(self, edificio, valore):
        """All'avvio: l'ultima cosa comunicata prima del riavvio (sta nel gemello), cosi' non la si ripete."""
        if valore and valore != "sconosciuto":
            self.comunicato[edificio] = valore

    def aggiorna(self, edificio, valore, gateway_spento=False):
        """Restituisce (prima, adesso) se bisogna avvisare, altrimenti None. Si chiama spesso, anche se non cambia niente.
        Con il gateway spento basta il suo messaggio: conta solo un allarme. Quello che succede intanto non si perde:
        quando il gateway torna, si confronta con l'ultima cosa detta."""
        if valore is None or valore == "sconosciuto":   # non c'e' niente da dire (non si puo' giudicare)
            return None
        if gateway_spento and valore != "allarme":
            return None
        prima = self.comunicato.get(edificio)
        if valore == prima:
            return None
        self.comunicato[edificio] = valore
        if prima is None:                             # la prima volta che lo vediamo: si avvisa solo se e' un allarme
            return ("sconosciuto", valore) if valore == "allarme" else None
        return (prima, valore)


# ===================== 2. I TESTI =====================

def bello(testo):
    """Un testo del programma, pronto per Telegram: virgola nei decimali, vero segno meno, e protetto per il formato HTML."""
    t = re.sub(r"(?<=\d)\.(?=\d)", ",", str(testo))
    t = re.sub(r"(?<![\w,])-(?=\d)", "−", t)
    return html.escape(t.replace("m/s2", "m/s²"), quote=False)


def maiuscola(testo):
    return testo[:1].upper() + testo[1:]


def elenco(nomi):
    """["A", "B", "C"] -> "A, B e C"."""
    return " e ".join([", ".join(nomi[:-1]), nomi[-1]]) if len(nomi) > 1 else "".join(nomi)


def punti(motivo):
    """Il motivo del voto, un punto per riga (i motivi sono separati da ";"; cio' che non si giudica sta tra parentesi in fondo)."""
    nota = re.search(r"\s*\(([^()]*non giudicata)\)$", motivo)
    corpo = motivo[:nota.start()] if nota else motivo
    righe = [f"• {maiuscola(bello(p))}" for p in corpo.split("; ") if p]
    if nota:
        righe.append(f"<i>{maiuscola(bello(nota.group(1)))}</i>")
    return "\n".join(righe)


# Le spiegazioni degli avvisi: frasi FISSE, scritte da noi (sempre uguali e prevedibili, niente testo generato).
# Per ogni motivo del voto (normalita.py): la parola che lo riconosce, cosa vuol dire, cosa controllare.
# L'ordine conta: vince la prima parola trovata.
SPIEGAZIONI = [
    ("frequenza", "la struttura è diventata più «morbida»: di solito un collegamento allentato o un danno",
     "viti, giunti e appoggi; crepe nuove"),
    ("inclinazione", "l'edificio si è piegato rispetto alla sua posizione normale",
     "fondazioni e appoggi; che il nodo non sia stato urtato o spostato"),
    ("nodo tace", "non sappiamo più com'è l'edificio", "alimentazione, cavi e radio del nodo"),
    ("sensore", "il sensore non misura bene", "i cavi del sensore; riavviare il nodo"),
    ("messaggi persi", "la radio perde messaggi", "distanza e antenna tra nodo e gateway"),
    ("gateway spento", "non arriva nessun dato", "alimentazione e Wi-Fi del gateway"),
]


def spiegazioni(motivo):
    """[(cosa vuol dire, cosa controllare)] per i motivi del voto, una volta sola ciascuna e nell'ordine dei motivi."""
    trovate = []
    for p in motivo.split("; "):
        # le note tra parentesi, come "(frequenza non giudicata)", non sono il motivo: non devono scegliere la spiegazione
        p = re.sub(r"\([^()]*\)", "", p)
        for parola, significa, controlla in SPIEGAZIONI:
            if parola in p:
                if (significa, controlla) not in trovate:
                    trovate.append((significa, controlla))
                break
    return trovate


def testo_spiegazioni(motivo):
    """Le due righe "Cosa vuol dire" e "Cosa controllare", oppure "" se nessun motivo e' nella tabella."""
    s = spiegazioni(motivo)
    if not s:
        return ""
    return (f"\U0001F4AC <b>Cosa vuol dire:</b> {bello('; '.join(x[0] for x in s))}\n"
            f"\U0001F527 <b>Cosa controllare:</b> {bello('; '.join(x[1] for x in s))}\n")


def testo_voto(nome, prima, voto, motivo, ora=None, nota=None):
    """Il voto alla salute e' cambiato. nota: una riga in piu' (per esempio "Confermata dopo 2 minuti di misure piu' fitte")."""
    prima_era = "" if prima == "sconosciuto" else f" · prima era: {prima}"      # se non lo sappiamo, non lo diciamo
    spiega = testo_spiegazioni(motivo) if voto in ("attenzione", "allarme") else ""
    # il ritorno a sano si capisce dal titolo, senza leggere il resto (30/11)
    titolo = "Di nuovo SANO" if voto == "sano" and prima in ("attenzione", "allarme") else voto.upper()
    riga_nota = f"• {bello(nota)}\n" if nota else ""
    return (f"{PALLINO.get(voto, '')} <b>{titolo} · {bello(nome)}</b>\n{punti(motivo)}\n{riga_nota}{spiega}"
            f"\U0001F552 {(ora or adesso()).astimezone():%H:%M}{prima_era}")


# I problemi tecnici del nodo (gemello.py, Gemello.problemi_tecnici): non sono un danno, ma qualcuno deve andare a vedere.
# Per ognuno: come si dice quando c'e', come si dice quando e' risolto, cosa controllare (frasi fisse, come SPIEGAZIONI).
PROBLEMI = {
    "muto": ("il nodo tace: non arrivano misure, quindi non so com'è l'edificio", "il nodo è di nuovo acceso",
             "alimentazione, cavi e radio del nodo"),
    "sensore": ("il sensore del nodo segnala un errore: le sue misure non valgono", "il sensore funziona di nuovo",
                "i cavi del sensore; riavviare il nodo"),
    "persi": ("la radio perde troppi messaggi", "la radio non perde più troppi messaggi",
              "distanza e antenna tra nodo e gateway"),
}


def testo_tecnico(nome, prima, adesso_, ora=None):
    """Un problema tecnico di un nodo e' comparso o e' risolto. prima, adesso_: "ok" oppure i problemi uniti da "+"
    (come li scrive Gemello.problemi_tecnici)."""
    vecchi = set() if prima in (None, "ok", "sconosciuto") else set(prima.split("+"))
    nuovi = set() if adesso_ == "ok" else set(adesso_.split("+"))
    comparsi = [p for p in PROBLEMI if p in nuovi - vecchi]
    risolti = [p for p in PROBLEMI if p in vecchi - nuovi]
    orario = f"\U0001F552 {(ora or adesso()).astimezone():%H:%M}"
    if comparsi:
        righe = [f"⚙️ <b>Problema tecnico · {bello(nome)}</b>"]
        righe += [f"• {maiuscola(bello(PROBLEMI[p][0]))}" for p in comparsi]
        righe += [f"• Risolto: {bello(PROBLEMI[p][1])}" for p in risolti]
        righe.append(f"\U0001F527 <b>Cosa controllare:</b> {bello('; '.join(PROBLEMI[p][2] for p in comparsi))}")
        righe.append("<i>Non è un segno di danno: è il sistema che non misura bene.</i>")
    else:
        righe = [f"✅ <b>Problema tecnico risolto · {bello(nome)}</b>"]
        righe += [f"• {maiuscola(bello(PROBLEMI[p][1]))}" for p in risolti]
    righe.append(orario)
    return "\n".join(righe)


def testo_tipo(tipo, sicurezza=None):
    """Il tipo di vibrazione del classificatore in parole, oppure None se non c'e'. "non_riconosciuto" si dice cosi'."""
    if not tipo:
        return None
    parole = "non riconosciuto" if tipo == "non_riconosciuto" else tipo
    return parole + (f" (sicurezza {sicurezza:.0%})" if isinstance(sicurezza, (int, float)) else "")


def testo_tipo_evento(e):
    """Il tipo dell'ultimo evento del gemello (contratto F), oppure None."""
    return testo_tipo(e.get("tipo"), e.get("sicurezza")) if e else None


def testo_comune(nomi, ora_evento, frase_ingv):
    """L'avviso del TERREMOTO confermato dall'INGV su piu' edifici. Parte solo per un terremoto (gemello.py): una vibrazione
    comune senza terremoto (camion, lavori...) non va su Telegram. Il tipo di vibrazione si decide a fine evento e compare nel
    messaggio "Rinforzo dopo il terremoto" (rinforzo.py, testo_inizio_scossa)."""
    return (f"{ICONA_EVENTO['comune']} <b>TERREMOTO · sentito da {bello(elenco(nomi))}</b>\n• {maiuscola(bello(frase_ingv))}\n"
            f"• Finita la vibrazione: misure più fitte, poi il verdetto edificio per edificio\n"
            f"\U0001F552 {ora_evento.astimezone():%H:%M:%S}")


def testo_gateway(acceso, ora=None):
    orario = f"\U0001F552 {(ora or adesso()).astimezone():%H:%M}"      # l'ora, come in tutti gli altri avvisi (30/11)
    if acceso:
        return f"✅ <b>Problema tecnico risolto · Gateway di nuovo acceso</b>\n• I dati dei nodi arrivano di nuovo\n{orario}"
    return (f"⚙️ <b>Problema tecnico · Gateway SPENTO</b>\n• I dati dei nodi veri non arrivano: finché è spento non so "
            f"com'è nessun edificio vero\n\U0001F527 <b>Cosa controllare:</b> alimentazione e Wi-Fi del gateway\n{orario}")


def testo_gemello(d):
    """Lo stato di un edificio (il dizionario del contratto F), per /stato."""
    s, a, c = d["salute"], d["adesso"], d["collegamento"]
    num = lambda x, cifre: "--" if x is None else bello(f"{x:.{cifre}f}")
    e = d.get("ultimo_evento")
    tipo = testo_tipo_evento(e)
    evento = ""
    if tipo:                                   # il tipo di vibrazione dell'ultimo evento (classificatore.py)
        inizio = ora_da_testo(e.get("inizio"))
        quando = f" {inizio.astimezone():%d/%m %H:%M}" if inizio else ""
        evento = f"\n\U0001F3F7 Ultimo evento{quando}: {bello(tipo)}"
    # La frequenza si scrive solo se il voto la giudica. Su A e B a riposo il nodo non la misura e il gemello tiene l'ultima
    # valida (anche vecchia di ore): scriverla sembrerebbe una misura di adesso. Lo dice gia' la nota "Frequenza non giudicata".
    freq = "" if "frequenza non giudicata" in (s.get("motivo") or "") else f"\U0001F3B5 {num(a['freq'], 2)} Hz   "
    return (f"{PALLINO.get(s['stato'], chr(0x26AA))} <b>{bello(d['nome'])}: {s['stato'].upper()}</b>\n{punti(s['motivo'])}\n"
            f"{freq}\U0001F321 {num(a['temp'], 1)} °C   "
            f"\U0001F4E1 nodo {'acceso' if c['nodo_online'] else 'MUTO'}{evento}")


def testo_stato(gateway_acceso, gemelli, ora=None):
    """La risposta a /stato: il gateway e tutti gli edifici, i piu' gravi per primi."""
    gravita = {"allarme": 0, "attenzione": 1, "sano": 2}
    ordinati = sorted(gemelli, key=lambda d: gravita.get(d["salute"]["stato"], 3))
    testa = (f"\U0001F4CA <b>Stato SHM-Sync</b> · {(ora or adesso()).astimezone():%H:%M}\n"
             f"{PALLINO['sano'] if gateway_acceso else PALLINO['allarme']} Gateway {'acceso' if gateway_acceso else 'SPENTO'}")
    return "\n\n".join([testa] + [testo_gemello(d) for d in ordinati])


def testo_edifici(gateway_acceso, gemelli, ora=None):
    """La risposta a /edifici: una riga per edificio, da leggere a colpo d'occhio. I dettagli sono in /stato."""
    righe = [f"🏗 <b>Edifici</b> · {(ora or adesso()).astimezone():%H:%M}"]
    if not gateway_acceso:
        righe.append(f"{PALLINO['allarme']} Gateway SPENTO: i dati non arrivano")
    for d in gemelli:
        s, a, c = d["salute"], d["adesso"], d["collegamento"]
        taratura = "in taratura" in (s.get("motivo") or "")
        voto = "in taratura" if taratura else s["stato"]
        testo = f"{PALLINO.get(s['stato'], chr(0x26AA)) if not taratura else chr(0x26AA)} <b>{bello(d['nome'])}</b>: {voto}"
        if s["stato"] in ("attenzione", "allarme") and not taratura:
            breve = (s.get("motivo") or "").split(";")[0].split(" (")[0].split(": ")[0].strip()   # solo il primo motivo, corto
            if breve:
                testo += f" ({bello(breve[:60])})"
        extra = []
        if a.get("modo") == "rinforzato":
            extra.append("in rinforzo")
        if a.get("evento_in_corso"):
            extra.append("vibra adesso")
        if c.get("ultimo_messaggio") and not c.get("nodo_online"):
            extra.append("nodo muto")
        if extra:
            testo += " · " + ", ".join(extra)
        righe.append(testo)
    righe.append("<i>I dettagli: /stato</i>")
    return "\n".join(righe)


def testo_anomalie(gemelli, ora=None):
    """La risposta a /anomalie: cosa dice il rilevatore di anomalie (anomalie.py) per ogni edificio, in ogni momento.
    Il rilevatore non cambia il voto; da solo manda solo segnalazioni (testo_segnalazione), mai allarmi."""
    righe = [f"\U0001F50E <b>Anomalie</b> · {(ora or adesso()).astimezone():%H:%M}"]
    for d in gemelli:
        nome, a = f"<b>{bello(d['nome'])}</b>", d.get("anomalia")
        if not a:
            righe.append(f"⚪ {nome}: ancora nessun «sto bene» giudicato")
        elif not a.get("pronto"):
            # "solo 19 misure buone (ne servono 100)" -> "19 misure buone su 100": niente parentesi dentro le parentesi
            perche = re.sub(r"solo (\d+) misure buone \(ne servono (\d+)\)", r"\1 misure buone su \2", a.get("perche") or "sta imparando")
            righe.append(f"⚪ {nome}: il rilevatore non è ancora pronto ({bello(perche)})")
        else:
            strane, tutte = a.get("strane_ultima_ora", 0), a.get("misure_ultima_ora", 0)
            testo = f"{chr(0x1F7E0) if strane else PALLINO['sano']} {nome}: {strane} misure strane su {tutte} nell'ultima ora"
            if strane or a.get("strana"):
                testo += f"; la più lontana dal solito: {bello(a.get('valore') or '')}"
            testo += f" (ultima: stranezza {a.get('stranezza')}/100)"
            righe.append(testo)
        t = d.get("dopo_terremoto")
        if t:
            esito = {True: "è cambiato", False: "è come prima", None: "non si può dire (nessuna misura dopo)"}[t.get("cambiato")]
            righe.append(f"   dopo il terremoto delle {ora_da_testo(t['ora_evento']).astimezone():%d/%m %H:%M}: {esito} "
                         f"(strane {t['prima'][0]}/{t['prima'][1]} prima, {t['dopo'][0]}/{t['dopo'][1]} dopo)")
    righe.append("<i>Il rilevatore impara da solo com'è di solito ogni edificio e dice quando una misura è diversa. "
                 "Non cambia il voto e non manda allarmi: solo segnalazioni.</i>")
    return "\n".join(righe)


def testo_segnalazione(tipo, nome, a, dal, voto, ora=None):
    """Il messaggio che il rilevatore di anomalie manda DA SOLO (anomalie.prossimo_avviso): una segnalazione, non un allarme.
    tipo: "segnala" (la prima volta), "ancora" (promemoria dopo la pausa), "normale" (tornato come al solito).
    a: l'ultimo giudizio (valore piu' lontano e verso); dal: da quando e' strano (datetime); voto: il voto delle regole."""
    ora = ora or adesso()
    orario = f"\U0001F552 {ora.astimezone():%H:%M}"
    # "IA ·" davanti al titolo (3/12): su Telegram si capisce subito che parla l'IA e non il voto delle regole
    if tipo == "normale":
        return (f"✅ <b>IA · Tornato normale · {bello(nome)}</b>\n• Le ultime misure sono di nuovo come al solito\n"
                f"<i>Lo dice l'IA (il rilevatore di anomalie): chiude la sua segnalazione. Il voto ha i suoi messaggi.</i>\n{orario}")
    minuti = max(1, round((ora - dal).total_seconds() / 60)) if dal else None
    da_quanto = f" da circa {minuti} minuti" if minuti else ""
    testa = "Segnalazione" if tipo == "segnala" else "Ancora insolito"
    return (f"\U0001F50E <b>IA · {testa} · {bello(nome)}</b>\n"
            f"• Comportamento insolito{da_quanto}\n"
            f"• Cosa è cambiato: {bello(a.get('valore') or '')} ({a.get('verso') or 'diverso'} il solito)\n"
            f"• Il voto resta: {bello(voto)}\n"
            f"<i>Parla l'IA (il rilevatore di anomalie): è una segnalazione, non un allarme. I dettagli: /anomalie</i>\n{orario}")


def testo_ultimi(righe, nomi):
    """La risposta a /ultimi. righe: dal database, tabella eventi; nomi: {"A": "Telaio A", ...}."""
    if not righe:
        return "\U0001F4CB <b>Ultimi eventi</b>\nAncora nessun evento."
    testi = []
    for r in righe:
        edifici = elenco([nomi.get(e, e) for e in r["edifici"].split(",")])
        esito = {"nessun_terremoto": ", nessun terremoto", "in_attesa": ", INGV in attesa", "non_risponde": ", l'INGV non risponde",
                 "terremoto": f", TERREMOTO magnitudo {r.get('magnitudo')} a {r.get('distanza_km'):.0f} km" if r["ingv"] == "terremoto" else ""
                 }.get(r["ingv"], "")
        tipo = "non confrontabile" if r["tipo"] == "non_confrontabile" else r["tipo"]
        testi.append(f"{ICONA_EVENTO.get(r['tipo'], chr(0x2754))} {r['time'].astimezone():%d/%m %H:%M}  "
                     f"<b>{bello(edifici)}</b>  {bello(tipo + esito)}")
    return "\U0001F4CB <b>Ultimi eventi</b>\n" + "\n".join(testi)


# I comandi del menu di Telegram e di /aiuto: un comando nuovo si aggiunge solo qui (e nel dizionario "comandi" di gemello.py).
# /rinforza, /normale e /misura mandano un comando al nodo (contratto D): li decide l'ingegnere.
MENU = [("edifici", "tutti gli edifici in breve, una riga ciascuno"), ("stato", "come stanno gateway ed edifici, nei dettagli"), ("ultimi", "gli ultimi eventi"),
        ("rinforza", "A 10: misure più fitte su A per 10 minuti"), ("normale", "A: il nodo di A torna al modo normale"),
        ("misura", "A: una misura subito da A"),
        ("riparato", "A: dopo un sopralluogo o una riparazione, rifaccio la normalità di A"),
        ("anomalie", "quali edifici si comportano in modo diverso dal solito (il rilevatore)"),
        ("aiuto", "i comandi e cosa fa il bot")]

AIUTO = ("\U0001F3D7 <b>SHM-Sync</b>\n\n<b>I comandi</b>\n" + "\n".join(f"/{c}  {d}" for c, d in MENU) + "\n\n"
         "<b>Ti scrivo da solo</b> se un edificio mostra un segno di danno (ATTENZIONE o ALLARME: frequenza o inclinazione, "
         "3 misure di fila), se l'INGV conferma un terremoto, se c'è un PROBLEMA TECNICO (nodo muto, sensore, radio, gateway) "
         "e quando il rilevatore vede un comportamento insolito (una segnalazione, non un allarme).\n"
         "<b>Rinforzo da solo</b> la sorveglianza se la frequenza cala o quando finisce una vibrazione comune, in silenzio: "
         "ti scrivo solo se il danno resta o se l'INGV conferma un terremoto. L'allarme non aspetta.")


# ===================== /riparato: la normalita' nuova =====================

def testo_riparato_conferma(nome, edificio, minuti):
    return (f"\U0001F527 <b>Rifaccio la normalità di {bello(nome)}?</b>\n"
            f"• Da usare dopo un sopralluogo o una riparazione: com'è adesso diventa il nuovo «sano»\n"
            f"• Per circa {minuti} minuti raccolgo misure con il nodo fermo: niente avvisi su {bello(nome)}, tranne i problemi tecnici\n"
            f"• La normalità di prima resta nel database\n"
            f"Per confermare scrivi  /riparato {edificio} si")


def testo_taratura_inizio(nome, misure, ora=None):
    return (f"\U0001F527 <b>{bello(nome)} in taratura</b> dalle {(ora or adesso()).astimezone():%H:%M}\n"
            f"• Raccolgo {misure} misure con il nodo fermo, poi faccio la fotografia nuova\n"
            f"• Nel frattempo niente avvisi su {bello(nome)}, tranne i problemi tecnici\n"
            f"• Non toccate il nodo: ti scrivo quando è pronta")


def confronto_normalita(vecchia, nuova):
    """Le righe "com'era / com'e'" tra due fotografie da sano (normalita.py): inclinazione e frequenza."""
    righe = []
    for campo, nome in (("roll", "inclinazione laterale (roll)"), ("pitch", "inclinazione avanti/indietro (pitch)")):
        n, v = (nuova or {}).get(campo), (vecchia or {}).get(campo)
        if n:
            prima = f" (prima {v['normale']:.2f}°: {n['normale'] - v['normale']:+.2f}°)" if v else ""
            righe.append(f"{nome} {n['normale']:.2f}°{prima}")
    n, v = (nuova or {}).get("freq"), (vecchia or {}).get("freq")
    if n and n.get("affidabile"):
        prima = (f" (prima {v['normale']:.2f} Hz: {100 * n['normale'] / v['normale']:.0f}% di prima)"
                 if v and v.get("affidabile") else "")
        righe.append(f"frequenza propria {n['normale']:.2f} Hz{prima}")
    else:
        righe.append("frequenza non giudicata")
    return righe


def testo_nuova_normalita(nome, vecchia, nuova, da):
    righe = [f"\U0001F7E2 <b>Nuova normalità · {bello(nome)}</b>",
             f"• Fatta con {nuova.get('periodici', '?')} misure da fermo, dalle {da.astimezone():%H:%M}"]
    righe += [f"• {bello(r)}" for r in confronto_normalita(vecchia, nuova)]
    righe.append(f"<i>Da ora {bello(nome)} è confrontato con questa.</i>")
    return "\n".join(righe)
SCONOSCIUTO = "\U0001F914 Non conosco questo comando, scrivi /aiuto"


# ===================== 3. PARLARE CON TELEGRAM =====================

class Telegram:
    """comandi = {"/stato": funzione che riceve le parole dopo il comando (es. ["A", "10"]) e restituisce il testo della risposta}.
    Senza token non fa niente."""

    def __init__(self, token, comandi):
        self.token = token
        aiuto = lambda parole: AIUTO
        self.comandi = dict(comandi, **{"/aiuto": aiuto, "/help": aiuto, "/start": aiuto})
        self.da_mandare = queue.Queue()
        self.chat = self.leggi_chat()
        self.fermo = False

    def leggi_chat(self):
        try:
            return json.loads(FILE_CHAT.read_text(encoding="utf-8"))["chat"]
        except (OSError, ValueError, KeyError):
            return None

    def salva_chat(self, chat):
        self.chat = chat
        FILE_CHAT.write_text(json.dumps({"chat": chat}), encoding="utf-8")

    def parti(self):
        if not self.token:
            schermo.avvio("Telegram", False, "nessun token in impostazioni.ini (sezione [telegram]): niente avvisi sul telefono",
                          schermo.AZZURRO)
            return
        threading.Thread(target=self.filo_invio, daemon=True).start()
        threading.Thread(target=self.filo_ascolto, daemon=True).start()
        schermo.avvio("Telegram", True if self.chat else None,
                      "pronto" if self.chat else "pronto: scrivi /start al bot per ricevere gli avvisi", schermo.AZZURRO)

    def manda(self, testo):
        """Mette il messaggio in coda e torna subito: l'invio non blocca il gemello."""
        if self.token:
            self.da_mandare.put(testo)

    def chiama(self, metodo, durata, **parametri):
        """Chiama un indirizzo di Telegram. Restituisce il campo result, oppure solleva RuntimeError con un testo senza token."""
        import requests                          # libreria requests (requirements.txt)

        try:
            r = requests.post(f"{URL_TELEGRAM}{self.token}/{metodo}", data=parametri, timeout=durata)
        except requests.RequestException as errore:
            raise RuntimeError(type(errore).__name__) from None      # il testo dell'errore conterrebbe il token
        if r.status_code == 401:
            self.fermo = True
            raise RuntimeError("401: il token non e' giusto, controlla impostazioni.ini")
        if r.status_code == 409:
            raise RuntimeError("409: un altro programma sta gia' ascoltando questo bot")
        if r.status_code != 200:
            raise RuntimeError(f"risposta {r.status_code}")
        return r.json().get("result")

    def filo_invio(self):
        """Manda i messaggi uno alla volta; se la rete non va, riprova qualche volta."""
        while not self.fermo:
            testo = self.da_mandare.get()
            if self.chat is None:
                schermo.problema("Telegram: messaggio non mandato, nessuno ha ancora scritto /start al bot")
                continue
            for tentativo in range(TENTATIVI_INVIO):
                try:
                    self.manda_adesso(testo)
                    break
                except RuntimeError as errore:
                    schermo.problema(f"Telegram: invio non riuscito ({errore}), tentativo {tentativo + 1} di {TENTATIVI_INVIO}")
                    time.sleep(ATTESA_ERRORE_S)

    def manda_adesso(self, testo):
        try:
            self.chiama("sendMessage", 15, chat_id=self.chat, text=testo, parse_mode="HTML")
        except RuntimeError as errore:
            if "400" not in str(errore):
                raise
            # Telegram non ha capito il formato: un allarme deve partire lo stesso, senza grassetto
            self.chiama("sendMessage", 15, chat_id=self.chat, text=html.unescape(re.sub(r"<[^>]+>", "", testo)))

    @contextmanager
    def sta_scrivendo(self, chat):
        """Finche' si sta dentro questo blocco, in chat si vede "sta scrivendo...": fa capire che il programma non e' bloccato."""
        finito = threading.Event()

        def scrive():
            try:
                self.chiama("sendChatAction", 10, chat_id=chat, action="typing")
            except RuntimeError:
                pass                              # e' solo una cortesia: se non va, la risposta arriva lo stesso

        def filo():
            while not finito.wait(RINNOVA_SCRITTURA_S):
                scrive()

        scrive()                                  # subito, anche per le risposte immediate; e sempre prima della risposta
        threading.Thread(target=filo, daemon=True).start()
        try:
            yield
        finally:
            finito.set()

    def metti_menu(self):
        """Il menu dei comandi che Telegram mostra vicino alla casella di testo. Se non riesce, il bot funziona lo stesso."""
        try:
            self.chiama("setMyCommands", 15, commands=json.dumps([{"command": c, "description": d} for c, d in MENU]))
        except RuntimeError as errore:
            schermo.problema(f"Telegram: menu dei comandi non impostato ({errore})")

    def filo_ascolto(self):
        """Chiede a Telegram se c'e' qualcosa di nuovo e risponde ai comandi."""
        self.metti_menu()
        prossimo = None
        while not self.fermo:
            try:
                novita = self.chiama("getUpdates", ATTESA_ASCOLTO_S + 10, timeout=ATTESA_ASCOLTO_S,
                                     **({"offset": prossimo} if prossimo else {}))
            except RuntimeError as errore:
                schermo.problema(f"Telegram: ascolto non riuscito ({errore})")
                time.sleep(ATTESA_ERRORE_S)
                continue
            for n in novita or []:
                prossimo = n["update_id"] + 1
                m = n.get("message") or {}
                chat = m.get("chat") or {}
                # foto e adesivi contano solo in una chat privata: in un gruppo anche "X e' entrato" e' un messaggio senza testo
                if chat and (m.get("text") or chat.get("type") == "private"):
                    self.rispondi(chat["id"], m.get("text") or "")

    def rispondi(self, chat, testo):
        """Un messaggio ricevuto. Se c'e' una chat registrata, chi e' fuori viene ignorato, in silenzio: agli sconosciuti non si dice niente."""
        parole = testo.split()
        comando = parole[0].split("@")[0].lower() if parole else ""
        if self.chat is None:
            if comando == "/start":
                self.salva_chat(chat)
                schermo.azione(None, "Telegram: chat registrata, da ora gli avvisi arrivano lì")
                self.da_mandare.put("✅ <b>Registrato</b>: da ora gli avvisi di SHM-Sync arrivano qui.\n\n" + AIUTO)
            else:
                try:
                    self.chiama("sendMessage", 15, chat_id=chat, text="Per cominciare scrivi /start")
                except RuntimeError as errore:
                    schermo.problema(f"Telegram: invio non riuscito ({errore})")
            return
        if chat != self.chat:
            return
        azione = self.comandi.get(comando, lambda parole: SCONOSCIUTO)
        try:
            with self.sta_scrivendo(chat):
                risposta = azione(parole[1:])          # le parole dopo il comando: "/rinforza A 10" -> ["A", "10"]
            self.da_mandare.put(risposta)
        except Exception as errore:           # un comando che si inceppa non deve fermare l'ascolto
            schermo.problema(f"Telegram: comando {comando} non riuscito ({type(errore).__name__})")
            self.da_mandare.put("⚠️ Non riesco a rispondere adesso: riprova tra poco.")
