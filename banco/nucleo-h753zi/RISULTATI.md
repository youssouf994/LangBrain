# Prova di LangBrain su hardware reale (14-15 dicembre 2026)

Prima prova di LangBrain con un dispositivo fisico al posto degli effettori simulati. Fino a qui l'adattatore HTTP era dichiarato "mai provato su un gateway o su hardware reali".

In sintesi: la catena sensore, scheda, LangBrain, modello, attuatore funziona nei due sensi. La prova ha fatto emergere tre difetti di LangBrain, uno dei quali impedisce a un agente di spegnere un dispositivo a due stati (#19).

## 1. Cosa è stato fatto

### Giorno 1: il nodo

1. **Scelta della base.** Il firmware di partenza previsto (`mq2_multiTask`, Arduino UNO R4) è risultato legato ai registri Renesas. Si è partiti invece da cabinPoc, che su NUCLEO-H753ZI aveva già Ethernet e lwIP provati sulla scheda.
2. **Copia ridotta.** Da cabinPoc (ramo `poc`, commit `6e353b2`) sono stati copiati in una cartella separata, `langbrain-node`, solo i file necessari: 427 file, senza Modbus, MQTT, TLS, OTA, configurazione firmata, certificati e chiavi. Il repo di origine non è stato modificato.
3. **Rete.** Aggiunti il DHCP e un indirizzo statico di riserva dopo 10 s. MAC amministrato localmente, diverso da quello di cabinPoc.
4. **Periferiche.** Dal `.ioc` sono state spente quelle non più usate ed è stato configurato TIM4 canale 4 in PWM su PD15 per il servo.
5. **Sensore e attuatore.** DHT11 su PE9, servo in PWM a 50 Hz con due posizioni.
6. **Server HTTP.** Server in chiaro sulla porta 8080, scritto sulle API netconn di lwIP, con il contratto che l'adattatore `http` di LangBrain si aspetta.

### Giorno 2: LangBrain

7. **Configurazione.** Tre dispositivi con `adattatore = "http"` in `configurazione.toml`, token Bearer in `.env`.
8. **Gerarchia.** Un organo, `organ_banco` (livello 1, padre `Brain`), che gestisce `banco_servo`. Le letture arrivano a ogni ciclo come `signals` con `agent_owner = "organ_banco"`.
9. **Prompt.** Regola a soglia con isteresi nell'organo; nel Brain, criterio per approvare o respingere un'escalation e rifiuto nel dubbio.
10. **Cicli.** Prima lanciati a mano con `POST /graph/run`, poi da un ciclo automatico ogni 30 s che chiama il modello solo quando la lettura cambia.

## 2. Banco di prova

| Elemento | Dettaglio |
|---|---|
| Scheda | NUCLEO-H753ZI, FreeRTOS, lwIP su Ethernet |
| Sensore | DHT11 su PE9, letto ogni 10 s; i GET rispondono con l'ultima lettura valida |
| Attuatore | Servo su PD15 (TIM4 CH4, 50 Hz); ON = 2000 µs, OFF = 1000 µs, posizione mantenuta |
| Rete | DHCP (172.16.1.42 il 14, 172.16.1.61 il 15); PC su un'altra sottorete, instradata |
| LangBrain | commit `a6aaa62` più la correzione del difetto 1, su Windows |
| Modello | provider `anthropic`, `claude-fable-5-2` |

Dimensioni del firmware con il server HTTP (Release): FLASH 97 796 B, DTCM 22 688 B.

### Contratto esposto dalla scheda

- `GET /devices/humidity`, `/devices/temperature`, `/devices/servo` rispondono `{"value": ...}`.
- `POST /devices/servo` con `{"value": "ON"|"OFF", "command_id": "..."}`.
- Token Bearer obbligatorio. Le ripetizioni sono riconosciute sugli ultimi 8 `command_id`.
- Stati: 200 eseguito, già in posizione o ripetizione; 400 richiesta non valida; 401 token; 404, 405; 409 rifiuto del sequencer; 500 guasto dell'attuatore; 503 lettura assente o più vecchia di 60 s.

### Dispositivi in `configurazione.toml`

| Nome | Valori | Indirizzo |
|---|---|---|
| `banco_servo` | `["ON", "OFF"]`, `valore_attivo = "ON"` | `/devices/servo` |
| `banco_umidita` | intervallo 0-100, `%` | `/devices/humidity` |
| `banco_temperatura` | intervallo -10-60, `°C` | `/devices/temperature` |

## 3. Prove e risultati

### 3.1 Firmware, senza LangBrain

| # | Prova | Risultato |
|---|---|---|
| F1 | Avvio senza server DHCP sul cavo | Dopo 10 s indirizzo statico 192.168.10.51 |
| F2 | Avvio su rete con DHCP | Indirizzo dal DHCP, stampato sulla seriale |
| F3 | Stabilità dopo la rimozione del watchdog e delle periferiche non usate | Nessun riavvio spontaneo |
| F4 | Lettura del DHT11 ogni 2 s (task di prova) | Valori stabili: 25,1-25,2 °C, 23 % |
| F5 | Servo comandato da un task di prova, alternanza ogni 3 s | Si muove, esito `executed` a ogni comando |
| F6 | `GET` di umidità, temperatura e stato del servo | 200 con valori plausibili (22,0 %, 25,0 °C, `OFF`) |
| F7 | `POST` ON, poi rilettura | 200 `executed`, stato `ON` |
| F8 | Stesso `command_id` ripetuto | 200 `duplicate`, nessuna manovra |
| F9 | Valore non ammesso (`MEZZO`) | 400 `invalid value` |
| F10 | Richiesta con token sbagliato | 401 `unauthorized` |
| F11 | `POST` OFF | 200 `executed` |

### 3.2 LangBrain verso la scheda, senza modello

| # | Prova | Risultato |
|---|---|---|
| L1 | `GET /effectors/banco_umidita` | Valore letto dalla scheda |
| L2 | `POST /effectors/reconcile` | `allineato`, valore 22.0 |
| L3 | `POST /effectors` su `banco_servo` | Esito non annotato durante la prova |

### 3.3 Cicli con il modello, regola sull'umidità

Regola: ON sopra 50 %, OFF sotto 45 %, dato fuori da 0-100 all'operatore superiore.

| # | Lettura | Decisione | Risultato |
|---|---|---|---|
| C1 | 21-22 % (reale) | `NONE` | Nessuna azione |
| C2 | 65 % (forzata) | `ACTION` | `applied=True`: comando ON accettato dalla scheda |
| C3 | 165 % (forzata) | `ESCALATE` | Il Brain respinge l'escalation, nessun comando |
| C4 | Ripresa con `APPROVA` di un ciclo in pausa per errore del modello | | Ciclo completato |

### 3.4 Ciclo automatico, regola sulla temperatura

Regola: ON sopra 29 °C, OFF sotto 28 °C, niente tra 28 e 29. Il sensore è stato scaldato a mano. Il servo era in ON dalla prova C2.

| Temperatura | Messaggio dell'organo | Lettura corretta |
|---|---|---|
| 24,6 | `banco_servo già impostato` | Il modello ha deciso ACTION per OFF; il codice ha inviato ON |
| 26,4 | `banco_servo già impostato` | Come sopra |
| 28,3 | `Nessuna azione necessaria` | Corretto: fascia intermedia |
| 27,5 | `banco_servo già impostato` | Come la prima riga |
| 26,9 | `banco_servo già impostato` | Come la prima riga |
| 26,3 | `banco_servo già impostato` | Come la prima riga |
| 27,6 | `banco_servo già impostato` | Come la prima riga |
| 30,3 | `Nessuna azione necessaria` | Corretto: servo già ON |
| 32,5 | `Nessuna azione necessaria` | Corretto: servo già ON |

**Esito: prova fallita.** Sotto 28 °C il servo doveva tornare in OFF e non l'ha fatto. In tutta la sessione la seriale della scheda riporta solo `GET` con stato 200 e nessun `POST`. La causa è il difetto 3.

La parte di trasporto ha invece retto: circa 15 minuti di interrogazioni ogni 30 s senza errori, con letture coerenti tra scheda e LangBrain.

## 4. Difetti trovati in LangBrain

| # | Issue | Difetto | Stato |
|---|---|---|---|
| 1 | #16 | Il provider Anthropic fallisce a ogni chiamata: `_chiedi_modello` passa `temperature` a `messages.create`, che in `anthropic==1.15.0` non lo accetta | Corretto in locale togliendo il parametro |
| 2 | #17 | `python -m app.serve` su Windows non si chiude con Ctrl+C | Aperto, causa non confermata |
| 3 | #19 | Con `ACTION` viene sempre inviato `valore_attivo`: un agente non può scegliere il valore, quindi non può spegnere un dispositivo ON/OFF | Aperto, correzione proposta nella issue |

Il difetto 3 è il più rilevante: riguarda qualunque dispositivo a due stati. Il messaggio "già impostato" lo nascondeva, perché non dice quale valore è stato confrontato.

## 5. Osservazioni

- Gli effettori vengono creati al primo uso: la riconciliazione elenca solo quelli già letti o comandati.
- Non esiste un modo per dichiarare un dispositivo di sola lettura. Un comando a un sensore viene rifiutato dalla scheda con 405.
- `GET /effectors/reconcile`, per esempio dal browser, viene letto come lettura di un dispositivo chiamato "reconcile" e risponde con un messaggio fuorviante.
- Dopo un'escalation respinta il dispositivo resta bloccato fino al TTL o a `DELETE /events/reset-conflicts/<target>`.
- Con la scheda spenta la riconciliazione registra `RECONCILED_UNREACHABLE`, come previsto.
- Un errore del modello mette il grafo in pausa con `llm_failure_human_intervention` senza comandare nulla, e l'interrupt riporta la causa: è stato così che si è trovato il difetto 1.
- In Windows PowerShell 5.1 le lettere accentate delle risposte compaiono alterate ("giÃ "): è la decodifica del client, non dell'API.
- Senza un filtro sul cambiamento della lettura, un ciclo ogni 30 s vorrebbe dire quasi 2900 chiamate al modello al giorno.

## 6. Cosa non è stato verificato

- **Movimento fisico del servo il 15 dicembre.** Mancava l'alimentazione a 5 V. Il movimento è stato verificato il 14 con comandi diretti (F5, F7, F11). Il 15 è verificato solo che la scheda accetta i comandi di LangBrain. Il firmware non ha un ritorno di posizione: dichiara la manovra riuscita dopo 500 ms.
- **Ritorno in OFF deciso da un agente.** Impossibile finché il difetto 3 è aperto.
- **ON deciso su una lettura reale.** L'unico ON di un agente è avvenuto con un valore forzato (C2).
- Guasti di rete, timeout e riavvii della scheda durante un comando.
- Interruttore di circuito del dispositivo e rilevamento della deriva nella riconciliazione.
- Più nodi insieme e richieste contemporanee.
- Funzionamento prolungato oltre i 15 minuti.
- Sicurezza: token di prova, in chiaro su HTTP.

## 7. Prossimi passi

1. Correggere il difetto 3 (#19) e ripetere la prova 3.4: sotto 28 °C deve arrivare alla scheda un `POST` con `OFF`.
2. Ripetere C2 e la 3.4 con il servo alimentato, annotando il movimento.
3. Adattare `run_loop.py` ai dispositivi veri, al posto del ciclo lanciato da PowerShell.
4. Provare i guasti: scheda spenta durante un comando, cavo staccato, timeout.
