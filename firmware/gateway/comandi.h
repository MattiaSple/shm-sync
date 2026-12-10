// =====================================================================
//  SHM-Sync gateway — COMANDI VERSO I NODI (contratto D, vedi INTERFACCE.md)
//  1. Ascolta il broker su "shm/comandi/<nodo>" (per esempio dai programmi Python).
//  2. Controlla che il comando sia nella lista: normale, rinforzato (1-30 min), stato.
//  3. Lo tiene da parte e lo trasmette via radio SUBITO DOPO il prossimo messaggio
//     di quel nodo: in quei 2 secondi il nodo e' in ascolto ("classe A" fatta a mano).
//  4. Quando il nodo conferma (messaggio "risposta_comando"), pubblica l'esito su
//     "shm/esiti/<nodo>": in_attesa, inviato, consegnato, scaduto, rifiutato, sostituito.
// =====================================================================
#pragma once
#include <ArduinoJson.h>

// ===================== COMANDI IN ATTESA (uno per nodo) =====================

struct ComandoInAttesa {
  bool     attivo;
  Comando  c;
  char     id[17];          // etichetta scelta da chi manda il comando (per riconoscere l'esito)
  uint32_t arrivoMs;        // quando e' arrivato dal broker
  uint8_t  tentativi;       // quante volte e' stato trasmesso al nodo
};

ComandoInAttesa inAttesa[NODI_MAX + 1];   // posizione = numero del nodo (la 0 non si usa)
uint8_t prossimoNumeroComando = 0;        // numero progressivo dei comandi (0-255, poi riparte)

uint8_t comandiInAttesa() {
  uint8_t n = 0;
  for (uint8_t i = 1; i <= NODI_MAX; i++) if (inAttesa[i].attivo) n++;
  return n;
}

// ===================== ESITI DA PUBBLICARE =====================
// Gli esiti non si pubblicano dentro la funzione che riceve il messaggio dal broker
// (la libreria MQTT in quel momento sta ancora leggendo): si mettono in una piccola coda
// e si pubblicano dal loop().

struct Esito {
  bool        usato;
  uint8_t     nodo;
  uint8_t     codice;
  uint8_t     minuti;
  uint8_t     numero;
  uint8_t     tentativi;
  char        id[17];
  const char *esito;        // "in_attesa", "inviato", "consegnato", ...
  const char *motivo;       // solo per "rifiutato" (altrimenti nullptr)
};

const uint8_t ESITI_MAX = 8;
Esito esiti[ESITI_MAX];

void esitoAggiungi(const ComandoInAttesa &a, const char *esito, const char *motivo = nullptr) {
  for (uint8_t i = 0; i < ESITI_MAX; i++) {
    if (!esiti[i].usato) {
      esiti[i].usato     = true;
      esiti[i].nodo      = a.c.nodo;
      esiti[i].codice    = a.c.codice;
      esiti[i].minuti    = a.c.minuti;
      esiti[i].numero    = a.c.numero;
      esiti[i].tentativi = a.tentativi;
      memcpy(esiti[i].id, a.id, sizeof(esiti[i].id));
      esiti[i].esito     = esito;
      esiti[i].motivo    = motivo;
      return;
    }
  }
  Serial.println(F("COMANDI: troppi esiti in attesa di pubblicazione, uno viene perso."));
}

void scriviJsonEsito(Print &uscita, const Esito &e) {
  uscita.print(F("{\"id\":\""));           uscita.print(e.id);
  uscita.print(F("\",\"nodo\":"));         uscita.print(e.nodo);
  uscita.print(F(",\"cmd\":\""));          uscita.print(nomeComando(e.codice));
  uscita.print(F("\",\"minuti\":"));       uscita.print(e.minuti);
  uscita.print(F(",\"numero\":"));         uscita.print(e.numero);
  uscita.print(F(",\"esito\":\""));        uscita.print(e.esito);
  uscita.print(F("\",\"tentativi\":"));    uscita.print(e.tentativi);
  if (e.motivo) { uscita.print(F(",\"motivo\":\"")); uscita.print(e.motivo); uscita.print('"'); }
  uscita.print(F(",\"ora\":"));
  if (oraValida) {
    char adesso[32];
    formattaOra(oraAdessoMs(), adesso, sizeof(adesso));
    uscita.print('"'); uscita.print(adesso); uscita.print('"');
  } else {
    uscita.print(F("null"));
  }
  uscita.print('}');
}

void pubblicaEsiti() {
  if (!mqtt.connected()) return;
  for (uint8_t i = 0; i < ESITI_MAX; i++) {
    if (!esiti[i].usato) continue;
    char topic[40];
    snprintf(topic, sizeof(topic), "%s/%u", TOPIC_ESITI, esiti[i].nodo);
    mqtt.beginMessage(topic, false, 1);
    scriviJsonEsito(mqtt, esiti[i]);
    if (!mqtt.endMessage()) return;                // riprovo al prossimo giro
    Serial.print(F("COMANDI: esito pubblicato su ")); Serial.print(topic); Serial.print(F(": "));
    scriviJsonEsito(Serial, esiti[i]); Serial.println();
    esiti[i].usato = false;
  }
}

// ===================== ARRIVO DI UN COMANDO DAL BROKER =====================

// La libreria MQTT chiama questa funzione per ogni messaggio sugli argomenti a cui siamo iscritti
void comandiRiceviMessaggio(int /* lunghezza del messaggio: la leggiamo a pezzi */) {
  String topic = mqtt.messageTopic();
  char json[200];
  int n = 0;
  while (mqtt.available() && n < (int)sizeof(json) - 1) json[n++] = (char)mqtt.read();
  json[n] = '\0';
  while (mqtt.available()) mqtt.read();            // un comando piu' lungo di cosi' non e' valido

  Serial.print(F("COMANDI: ricevuto su ")); Serial.print(topic); Serial.print(F(": ")); Serial.println(json);

  // Il numero del nodo e' l'ultima parte dell'argomento: "shm/comandi/1" -> 1
  ComandoInAttesa nuovo = {};
  long nodo = topic.substring(topic.lastIndexOf('/') + 1).toInt();
  nuovo.c.nodo = (nodo >= 1 && nodo <= NODI_MAX) ? (uint8_t)nodo : 0;

  // Il comando, per esempio {"cmd":"rinforzato","minuti":10,"id":"c42"}, letto con la libreria ArduinoJson
  JsonDocument doc;
  bool jsonOk = !deserializeJson(doc, json);         // deserializeJson risponde "nessun errore" se e' andata bene
  const char *cmd = doc["cmd"] | "";                 // "" se manca
  long minuti     = doc["minuti"] | 0;               // 0 se manca
  // "id" e' un'etichetta facoltativa scelta da chi manda il comando. Finisce dentro il JSON dell'esito:
  // teniamo solo lettere, numeri, '-', '_' e '.' (una virgoletta lo romperebbe).
  const char *id = doc["id"] | "";
  size_t k = 0;
  for (; *id && k < sizeof(nuovo.id) - 1; id++) {
    if (isalnum(*id) || *id == '-' || *id == '_' || *id == '.') nuovo.id[k++] = *id;
  }
  nuovo.id[k] = '\0';

  const char *motivo = nullptr;
  if (nuovo.c.nodo == 0)                    motivo = "numero di nodo non valido";
  else if (!jsonOk)                         motivo = "il messaggio non e' un JSON valido";
  else if (strcmp(cmd, "normale") == 0)     nuovo.c.codice = CMD_NORMALE;
  else if (strcmp(cmd, "stato") == 0)       nuovo.c.codice = CMD_STATO;
  else if (strcmp(cmd, "rinforzato") == 0) {
    nuovo.c.codice = CMD_RINFORZATO;
    if (minuti < 1 || minuti > RINFORZATO_MAX_MIN) motivo = "minuti fuori dai limiti (da 1 a 30)";
    else nuovo.c.minuti = (uint8_t)minuti;
  }
  else motivo = "comando non nella lista (normale, rinforzato, stato)";

  if (motivo) {
    Serial.print(F("COMANDI: rifiutato: ")); Serial.println(motivo);
    esitoAggiungi(nuovo, "rifiutato", motivo);
    return;
  }

  // Un solo comando in attesa per nodo: il nuovo sostituisce il vecchio
  ComandoInAttesa &posto = inAttesa[nuovo.c.nodo];
  if (posto.attivo) esitoAggiungi(posto, "sostituito");

  nuovo.c.numero = prossimoNumeroComando++;
  nuovo.arrivoMs = millis();
  nuovo.attivo   = true;
  posto = nuovo;
  esitoAggiungi(posto, "in_attesa");

  Serial.print(F("COMANDI: per il nodo ")); Serial.print(posto.c.nodo);
  Serial.print(F(" -> ")); Serial.print(nomeComando(posto.c.codice));
  if (posto.c.codice == CMD_RINFORZATO) { Serial.print(' '); Serial.print(posto.c.minuti); Serial.print(F(" min")); }
  Serial.print(F(" (n.")); Serial.print(posto.c.numero);
  Serial.println(F("): lo spedisco al prossimo messaggio del nodo."));
}

// Chiamata da rete.h ogni volta che il gateway si (ri)collega al broker
void comandiIscriviti() {
  mqtt.onMessage(comandiRiceviMessaggio);
  if (mqtt.subscribe(TOPIC_COMANDI, 1)) {
    Serial.print(F("MQTT: in ascolto dei comandi su ")); Serial.println(TOPIC_COMANDI);
  } else {
    Serial.println(F("MQTT: iscrizione ai comandi NON riuscita."));
  }
}

// ===================== CONSEGNA AL NODO =====================

// Trasmette il comando via radio (il modulo LoRa lo manda a tutti: solo il nodo giusto lo usa)
void radioInviaComando(const Comando &c) {
  uint8_t p[COMANDO_LUNGHEZZA];
  codificaComando(c, p);
  delay(COMANDO_RITARDO_MS);         // il nodo ha appena finito di trasmettere: gli lasciamo il tempo di ascoltare
  e220.sendMessage(p, COMANDO_LUNGHEZZA);   // la libreria aspetta da sola che il modulo abbia finito (pin AUX)
}

// Da chiamare per ogni pacchetto valido di un nodo
void comandiDopoPacchetto(const MisuraNodo &m) {
  if (m.nodo < 1 || m.nodo > NODI_MAX) return;
  ComandoInAttesa &a = inAttesa[m.nodo];
  if (!a.attivo) return;

  // 1. E' la conferma del nostro comando? (il nodo rimanda numero e codice nei byte 26-27)
  if (m.tipo == RISPOSTA_COMANDO) {
    uint8_t numero = m.durataS >> 8;
    uint8_t codice = m.durataS & 0xFF;
    if (numero == a.c.numero && codice == a.c.codice) {
      Serial.print(F("COMANDI: il nodo ")); Serial.print(m.nodo);
      Serial.print(F(" conferma il comando n.")); Serial.print(numero); Serial.println(F(" -> consegnato."));
      esitoAggiungi(a, "consegnato");
      a.attivo = false;
      return;
    }
  }

  // 2. Troppi tentativi senza conferma: il comando scade
  if (a.tentativi >= COMANDO_TENTATIVI_MAX) {
    Serial.print(F("COMANDI: nessuna conferma dal nodo ")); Serial.print(m.nodo);
    Serial.println(F(" dopo 3 tentativi -> scaduto."));
    esitoAggiungi(a, "scaduto");
    a.attivo = false;
    return;
  }

  // 3. Il nodo ha appena parlato, quindi ora ascolta: gli mandiamo il comando
  a.tentativi++;
  radioInviaComando(a.c);
  Serial.print(F("COMANDI: trasmesso al nodo ")); Serial.print(m.nodo);
  Serial.print(F(" (tentativo ")); Serial.print(a.tentativi); Serial.print(F(" di "));
  Serial.print(COMANDO_TENTATIVI_MAX); Serial.println(F("), aspetto la conferma."));
  esitoAggiungi(a, "inviato");
}

// Da chiamare continuamente in loop(): comandi scaduti ed esiti da pubblicare
void comandiControlla() {
  for (uint8_t i = 1; i <= NODI_MAX; i++) {
    if (inAttesa[i].attivo && millis() - inAttesa[i].arrivoMs > COMANDO_SCADENZA_MS) {
      Serial.print(F("COMANDI: il comando per il nodo ")); Serial.print(i);
      Serial.println(F(" non e' stato confermato in 15 minuti -> scaduto."));
      esitoAggiungi(inAttesa[i], "scaduto");
      inAttesa[i].attivo = false;
    }
  }
  pubblicaEsiti();
}
