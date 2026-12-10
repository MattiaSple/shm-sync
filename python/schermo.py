"""SHM-Sync - Come il gemello scrive nella sua finestra (il Prompt dei comandi): in ordine e con i colori.

Non cambia NIENTE di cio' che il gemello fa: decide solo come lo racconta. Una regola sola: il colore dice che cosa succede.
  verde    tutto bene (sano, "pronto" all'avvio)
  giallo   da tenere d'occhio o in corso (attenzione, taratura, evento)
  rosso    allarme o un problema (nodo muto, collegamento perso)
  viola    l'intelligenza artificiale (classificatore e rilevatore di anomalie)
  azzurro  le azioni verso l'esterno (comandi alle schede, Telegram, INGV)
  grigio   le righe di servizio (database, rilevatore aggiornato)
  normale  le misure: solo la parola della salute e' colorata

Ogni riga comincia con l'ora (italiana). Le misure stanno in colonne fisse, i fatti hanno un simbolo davanti:
  ●  un fatto di un edificio      ◆  l'intelligenza artificiale      »  un'azione verso l'esterno
  ⚠  un problema                   ·  una riga di servizio
I colori si spengono da soli se l'uscita non e' una finestra (per esempio nelle prove automatiche) o con NO_COLOR.
"""
import os
import sys
import threading
from datetime import datetime

VERDE, GIALLO, ROSSO = "\033[92m", "\033[93m", "\033[91m"
VIOLA, AZZURRO, GRIGIO = "\033[95m", "\033[96m", "\033[90m"
FORTE, FINE = "\033[1m", "\033[0m"

COLORE_SALUTE = {"sano": VERDE, "attenzione": GIALLO, "allarme": ROSSO, "sconosciuto": GRIGIO}
NOMI_TIPO = {"periodico": "periodica", "inizio_evento": "inizio evento", "fine_evento": "fine evento",
             "aggiornamento": "aggiornamento", "stato": "a richiesta", "risposta_comando": "risp. comando"}
VUOTO = " " * 10                                   # al posto dell'ora, per le righe che continuano quella sopra

_colori = False
_scrivi = threading.Lock()                         # i messaggi arrivano da piu' fili: una riga alla volta


def attiva():
    """All'avvio del gemello: lettere accentate e simboli in UTF-8 e, se e' una finestra vera, i colori."""
    global _colori
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if os.name == "nt":
        os.system("")                              # trucco noto: accende i colori nel Prompt dei comandi di Windows
    _colori = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def colore(testo, c):
    return f"{c}{testo}{FINE}" if _colori and c else str(testo)


def stampa(riga):
    with _scrivi:
        print(riga, flush=True)


def ora():
    return datetime.now().strftime("%H:%M:%S")


def numero(x, cifre):
    """3 decimali con la virgola, come si scrive in italiano; -- se manca."""
    return "--" if x is None else f"{x:.{cifre}f}".replace(".", ",")


# ===================== ALL'AVVIO =====================

def titolo(testo):
    stampa(colore(f"=== {testo} ===", FORTE))


def avvio(nome, ok, testo, c_nome=None):
    """Una riga della lista di controllo: ✓ verde se il pezzo e' pronto, ✗ rosso se no, ! giallo se a meta'."""
    segno = {True: colore("✓", VERDE), False: colore("✗", ROSSO), None: colore("!", GIALLO)}[ok]
    stampa(f"  {segno} {colore(f'{nome:<15}', c_nome)} {testo}")


def intestazione():
    stampa(colore("─" * 92, GRIGIO))
    stampa(colore(f"{'ORA':<9} {'ED':<3} {'TIPO':<14} {'N.':>4}  {'VIBRAZ.':>7}  {'FREQ':>8}  {'TEMP':>7}  "
                  f"{'MODO':<10} SALUTE", GRIGIO))


# ===================== LE RIGHE DEL LAVORO =====================

def misura(edificio, tipo, seq, adesso, salute, freq_misura=None):
    """Una misura arrivata: colonne fisse. adesso: la parte "adesso" del gemello; salute: il voto.
    freq_misura: la frequenza DI QUESTO messaggio. Se il nodo non l'ha misurata (vibrazione sotto 2 volte il rumore)
    si scrive "--": il gemello ricorda l'ultima valida per i suoi conti, ma qui non va ripetuta come se fosse di adesso."""
    nome_tipo = NOMI_TIPO.get(tipo, str(tipo))
    evento = tipo in ("inizio_evento", "fine_evento")
    freq = "--" if freq_misura is None else f"{numero(freq_misura, 2)} Hz"
    temp = "--" if adesso.get("temp") is None else f"{numero(adesso['temp'], 1)} °C"
    modo = adesso.get("modo") or "normale"
    modo_testo = colore(f"{modo:<10}", AZZURRO if modo == "rinforzato" else None)
    in_evento = colore(" EVENTO", GIALLO) if adesso.get("evento_in_corso") else ""
    stampa(f"{ora():<9} {edificio:<3} {colore(f'{nome_tipo:<14}', FORTE if evento else None)} {str(seq):>4}  "
           f"{numero(adesso.get('rms'), 3):>7}  {freq:>8}  {temp:>7}  {modo_testo} "
           f"{colore(salute, COLORE_SALUTE.get(salute))}{in_evento}")


def fatto(edificio, testo, c=None, segno="●"):
    """Un fatto di un edificio (o di piu' edifici: "A, B"), con il suo colore."""
    chi = f"{edificio} " if edificio else ""
    stampa(f"{ora():<9} {colore(f'{segno} {chi}{testo}', c)}")


def ia(edificio, testo):
    """L'intelligenza artificiale: classificatore e rilevatore di anomalie, in viola."""
    fatto(edificio, testo, VIOLA, "◆")


def azione(edificio, testo, c=AZZURRO):
    """Un'azione verso l'esterno: comandi alle schede, Telegram, INGV."""
    fatto(edificio, testo, c, "»")


def problema(testo, edificio=None):
    fatto(edificio, testo, ROSSO, "⚠")


def servizio(testo):
    stampa(colore(f"{ora():<9} · {testo}", GRIGIO))
