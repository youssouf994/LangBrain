#pragma once

#include "IBreakerActuator.hpp"
#include "stm32h7xx_hal.h"

#include <cstdint>

namespace app::platform::stm32
{
    // Attuatore a due stati su un GPIO (livello 2), provvisorio: interruttore
    // simulato da banco (decisioni del 12 ottobre, breaker). Implementa
    // ports::IBreakerActuator: close() porta il pin alto, open() basso, la
    // posizione passa per Moving e diventa Closed/Open dopo `travel_ms` (nessun
    // feedback fisico: la posizione e quella comandata). Cio che si pilota (un
    // LED, un rele, un ingresso di prova) non entra ne nel nome ne
    // nell'interfaccia; il servo con PWM di domani sara un altro adattatore
    // della stessa porta.
    //
    // Il tempo arriva da chi chiama (open, close, tick): nessun HAL_Delay, nessun
    // clock interno. Push-pull; il clock della porta lo abilita start().
    class Stm32GpioBreakerActuator final : public ports::IBreakerActuator
    {
    public:
        // `port_letter` 'A'..'K', `pin` 0..15, `travel_ms` il tempo di corsa
        // dopo il quale la posizione comandata si considera raggiunta.
        Stm32GpioBreakerActuator(char port_letter, std::uint8_t pin, std::uint32_t travel_ms) noexcept;

        // Una volta all'avvio: clock della porta, pin push-pull a livello
        // basso, posizione Unknown. Ritorna false se la porta o il pin non
        // sono validi: open() e close() poi ritornano false.
        [[nodiscard]]
        bool start() noexcept;

        [[nodiscard]]
        bool open(std::uint32_t now_ms) noexcept override;

        [[nodiscard]]
        bool close(std::uint32_t now_ms) noexcept override;

        [[nodiscard]]
        ports::BreakerPosition position() const noexcept override
        {
            return position_;
        }

        void tick(std::uint32_t now_ms) noexcept override;

    private:
        [[nodiscard]]
        bool move(bool level, ports::BreakerPosition target, std::uint32_t now_ms) noexcept;

        char port_letter_;
        std::uint8_t pin_;
        std::uint32_t travel_ms_;

        GPIO_TypeDef* port_{nullptr};
        std::uint16_t mask_{0U};
        bool started_{false};

        ports::BreakerPosition position_{ports::BreakerPosition::Unknown};
        ports::BreakerPosition target_{ports::BreakerPosition::Unknown};
        std::uint32_t moved_ms_{0U};
    };
}
