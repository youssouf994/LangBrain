# Note di porting: da cabinPoc a langbrain-node

Copia ridotta di cabinPoc (ramo `poc`, commit `6e353b2`, 14 dicembre 2026), fatta per un esperimento personale: un nodo su NUCLEO-H753ZI che prenderà un indirizzo sulla LAN e servirà un piccolo server HTTP in chiaro. Il server non c'è ancora. Questa cartella non resta allineata a cabinPoc.

Oggi il firmware fa quattro cose:

- avvia HAL, clock e FreeRTOS;
- avvia lwIP chiedendo l'indirizzo al DHCP; se non arriva entro 10 s dal collegamento del cavo usa 192.168.10.51/24 con gateway 192.168.10.1;
- fa lampeggiare il LED verde (LD1, PB0) ogni 500 ms e rinfresca l'IWDG;
- stampa l'indirizzo IP sulla UART di debug (USART3, porta seriale virtuale dell'ST-LINK, 115200 8N1) quando cambia e comunque ogni 10 s.

Il MAC è `02:80:E1:00:00:01`, amministrato localmente. cabinPoc usa `00:80:E1:00:00:00`, quindi le due schede possono stare sulla stessa LAN.

## Comandi

```powershell
cmake --preset Debug
cmake --build --preset Debug          # anche Release
cmake --preset HostDebug
cmake --build --preset HostDebug
ctest --preset HostDebug --output-on-failure
```

## 1. File copiati

Sono stati copiati solo i file tracciati da git in cabinPoc: 427 file, senza `build/`. Prima della copia ho cercato certificati e chiavi nella cartella: nessuno.

**Copiati per intero:**

| Cartella | File | Note |
|---|---|---|
| `Drivers/CMSIS/` | 37 | |
| `Drivers/STM32H7xx_HAL_Driver/` | 77 | tutta la HAL che il CMake generato da CubeMX elenca, anche quella di periferiche non usate (flash, i2c, iwdg, rtc, lptim, usart) |
| `Drivers/BSP/` | 6 | BSP della Nucleo (LED, pulsante, COM1) e PHY LAN8742 |
| `Middlewares/Third_Party/FreeRTOS/` | 37 | |
| `Middlewares/Third_Party/LwIP/` | 224 | lwIP 2.2.1 senza `src/apps/mqtt`, `sntp`, `http` e `altcp_tls` |

**File del progetto, invariati:**

- `cabinPoc.ioc`, `.mxproject`, `STM32H753xx_FLASH.ld`, `startup_stm32h753xx.s`, `.gitignore`
- `cmake/gcc-arm-none-eabi.cmake`, `cmake/starm-clang.cmake`, `cmake/stm32cubemx/CMakeLists.txt`
- `Core/Inc/main.h`, `stm32h7xx_hal_conf.h`, `stm32h7xx_it.h`, `stm32h7xx_nucleo_conf.h`
- `Core/Src/freertos.c`, `stm32h7xx_hal_msp.c`, `stm32h7xx_hal_timebase_tim.c`, `syscalls.c`, `sysmem.c`, `system_stm32h7xx.c`
- `firmware/platform/network/src/ethernetif.c`, `include/ethernetif.h`
- `firmware/devices/drivers/dht11/` (CMake, `Dht11Frame`, `Dht11Driver`)
- `firmware/ports/include/IAmbientSensor.hpp`, `ISingleWireSampler.hpp`, `IBreakerActuator.hpp`
- `firmware/platform/stm32/Stm32SingleWireSampler.{hpp,cpp}`, `Stm32GpioBreakerActuator.{hpp,cpp}`
- `firmware/application/commands/BreakerActuatorSequencer.{hpp,cpp}`

**File del progetto, modificati** (dettagli nella sezione 2):

- `Core/Src/main.c` e `Core/Src/stm32h7xx_it.c`: solo nelle sezioni `USER CODE`
- `Core/Inc/FreeRTOSConfig.h`: un commento nella sezione `USER CODE`
- `Core/Inc/lib.h`
- `firmware/platform/network/include/lwipopts.h`, `EthernetNetwork.{hpp,cpp}`
- `firmware/application/commands/include/BreakerCommand.hpp`, `CommandOutcome.hpp`

**File riscritti o nuovi:**

- `CMakeLists.txt`, `CMakePresets.json` (`Debug`, `Release`, `HostDebug`)
- `firmware/ports/CMakeLists.txt`, `firmware/platform/stm32/CMakeLists.txt`, `firmware/platform/network/CMakeLists.txt`, `firmware/application/commands/CMakeLists.txt`
- `Core/Src/app.cpp`: nuovo, 181 righe; l'`app.cpp` di cabinPoc ne aveva 2716
- `tests/CMakeLists.txt`, `tests/unit/Dht11FrameExampleTests.cpp`

L'eseguibile si chiama `langbrainNode.elf`. Il `.ioc` dichiara ancora `ProjectName=cabinPoc`, ma il CMake generato usa `${CMAKE_PROJECT_NAME}`, quindi la differenza non pesa.

**Non copiati:** tutto il resto, cioè:

- Modbus, profili e driver del 7SR10, scheduler di polling, supervisione;
- configurazione firmata, log in flash, OTA, codici di stato;
- mbedTLS e `cred/`, che contiene certificati e chiavi;
- `tests/vectors`, `tools/`, Renode, `docs/`, i file `decisioni-*`;
- `CLAUDE.md`, `newlib_lock_glue.c` e `stm32_lock.h`: il link non li chiede.

## 2. Dipendenze tagliate e come

| Dove | Dipendenza da codice scartato | Taglio |
|---|---|---|
| `Core/Src/stm32h7xx_it.c` | `app_flash_ecc_nmi()` (NMI, ECC del log in flash), `app_fault_reset()` (HardFault, MemManage, BusFault e UsageFault: registro dei reset), `app_critical_exti_10_15()` (ingressi critici), `#include "lib.h"` | Righe tolte dalle sezioni `USER CODE`. I fault restano nel ciclo infinito generato e l'IWDG riavvia dopo ~0,5 s. In Debug l'IWDG è fermo quando il core è fermo al debugger, quindi il fault si può ispezionare. `BSP_PB_IRQHandler` resta. |
| `Core/Inc/lib.h` | `app_run`, `app_fault_reset`, `app_critical_exti_10_15`, `app_flash_ecc_nmi` | Resta solo `app_init()`. |
| `Core/Src/main.c`, `USER CODE` | Fasi d'avvio legate a `BootFailureCodes.hpp` (supervisione); `Error_Handler` che riavviava se falliva la UART del Modbus | Tolti gli `_Static_assert` verso `BootFailureCodes.hpp`. `BOOT_STAGE_MODBUS_UART` diventa `BOOT_STAGE_USART1`. `Error_Handler` riavvia solo a scheduler avviato; prima dello scheduler l'avvio prosegue senza la periferica guasta. La maschera `boot_init_failure_mask()` resta e `app.cpp` la stampa all'avvio. Il task di default chiama `app_init()` e poi resta fermo. La sezione `MACADDRESS` imposta il MAC nuovo. |
| `Core/Src/main.c`, codice generato | Inizializzazione di USART1+DMA, IWDG1, RTC e LPTIM1 | Lasciata com'è, così una rigenerazione da CubeMX dà lo stesso file. Vedi la sezione 3. |
| `ucHeap` (heap di FreeRTOS, 48 KiB in `.d1_memory`) | Era definito in `runtime_tasks.cpp`, non copiato | Ora è definito in `app.cpp`, con la stessa sezione e lo stesso allineamento. Aggiornato il commento in `FreeRTOSConfig.h`. |
| `lwipopts.h` | TLS (`LWIP_ALTCP*`, `ALTCP_MBEDTLS_*`), MQTT (`MQTT_*`), SNTP (`SNTP_*` e `app_sntp_set_time`, che stava in `app.cpp`) | Blocchi tolti, `LWIP_ALTCP 0`, `LWIP_DHCP 1`. Invariati: `TCP_MSS`, `TCP_WND` (6×MSS), `TCP_SND_BUF`, `MEM_SIZE` (64 KiB), `PBUF_POOL_*`, `MEMP_*` (compreso `MEMP_NUM_SYS_TIMEOUT`: il conto interno di lwIP include già i timer di DHCP e ACD), stack e priorità del thread tcpip. |
| `firmware/platform/network/CMakeLists.txt` | `mbedtls`, `application_publishing`, `application_commands`, `platform_crypto`, `services_*`, sorgenti di MQTT, SNTP, client HTTP e altcp | Riscritto: lwIP base con `dhcp.c` e `acd.c` aggiunti, più `ethernetif.c`, `EthernetNetwork.cpp` e `lan8742.c`. |
| `EthernetNetwork` | Nessuna (era già isolato); in cabinPoc usava solo l'indirizzo statico | Aggiunti il DHCP e la riserva statica (`NetworkConfig`), `address()` e `addressSource()`. Il riavvio del collegamento su richiesta resta, ma nessuno lo chiama. |
| `BreakerCommand.hpp` | `CommandTable.hpp` (tabella dei comandi del 7SR10, `status_bits.hpp` generato), usata da `breakerCommandFor` | Tolti la funzione e l'include; resta l'enum `Open`/`Close`. |
| `CommandOutcome.hpp` | `status_codes.hpp` (generato da `status_codes.json`), usato solo da `outcomeCode` (codici 712/908/916) | Tolti `outcomeCode` e l'include. L'enum `CommandOutcome` (36 valori, stessi numeri), `outcomeReason` e `outcomeExecutes` sono invariati. I commenti parlano ancora di gateway, firme e log di cabinPoc. |
| `BreakerActuatorSequencer` | Nessuna dopo i due tagli sopra | Invariato. I flag di modalità protetta e di interblocco esistono ancora, ma nessuno li alza. |
| `firmware/platform/stm32/CMakeLists.txt` | `platform_serial`, `services_configuration`, `services_diagnostics`, `application_supervision`, e 8 sorgenti (UART con DMA, watchdog, RTC, ingressi critici, ...) | Riscritto con i due soli adattatori; dipende da `firmware_ports` e `stm32cubemx`. |
| `tests/CMakeLists.txt` | I 41 test di cabinPoc, `tests/support`, i vettori | Riscritto: funzione `add_unit_test` e il test `dht11_frame_example`. |

DHT11 e interruttore sono compilati e collegati all'eseguibile, ma `app.cpp` non li chiama ancora, quindi il linker (`--gc-sections`) ne scarta il codice. Nessun task dei sensori, come richiesto.

## 3. Periferiche nel `.ioc` ancora accese ma non usate

| Periferica | Pin / risorse | Stato |
|---|---|---|
| USART1 + DMA1 Stream0 (era il Modbus RS-485) | PA9 TX, PB15 RX, PA12 DE; IRQ di USART1 e DMA1_Stream0 | Inizializzata da `MX_USART1_UART_Init` e `MX_DMA_Init`, mai usata. |
| RTC | quarzo LSE a 32 kHz | Inizializzato da `MX_RTC_Init` se l'LSE è partito, altrimenti saltato (bit 3 della maschera). Mai letto. |
| LPTIM1 | clock LSE, IRQ abilitata | Inizializzato da `MX_LPTIM1_Init`, mai avviato. |
| IWDG1 | LSI, prescaler 4, reload 4095 (~512 ms) | **Usato**: lo rinfresca il task del LED ogni 100 ms. Se lo spegni dal `.ioc`, togli anche il rinfresco in `app.cpp`. |

**Niente di ciò che resta dipende da RTC o da LPTIM1.** Nel codice non generato non compaiono `hrtc`, `hlptim1` o funzioni RTC/LPTIM: si trovano solo nel codice CubeMX (`main.c`, `stm32h7xx_hal_msp.c`, `stm32h7xx_it.c`). La base dei tempi della HAL è TIM6, il campionatore del DHT11 usa il DWT, e lo stesso vale per USART1 e il suo DMA.

Se spegni RTC e LPTIM1, CubeMX probabilmente toglie anche l'LSE da `SystemClock_Config`; per questo firmware non cambia niente. La maschera d'avvio ha numeri fissi: le fasi non più chiamate restano a zero.

## 4. Dimensioni (arm-none-eabi-gcc 12.2, 14 dicembre 2026)

| Build | FLASH | DTCM | RAM D1 | RAM D2 |
|---|---|---|---|---|
| `Debug` (-O0) | 140 816 B (6,71 %) | 14 432 B (11,01 %) | 49 152 B (9,38 %) | 106 016 B (35,95 %) |
| `Release` (-Os) | 83 912 B (4,00 %) | 14 392 B (10,98 %) | 49 152 B (9,38 %) | 106 016 B (35,95 %) |

- **RAM D1:** è tutta l'heap di FreeRTOS (48 KiB). Dall'heap si creano lo stack del thread tcpip (8 KiB), il thread di ricezione Ethernet, le code e i semafori.
- **RAM D2:** contiene l'heap di lwIP (64 KiB), i pool, i descrittori DMA e il pool di ricezione.
- **Riduzioni possibili:** heap di FreeRTOS e stack tcpip erano dimensionati per il TLS. Si possono ridurre dopo averli misurati sulla scheda.

`Debug` (anche da build pulita) e `Release` compilano senza warning con i flag del progetto (`-Wall`). Il test host `dht11_frame_example` passa (MSVC, `HostDebug`). Nella build host si compila anche `application_commands`.

## 5. Cosa non ho potuto verificare

- **Niente è stato provato sulla scheda.** Restano da verificare:
  - IP dal DHCP e passaggio a 192.168.10.51 dopo 10 s;
  - risposta al ping;
  - LED che lampeggia;
  - righe sulla seriale;
  - IWDG che non scatta.
- **Comportamenti scelti e non provati:**
  - i 10 s del DHCP si contano dal primo collegamento del cavo, non dall'avvio;
  - dopo il passaggio all'indirizzo statico il nodo lo tiene fino al riavvio, anche se poi un server DHCP compare;
  - se si perde il lease prima del passaggio, l'indirizzo torna a 0.0.0.0 e la seriale lo mostra.
- **Non controllato:** che una rigenerazione da CubeMX lasci intatti `CMakeLists.txt` e `CMakePresets.json` riscritti. CubeMX in genere non riscrive il `CMakeLists.txt` principale se esiste, ma non l'ho provato. Come richiesto, il `.ioc` non è stato aperto in CubeMX.
- **Non eseguito:** controllo con i flag severi (`-Wextra -Wshadow -Wconversion`) sui file nuovi.
- **Non provati in nessun modo:** i moduli DHT11 e interruttore sulla scheda; dopo il porting non c'è nemmeno un test host del sequencer.
- **Non misurati:** gli stack dei task (`led` 2 KiB, `network` 3 KiB, `tcpip` 8 KiB, `defaultTask` 2 KiB).
