# Test fisico al banco: LangBrain con una NUCLEO-H753ZI

Questo branch registra una prova di LangBrain su hardware vero: una scheda NUCLEO-H753ZI con un sensore di temperatura e umidità
e un servo. La scheda espone i tre dispositivi via HTTP sulla LAN e LangBrain li legge e li comanda con l'adattatore `http`,
come farebbe con un impianto reale. Il branch contiene il codice di LangBrain usato durante la prova e il firmware della scheda.

## La scheda

| | |
|---|---|
| Board | ST NUCLEO-H753ZI (NUCLEO-144) |
| MCU | STM32H753ZI, Arm Cortex-M7 |
| Clock di sistema | 64 MHz (`cabinPoc.ioc`) |
| RTOS e rete | FreeRTOS, lwIP 2.2.1 con DHCP |
| Ethernet | RMII, PHY LAN8742 della Nucleo; MAC `02:80:E1:00:00:01` (amministrato localmente) |
| Indirizzo | da DHCP; se non arriva entro 10 s dal collegamento del cavo, `192.168.10.51/24`, gateway `192.168.10.1`. Durante la prova: `172.16.1.61` |
| UART di debug | USART3 (PD8 TX, PD9 RX), porta seriale virtuale dell'ST-LINK, 115200 8N1: stampa indirizzo IP e ogni richiesta HTTP |
| Watchdog | IWDG1, circa 512 ms, rinfrescato dal task del LED |
| LED | LD1 verde (PB0), lampeggia ogni 500 ms |

### Collegamenti

| Dispositivo | Pin | Note |
|---|---|---|
| DHT11 (temperatura e umidità) | PE9, D6 del connettore Arduino | open-drain con pull-up interna; una lettura ogni 10 s, si conserva l'ultima valida |
| Servo | PD15, TIM4 CH4 (PWM) | `ON` = 2000 µs, `OFF` = 1000 µs; all'accensione va in `OFF` e si muove solo su un POST |

Il servo non ha un feedback di posizione: il firmware considera raggiunta la posizione dopo 500 ms e risponde al POST entro 1,9 s.

### API HTTP della scheda (porta 8080)

Ogni richiesta richiede `Authorization: Bearer <token>`.

| Metodo | Percorso | Dispositivo LangBrain |
|---|---|---|
| GET | `/devices/temperature` | `banco_temperatura` |
| GET | `/devices/humidity` | `banco_umidita` |
| GET, POST | `/devices/servo` | `banco_servo` |

Il token si sceglie quando si compila il firmware (`-DLANGBRAIN_TOKEN=<token>`). Il valore di default di `CMakeLists.txt` è un
token di prova, dichiarato non segreto: va bene solo al banco.

## Il firmware

Si trova in [`firmware/`](firmware/). È una copia del progetto `langbrain-node` (commit `f771ed0`, "servo, dht, server http
funzionanti") con due modifiche non ancora committate in quel progetto:

- `Core/Src/main.c`: all'avvio azzera con scritture a 64 bit le sezioni NOLOAD della RAM (descrittori Ethernet, memoria di
  lwIP, buffer DMA, heap di FreeRTOS). Senza questo passaggio, dopo uno spegnimento la RAM con ECC non ancora inizializzato
  provocava un BusFault alla prima ricezione Ethernet.
- `firmware/platform/network/src/ethernetif.c`: alla ricezione Ethernet invalida la cache dati solo se è accesa. Oggi è spenta,
  e dopo l'accensione l'invalidazione per indirizzo trovava le RAM della cache non inizializzate: anche qui finiva in un
  BusFault.

Non sono inclusi `build/` né il binario `langbrainNode.bin`, che risale a prima di queste modifiche.
[`firmware/NOTE_PORTING.md`](firmware/NOTE_PORTING.md) racconta da dove viene il progetto e cosa è stato tolto. È stata scritta
prima del server HTTP, del servo e del DHT11, quindi in alcuni punti non è aggiornata.

Per compilare e caricare il firmware:

```powershell
cd banco/nucleo-h753zi/firmware
cmake --preset Release -DLANGBRAIN_TOKEN=<token>
cmake --build --preset Release
# poi carica build/Release/langbrainNode.elf con STM32CubeProgrammer o dall'IDE
cmake --preset HostDebug; cmake --build --preset HostDebug; ctest --preset HostDebug --output-on-failure   # test host
```

## LangBrain durante la prova

- `configurazione.toml`: i tre dispositivi `banco_servo`, `banco_umidita` e `banco_temperatura` con `adattatore = "http"`,
  insieme al prompt del Brain per le escalation del banco (ON sopra 29 °C, OFF sotto 28 °C).
- `.env` (non nel repository): `NODO_TOKEN` con lo stesso token compilato nel firmware.
- Avvio con `python -m app.serve` su Windows, Postgres con `docker compose up -d postgres`.

Il codice provato è il commit `a6aaa62` più una sola modifica: `app/MAO/model_access_object.py` non passa più `temperature`
alla chiamata Anthropic (aggiramento della issue #16, non la sua correzione).

Questo branch contiene anche due correzioni arrivate dopo la prova, quindi **non provate al banco**:

- `app/serve.py`: Ctrl+C chiude il server anche su Windows (issue #17).
- `app/api/main.py`: `POST /effectors/reconcile` e la riconciliazione periodica includono sempre i dispositivi veri dichiarati
  in `configurazione.toml`. Prima includevano solo quelli già usati nel processo che riceveva la richiesta, e con più worker
  la risposta era spesso vuota. Corrisponde alla prima osservazione della sezione 5 dei risultati.

Il difetto principale emerso dalla prova non è corretto in questo branch: con `ACTION` il sotto-agente invia sempre
`valore_attivo`, quindi un organo può accendere il servo ma non spegnerlo (issue #19).

## Risultati

Il resoconto completo è in [RISULTATI.md](RISULTATI.md). In breve:

- Il firmware ha superato tutte le prove senza LangBrain (F1-F11): DHCP e indirizzo di riserva, letture, comandi, ripetizioni,
  valori non ammessi, token sbagliato.
- LangBrain legge la scheda e la comanda: un `ACTION` del modello ha portato il servo in ON (C2), un'escalation con dato
  impossibile è stata respinta dal Brain (C3). Circa 15 minuti di interrogazioni ogni 30 s senza errori di trasporto.
- **La prova 3.4 è fallita:** sotto 28 °C il servo doveva tornare in OFF, ma alla scheda non è arrivato nessun `POST` (#19).
- Non verificati: il movimento fisico del servo il 15 dicembre (mancava l'alimentazione a 5 V), un OFF deciso da un agente,
  i guasti di rete e il funzionamento oltre i 15 minuti.
