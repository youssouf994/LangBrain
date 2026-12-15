// Applicazione di langbrain-node. Task:
//   - "led": fa lampeggiare il LED verde e stampa l'indirizzo IP (DHCP);
//   - "ambiente": legge il DHT11 su PE9 (D6 del connettore Arduino) ogni
//     10 s e conserva l'ultima lettura valida con il suo istante;
//   - "http" (HttpServer): server HTTP sulla porta 8080 per LangBrain. I GET
//     dei sensori rispondono con l'ultima lettura conservata; il POST del
//     servo (PD15, TIM4 CH4) passa da BreakerActuatorSequencer. Il servo si
//     muove solo su un POST.
// Sulla UART di debug (USART3, porta seriale virtuale dell'ST-LINK, 115200
// 8N1) le righe non si mescolano: ogni scrittura prende g_debug_mutex.

#include "lib.h"

#include <cstdarg>
#include <cstddef>
#include <cstdint>
#include <cstdio>

#include "BreakerActuatorSequencer.hpp"
#include "BreakerCommand.hpp"
#include "CommandOutcome.hpp"
#include "Dht11Driver.hpp"
#include "EthernetNetwork.hpp"
#include "FreeRTOS.h"
#include "HttpApi.hpp"
#include "HttpServer.hpp"
#include "Stm32PwmServoActuator.hpp"
#include "Stm32SingleWireSampler.hpp"
#include "cmsis_os2.h"
#include "main.h"
#include "task.h"

// Il token arriva da CMake (variabile LANGBRAIN_TOKEN): mai nei sorgenti.
#ifndef LANGBRAIN_TOKEN
#error "LANGBRAIN_TOKEN non definito: lo imposta CMakeLists.txt"
#endif

// Heap di FreeRTOS (configAPPLICATION_ALLOCATED_HEAP in FreeRTOSConfig.h):
// nella RAM D1 (AXI SRAM), non nella DTCM. Da esso lwIP crea il proprio
// thread, quello di ricezione Ethernet, code e semafori.
extern "C" std::uint8_t ucHeap[configTOTAL_HEAP_SIZE] __attribute__((section(".d1_memory"), aligned(8)));
std::uint8_t ucHeap[configTOTAL_HEAP_SIZE];

// TIM4 (PWM su PD15), creato e inizializzato da CubeMX in main.c.
extern "C" TIM_HandleTypeDef htim4;

namespace
{
    using app::commands::BreakerActuatorSequencer;
    using app::commands::BreakerActuatorSequencerConfig;
    using app::commands::BreakerCommand;
    using app::commands::CommandOutcome;
    using app::devices::dht11::Dht11Driver;
    using app::devices::dht11::Dht11Stats;
    using app::http::HttpApi;
    using app::http::RequestLog;
    using app::http::SensorSnapshot;
    using app::http::ServoState;
    using app::platform::network::AddressSource;
    using app::platform::network::EthernetNetwork;
    using app::platform::network::HttpServer;
    using app::platform::network::Ipv4Address;
    using app::platform::network::NetworkConfig;
    using app::platform::stm32::Stm32PwmServoActuator;
    using app::platform::stm32::Stm32SingleWireSampler;
    using app::ports::AmbientReading;
    using app::ports::AmbientReadStatus;
    using app::ports::BreakerPosition;

    // ---------- Rete ----------

    // Solo DHCP: si aspetta l'indirizzo senza limite di tempo. Con
    // fallback_enabled a true, dopo 10 s dal collegamento del cavo si
    // passerebbe a 192.168.10.51/24 con gateway .1 (il .50 e del nodo
    // cabinPoc).
    constexpr NetworkConfig kNetworkConfig{
        {
            {{192U, 168U, 10U, 51U}},
            {{255U, 255U, 255U, 0U}},
            {{192U, 168U, 10U, 1U}},
        },
        10000U,
        false,
    };

    EthernetNetwork g_network{kNetworkConfig};

    constexpr std::uint16_t kHttpPort{8080U};

    // ---------- Uscita di debug ----------

    // Una riga intera alla volta: chi scrive prende il mutex. Creato in
    // app_init prima di qualunque task che scrive.
    StaticSemaphore_t g_debug_mutex_control_block{};
    osMutexId_t g_debug_mutex{nullptr};

    // Attesa massima del mutex: una riga di 160 byte a 115200 baud dura
    // circa 14 ms. Scaduta, la riga si scrive comunque (meglio una riga
    // mescolata che un task fermo).
    constexpr std::uint32_t kDebugMutexTimeoutMs{100U};

    void writeDebug(const char* const text, const int length) noexcept
    {
        if (length <= 0)
        {
            return;
        }

        const bool locked{(g_debug_mutex != nullptr) &&
                          (osMutexAcquire(g_debug_mutex, kDebugMutexTimeoutMs) == osOK)};

        // hcom_uart e inizializzata da BSP_COM_Init in main().
        (void)HAL_UART_Transmit(
            &hcom_uart[COM1],
            reinterpret_cast<const std::uint8_t*>(text),
            static_cast<std::uint16_t>(length),
            100U);

        if (locked)
        {
            (void)osMutexRelease(g_debug_mutex);
        }
    }

    // Una riga formattata; troncata a 159 caratteri (un command_id di 64
    // caratteri ci sta).
    __attribute__((format(printf, 1, 2)))
    void printDebug(const char* const format, ...) noexcept
    {
        char line[160];

        va_list arguments;
        va_start(arguments, format);
        const int length{std::vsnprintf(line, sizeof(line), format, arguments)};
        va_end(arguments);

        writeDebug(line, (length < static_cast<int>(sizeof(line))) ? length : static_cast<int>(sizeof(line)) - 1);
    }

    // ---------- Task "led" ----------

    // Il ciclo del task.
    constexpr std::uint32_t kTickMs{100U};

    // Il LED cambia stato ogni 5 cicli (500 ms).
    constexpr std::uint32_t kLedToggleTicks{5U};

    // L'indirizzo si stampa quando cambia e comunque ogni 10 s.
    constexpr std::uint32_t kReportTicks{100U};

    constexpr std::uint32_t kLedStackWords{512U};

    StaticTask_t g_led_control_block{};
    StackType_t g_led_stack[kLedStackWords]{};

    [[nodiscard]]
    const char* sourceName(const AddressSource source) noexcept
    {
        switch (source)
        {
            case AddressSource::Dhcp:
                return "DHCP";
            case AddressSource::Static:
                return "statico";
            case AddressSource::None:
                break;
        }

        return "nessuno";
    }

    void reportAddress(const Ipv4Address& address, const AddressSource source, const bool link_up) noexcept
    {
        printDebug(
            "IP %u.%u.%u.%u (%s), cavo %s\r\n",
            static_cast<unsigned>(address.octets[0]),
            static_cast<unsigned>(address.octets[1]),
            static_cast<unsigned>(address.octets[2]),
            static_cast<unsigned>(address.octets[3]),
            sourceName(source),
            link_up ? "collegato" : "scollegato");
    }

    [[nodiscard]]
    bool sameAddress(const Ipv4Address& a, const Ipv4Address& b) noexcept
    {
        return (a.octets[0] == b.octets[0]) && (a.octets[1] == b.octets[1]) &&
               (a.octets[2] == b.octets[2]) && (a.octets[3] == b.octets[3]);
    }

    void ledTask(void* /*argument*/)
    {
        Ipv4Address last_address{{0U, 0U, 0U, 0U}};
        AddressSource last_source{AddressSource::None};
        bool last_link{false};
        std::uint32_t tick{0U};

        for (;;)
        {
            if ((tick % kLedToggleTicks) == 0U)
            {
                (void)BSP_LED_Toggle(LED_GREEN);
            }

            const Ipv4Address address{g_network.address()};
            const AddressSource source{g_network.addressSource()};
            const bool link{g_network.linkUp()};

            if (!sameAddress(address, last_address) || (source != last_source) || (link != last_link) ||
                ((tick % kReportTicks) == 0U))
            {
                reportAddress(address, source, link);
                last_address = address;
                last_source = source;
                last_link = link;
            }

            ++tick;
            osDelay(kTickMs);
        }
    }

    // ---------- Servo ----------

    // Tempo dopo il quale la posizione comandata si considera raggiunta
    // (nessun feedback dal servo): un servo da banco fa 90 gradi in circa
    // 0,2-0,3 s a vuoto, si tiene margine.
    constexpr std::uint32_t kServoTravelMs{500U};

    // Rete di sicurezza della verifica: corsa piu un secondo. Con 2 corse
    // piu un secondo (breakerVerifyTimeoutMs) si arriverebbe a 2 s, il
    // limite per rispondere al POST.
    constexpr std::uint32_t kServoVerifyTimeoutMs{kServoTravelMs + 1000U};

    // Oltre questo tempo il POST risponde comunque (verify-timeout).
    constexpr std::uint32_t kServoCommandDeadlineMs{1900U};
    constexpr std::uint32_t kServoTickMs{10U};

    // ON = Close (2000 us), OFF = Open (1000 us): l'attuatore e il sequencer
    // restano quelli dell'interruttore simulato.
    Stm32PwmServoActuator g_servo{htim4, TIM_CHANNEL_4, kServoTravelMs};

    [[nodiscard]]
    constexpr BreakerActuatorSequencerConfig servoSequencerConfig() noexcept
    {
        BreakerActuatorSequencerConfig config{};
        // Senza, ogni comando si fermerebbe alla selezione (dry-run).
        config.enabled = true;
        config.verify_timeout_ms = kServoVerifyTimeoutMs;
        return config;
    }

    BreakerActuatorSequencer g_servo_sequencer{g_servo, servoSequencerConfig()};

    // Il servo visto dall'API HTTP. Lo usa solo il task "http", un comando
    // alla volta: nessun lock.
    class SequencedServo final : public app::http::IServoControl
    {
    public:
        [[nodiscard]]
        ServoState state() const noexcept override
        {
            // Durante la corsa (Moving) resta lo stato di prima.
            switch (g_servo.position())
            {
                case BreakerPosition::Open:
                    return ServoState::Off;
                case BreakerPosition::Closed:
                    return ServoState::On;
                case BreakerPosition::Unknown:
                case BreakerPosition::Moving:
                    break;
            }

            return last_reached_;
        }

        [[nodiscard]]
        CommandOutcome command(const ServoState target) noexcept override
        {
            const std::uint32_t begin_ms{osKernelGetTickCount()};

            // Un esito rimasto da un comando scaduto si scarta: il nuovo
            // comando ha il suo.
            g_servo_sequencer.tick(begin_ms);
            CommandOutcome outcome{CommandOutcome::Execute};
            (void)g_servo_sequencer.takeCompletion(outcome);

            const BreakerCommand command{(target == ServoState::On) ? BreakerCommand::Close : BreakerCommand::Open};

            // L'identificativo del sequencer cambia a ogni POST: le
            // ripetizioni del command_id le riconosce gia HttpApi.
            if (!g_servo_sequencer.start(command, next_id_, false, begin_ms))
            {
                return CommandOutcome::Busy;
            }

            ++next_id_;

            for (;;)
            {
                const std::uint32_t now{osKernelGetTickCount()};
                g_servo_sequencer.tick(now);

                if (g_servo_sequencer.takeCompletion(outcome))
                {
                    break;
                }

                if (static_cast<std::uint32_t>(now - begin_ms) >= kServoCommandDeadlineMs)
                {
                    outcome = CommandOutcome::VerifyTimeout;
                    break;
                }

                osDelay(kServoTickMs);
            }

            last_reached_ = state();
            return outcome;
        }

    private:
        ServoState last_reached_{ServoState::Off};
        std::uint32_t next_id_{1U};
    };

    SequencedServo g_servo_control;

    // ---------- Task "ambiente" ----------

    // Una lettura ogni 10 s.
    constexpr std::uint32_t kAmbientPeriodMs{10000U};

    // Dopo l'accensione il DHT11 non risponde per circa 1 s.
    constexpr std::uint32_t kAmbientPowerUpMs{1500U};

    // Impulso di avvio: almeno 18 ms (il campionatore lo controlla e
    // risponde NotReady se e piu corto). Pochi tentativi in piu se osDelay
    // si sveglia un tick prima.
    constexpr std::uint32_t kAmbientStartPulseMs{20U};
    constexpr std::uint32_t kAmbientNotReadyRetries{5U};

    // 2 KiB: come il task "led", vsnprintf compreso.
    constexpr std::uint32_t kAmbientStackWords{512U};

    // PE9, D6 del connettore Arduino della Nucleo. Il pin non e nel .ioc:
    // lo configura start() (clock della porta E, open-drain, pull-up interna).
    Stm32SingleWireSampler g_dht_sampler{'E', 9U};
    Dht11Stats g_dht_stats{};
    Dht11Driver g_dht{g_dht_sampler, &g_dht_stats};

    StaticTask_t g_ambient_control_block{};
    StackType_t g_ambient_stack[kAmbientStackWords]{};

    // Ultima lettura valida: la scrive il task "ambiente", la legge il task
    // "http". La copia e breve: sezione critica di FreeRTOS.
    class AmbientStore final : public app::http::ISensorSource
    {
    public:
        void store(const AmbientReading& reading, const std::uint32_t now_ms) noexcept
        {
            taskENTER_CRITICAL();
            snapshot_.valid = true;
            snapshot_.temperature_dc = reading.temperature_dc;
            snapshot_.humidity_dpct = reading.humidity_dpct;
            snapshot_.taken_ms = now_ms;
            taskEXIT_CRITICAL();
        }

        [[nodiscard]]
        SensorSnapshot snapshot() const noexcept override
        {
            taskENTER_CRITICAL();
            const SensorSnapshot copy{snapshot_};
            taskEXIT_CRITICAL();
            return copy;
        }

    private:
        SensorSnapshot snapshot_{};
    };

    AmbientStore g_ambient_store;

    // Numero in decimi come "23.5" (o "-0.5").
    void formatTenths(char (&out)[12], const std::int16_t tenths) noexcept
    {
        const int value{tenths};
        const int magnitude{(value < 0) ? -value : value};
        (void)std::snprintf(out, sizeof(out), "%s%d.%d", (value < 0) ? "-" : "", magnitude / 10, magnitude % 10);
    }

    // Contatori di campionatore e driver: dalla loro variazione durante una
    // lettura si ricava il motivo di un fallimento (la porta dice solo Failed).
    struct FailureCounters
    {
        std::uint32_t no_response;
        std::uint32_t timing;
        std::uint32_t checksum;
        std::uint32_t invalid;
    };

    [[nodiscard]]
    FailureCounters readFailureCounters() noexcept
    {
        const auto& sampler{app::platform::stm32::g_single_wire_stats};
        return FailureCounters{
            sampler.no_response_count,
            sampler.timing_error_count,
            g_dht_stats.checksum_error_count,
            g_dht_stats.invalid_data_count,
        };
    }

    [[nodiscard]]
    const char* failureReason(const FailureCounters& before, const FailureCounters& after) noexcept
    {
        if (after.no_response != before.no_response)
        {
            return "nessuna risposta";
        }

        if (after.timing != before.timing)
        {
            return "timeout (temporizzazione fuori limite)";
        }

        if (after.checksum != before.checksum)
        {
            return "checksum";
        }

        if (after.invalid != before.invalid)
        {
            return "dati non validi";
        }

        return "sconosciuto";
    }

    void readAmbientOnce() noexcept
    {
        const FailureCounters before{readFailureCounters()};

        if (!g_dht.beginRead())
        {
            printDebug("ambiente: errore, campionatore non avviato\r\n");
            return;
        }

        osDelay(kAmbientStartPulseMs);

        AmbientReading reading{};
        AmbientReadStatus status{g_dht.completeRead(reading)};

        for (std::uint32_t retry{0U}; (status == AmbientReadStatus::NotReady) && (retry < kAmbientNotReadyRetries);
             ++retry)
        {
            osDelay(1U);
            status = g_dht.completeRead(reading);
        }

        switch (status)
        {
            case AmbientReadStatus::Ok:
            {
                g_ambient_store.store(reading, osKernelGetTickCount());

                char temperature[12];
                char humidity[12];
                formatTenths(temperature, reading.temperature_dc);
                formatTenths(humidity, reading.humidity_dpct);
                printDebug("ambiente: %s C, umidita %s %%\r\n", temperature, humidity);
                break;
            }

            case AmbientReadStatus::NotReady:
                // Non dovrebbe accadere: la lettura resta aperta e la
                // successiva beginRead la riparte da capo.
                printDebug("ambiente: errore, impulso di avvio non concluso\r\n");
                break;

            case AmbientReadStatus::Failed:
                printDebug("ambiente: errore, %s\r\n", failureReason(before, readFailureCounters()));
                break;
        }
    }

    void ambientTask(void* /*argument*/)
    {
        osDelay(kAmbientPowerUpMs);

        std::uint32_t next_ms{osKernelGetTickCount()};

        for (;;)
        {
            readAmbientOnce();

            next_ms += kAmbientPeriodMs;
            (void)osDelayUntil(next_ms);
        }
    }

    // ---------- Server HTTP ----------

    HttpApi g_http_api{LANGBRAIN_TOKEN, g_servo_control, g_ambient_store};

    // Chiamata dal task "http" dopo ogni risposta.
    void logRequest(const RequestLog& log) noexcept
    {
        printDebug("http: %s %s -> %d\r\n", log.method, log.path, log.status);

        if (log.command)
        {
            printDebug(
                "servo: %s, command_id %s -> %s%s\r\n",
                app::http::servoStateName(log.command_value),
                log.command_id,
                app::commands::outcomeReason(log.outcome),
                log.repeated ? " (ripetizione, non rieseguito)" : "");
        }
    }

    HttpServer g_http_server{kHttpPort, g_http_api, g_network, &logRequest};

    // ---------- Avvio ----------

    void startTask(
        osThreadFunc_t function,
        const char* const name,
        StaticTask_t& control_block,
        StackType_t* const stack,
        const std::uint32_t stack_bytes) noexcept
    {
        osThreadAttr_t attributes{};
        attributes.name = name;
        attributes.cb_mem = &control_block;
        attributes.cb_size = sizeof(control_block);
        attributes.stack_mem = stack;
        attributes.stack_size = stack_bytes;
        attributes.priority = osPriorityNormal;

        if (osThreadNew(function, nullptr, &attributes) == nullptr)
        {
            printDebug("%s: task non creato\r\n", name);
        }
    }
}

extern "C" void app_init(void)
{
    osMutexAttr_t mutex_attributes{};
    mutex_attributes.name = "debug";
    mutex_attributes.cb_mem = &g_debug_mutex_control_block;
    mutex_attributes.cb_size = sizeof(g_debug_mutex_control_block);
    g_debug_mutex = osMutexNew(&mutex_attributes);

    printDebug(
        "\r\nlangbrain-node avviato, inizializzazioni fallite: 0x%02lX\r\n",
        static_cast<unsigned long>(boot_init_failure_mask()));

    // Il servo va in OFF (1000 us) e ci resta fino al primo POST. Senza PWM
    // ogni POST finisce in write-failed (500).
    if (!g_servo.start())
    {
        printDebug("servo: PWM su TIM4 CH4 non avviato\r\n");
    }

    if (!g_network.start())
    {
        printDebug("rete: thread non creato\r\n");
    }

    // Pin, clock della porta E e contatore dei cicli: senza, ogni lettura
    // finisce in "campionatore non avviato" e i GET dei sensori in 503.
    if (!g_dht_sampler.start())
    {
        printDebug("ambiente: PE9 o DWT non disponibili\r\n");
    }

    startTask(&ledTask, "led", g_led_control_block, g_led_stack, sizeof(g_led_stack));
    startTask(&ambientTask, "ambiente", g_ambient_control_block, g_ambient_stack, sizeof(g_ambient_stack));

    if (g_http_server.start())
    {
        printDebug("http: porta %u\r\n", static_cast<unsigned>(kHttpPort));
    }
    else
    {
        printDebug("http: task non creato\r\n");
    }
}
