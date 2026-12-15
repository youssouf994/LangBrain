#pragma once

#include "ISingleWireSampler.hpp"
#include "stm32h7xx_hal.h"

#include <cstddef>
#include <cstdint>

namespace app::platform::stm32
{
    // Contatori del campionamento, per GDB (prova da banco): una variabile
    // globale volatile, nessun costo oltre a poche scritture. Qui solo cio
    // che il livello 2 vede: la risposta del sensore e i tempi. Checksum e
    // dati incoerenti li conta chi decodifica (Dht11Driver, livello 5).
    //
    // `max_critical_us` e il massimo, dall'avvio, del tempo con gli
    // interrupt mascherati durante il campionamento (misurato con il DWT):
    // la stima e circa 4 ms, il caso peggiore con i timeout 8,5 ms.
    struct SingleWireStats
    {
        volatile std::uint32_t begin_count;
        volatile std::uint32_t sampled_count;
        volatile std::uint32_t no_response_count;
        volatile std::uint32_t timing_error_count;
        volatile std::uint32_t last_critical_us;
        volatile std::uint32_t max_critical_us;
    };

    extern SingleWireStats g_single_wire_stats;

    // Campionatore a filo singolo su un GPIO (livello 2), provvisorio: prova
    // da banco (decisioni DHT11 del 12 ottobre). Implementa
    // ports::ISingleWireSampler: porta la linea bassa, rilascia, misura le 40
    // durate degli impulsi alti e le consegna; non le interpreta.
    //
    // Linea open-drain con pull-up interno (serve quello esterno da
    // 4,7-10 kOhm se il modulo non ne ha uno). I microsecondi vengono dal
    // contatore dei cicli del DWT: nessun timer di CubeMX, nessuna modifica
    // al .ioc. Il clock della porta lo abilita start().
    //
    // beginRead porta la linea bassa e ritorna; completeRead, almeno 18 ms
    // dopo (lo controlla con lo stesso DWT), rilascia la linea e campiona con
    // gli interrupt mascherati. Il mascheramento dura qualche ms: in quel
    // tempo SysTick e TIM6 accumulano un solo interrupt pendente, quindi si
    // perdono alcuni tick (W dedicato).
    class Stm32SingleWireSampler final : public ports::ISingleWireSampler
    {
    public:
        // `port_letter` 'A'..'K', `pin` 0..15.
        Stm32SingleWireSampler(char port_letter, std::uint8_t pin) noexcept;

        // Una volta, prima della prima lettura: clock della porta, GPIO
        // open-drain a riposo (linea alta), DWT. Ritorna false se il pin e la
        // porta non sono validi o se il contatore dei cicli non conta (per
        // esempio in un emulatore senza DWT): beginRead poi ritorna false.
        [[nodiscard]]
        bool start() noexcept;

        [[nodiscard]]
        bool beginRead() noexcept override;

        [[nodiscard]]
        ports::SingleWireReadStatus completeRead(ports::SingleWireDurations& durations_us) noexcept override;

    private:
        // Impulso basso minimo prima del rilascio (datasheet: 18 ms).
        static constexpr std::uint32_t kStartPulseMinUs{18000U};

        // Attesa massima di ogni fronte durante il campionamento.
        static constexpr std::uint32_t kEdgeTimeoutUs{100U};

        void releaseLine() const noexcept;
        void pullLineLow() const noexcept;

        // Un fronte atteso entro il timeout, in cicli. Il tempo dell'ultimo
        // fronte e in `edge_cycles`.
        [[nodiscard]]
        bool waitForLevel(bool level, std::uint32_t timeout_cycles, std::uint32_t& edge_cycles) const noexcept;

        char port_letter_;
        std::uint8_t pin_;
        GPIO_TypeDef* port_{nullptr};
        std::uint16_t mask_{0U};

        bool started_{false};
        bool pending_{false};
        std::uint32_t begin_cycles_{0U};
        std::uint32_t cycles_per_us_{0U};

        // Durate degli impulsi alti in cicli durante il campionamento: si
        // convertono in microsecondi solo a campionamento finito.
        ports::SingleWireDurations cycles_{};
    };
}
