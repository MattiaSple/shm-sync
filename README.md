# SHM-Sync · Gli edifici che avvisano da soli

**Un prototipo che controlla la salute degli edifici, pensato per le scuole, e avvisa da solo quando qualcosa cambia.**

Progetto d'esame del corso *IoT and 3D Intelligent Systems* · Università di Modena e Reggio Emilia

**Mattia Splendiani · Francesco D'Asaro**

[![Guarda il video: una scossa, dal sensore al messaggio sul telefono](docs/video/copertina.jpg)](docs/video/terremoto.mp4)

▶️ **[Guarda il video (56 secondi)](docs/video/terremoto.mp4)**: scuotiamo due edifici del prototipo, il sistema capisce che è una scossa, chiede conferma all'INGV e alla fine dice edificio per edificio chi è sano e chi va controllato.

---

## Il problema

Un edificio può cambiare in silenzio: una crepa, un cedimento, una scossa. Spesso ce ne accorgiamo tardi, quando riparare costa molto di più. I controlli di oggi si fanno ogni tanto, a mano.

## L'idea

**Un controllo medico, ogni giorno.** Come un medico confronta i tuoi valori con quelli di quando stavi bene, SHM-Sync confronta ogni edificio con una **«fotografia da sano»** e avvisa solo quando qualcosa cambia davvero.

Guarda due «segni vitali»:
- **la nota dell'edificio**: ogni edificio vibra con una sua frequenza. Se perde rigidezza, la nota si abbassa;
- **l'inclinazione**: se l'edificio si piega, anche di poco, il sensore se ne accorge.

![L'idea](docs/slide/slide-03.png)

## Cosa abbiamo costruito

- **In ogni edificio un piccolo dispositivo** (Arduino, un sensore di movimento e un termometro) che misura di continuo.
- **I dispositivi parlano via radio** con un ricevitore, che porta i dati su Internet.
- **Nel cloud** i dati vengono salvati e mostrati in un **cruscotto**.
- **Un programma**, il «gemello digitale» di ogni edificio, dà un voto: **sano, attenzione o allarme**, e quando cambia avvisa l'ingegnere **su Telegram**, con il motivo e cosa controllare.
- **Se più edifici vibrano insieme**, il sistema chiede all'**INGV** se c'è stato un terremoto.
- **Due modelli di intelligenza artificiale**: uno riconosce **che tipo di vibrazione** era (scossa, traffico o lavori), l'altro si accorge quando un edificio **si comporta in modo diverso dal solito**.

![Il sistema in un disegno](docs/slide/slide-08.png)

## Come una misura diventa un avviso

![Come una misura diventa un avviso](docs/slide/slide-16.png)

Il voto cambia solo se **tre misure di fila** sono d'accordo, così un disturbo isolato non fa scattare niente. Se a non funzionare è il sistema stesso (un dispositivo spento, un sensore guasto), l'ingegnere riceve un messaggio diverso: **«problema tecnico»**, non un allarme.

## L'intelligenza artificiale

**Le regole decidono, l'intelligenza artificiale informa.** Il voto lo danno regole chiare, che si possono spiegare. L'IA aggiunge informazioni: che tipo di vibrazione era, e se l'edificio si comporta in modo insolito.

![L'intelligenza artificiale](docs/slide/slide-17.png)

## Vantaggi e limiti

| Vantaggi | Limiti, detti da noi |
|---|---|
| Avvisa da solo, sul telefono, senza dover guardare grafici | Il sensore è economico: va bene per un prototipo, non per un edificio vero |
| Il voto si basa su regole chiare: si può sempre spiegare perché ha avvisato | Il danno l'abbiamo mostrato su un edificio simulato |
| Distingue un possibile danno da un problema tecnico | L'intelligenza artificiale ha imparato da vibrazioni simulate |
| Confronta più edifici: capisce se è una scossa o un evento locale | Il programma che decide gira su un PC, non su un server |
| Costa poco ed è costruito con servizi gratuiti | Non distingue un danno da un peso in più, come la neve: decide l'ingegnere |

![I limiti e cosa abilita il sistema](docs/slide/slide-19.png)

## Rifarlo da zero

🔧 **[La guida passo passo](docs/GUIDA.md)**: componenti, collegamenti, servizi cloud e programmi, per rimettere in piedi tutto il sistema.

## Le slide

Tutte le slide della presentazione sono nella cartella [`docs/slide`](docs/slide).

## Com'è fatto il repository

| Cartella | Cosa c'è |
|---|---|
| [`firmware/`](firmware) | il programma dei dispositivi negli edifici (`nodo_1_dht22`, `nodo_2_ds18b20`) e del ricevitore (`gateway`), per Arduino |
| [`python/`](python) | il gemello digitale, il voto, gli avvisi su Telegram, i due modelli di intelligenza artificiale e l'edificio virtuale |
| [`cloud/`](cloud) | le regole del broker MQTT e il cruscotto di Grafana |
| [`docs/`](docs) | le slide, il video e come si parlano i pezzi del sistema ([`INTERFACCE.md`](docs/INTERFACCE.md)) |

<details>
<summary><b>Per chi è tecnico</b></summary>

- **Nodi:** Arduino UNO R3, accelerometro MPU-6050 (100 letture al secondo), temperatura con DHT22 o DS18B20, radio LoRa E220 a 868 MHz. Ogni 5,12 s il nodo riassume le vibrazioni (RMS, picco, frequenza propria con FFT, 4 bande, inclinazione) e manda via radio un pacchetto da 32 byte.
- **Gateway:** Arduino UNO R4 WiFi: controlla il pacchetto, lo traduce in JSON e lo pubblica sul broker MQTT (EMQX Cloud, TLS).
- **Dati:** le regole di EMQX scrivono ogni misura in InfluxDB Cloud; Grafana Cloud la mostra con query SQL.
- **Ragionamento (Python):** un gemello digitale per edificio, voto con soglie e regola dei 3 di fila, correzione della frequenza per la temperatura, confronto tra edifici e con l'API dell'INGV, sorveglianza rinforzata, avvisi su Telegram.
- **Intelligenza artificiale:** classificatore Random Forest (scossa, traffico, lavori) e rilevatore di anomalie Local Outlier Factor, con scikit-learn.

Per provarlo: copia `python/impostazioni_esempio.ini` in `python/impostazioni.ini` e `firmware/gateway/arduino_secrets_esempio.h` in `firmware/gateway/arduino_secrets.h`, e scrivi i tuoi valori. Le dipendenze Python sono in `python/requirements.txt`.

</details>

---

Grazie al prof. del corso *IoT and 3D Intelligent Systems* per i consigli lungo la strada.
