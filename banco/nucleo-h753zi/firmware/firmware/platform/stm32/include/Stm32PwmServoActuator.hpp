#pragma once

#include "IBreakerActuator.hpp"
#include "stm32h7xx_hal.h"

#include <cstdint>

namespace app::platform::stm32
{
    // Attuatore a due stati su un servo comandato in PWM (livello 2),
    // provvisorio: interruttore simulato da banco. Implementa
    // ports::IBreakerActuator al posto di Stm32GpioBreakerActuator: open()
    // porta l'impulso a 1000 us, close() a 2000 us; la posizione passa per
    // Moving e diventa Open/Closed dopo `travel_ms` (nessun feedback: la
    // posizione e quella comandata).
    //
    // Il timer (handle, pin e periodo) e di CubeMX: qui si usa soltanto. Il
    // conteggio deve essere di 1 us (1 MHz) con periodo di 20 ms (ARR 19999):
    // start() imposta il prescaler dal clock effettivo del timer, perche nel
    // .ioc il prescaler e rimasto 0 (il timer conterebbe al clock del bus).
    //
    // Il tempo arriva da chi chiama (open, close, tick): nessun clock interno.
    class Stm32PwmServoActuator final : public ports::IBreakerActuator
    {
    public:
        // Impulsi delle due posizioni, in microsecondi (= conteggi a 1 MHz).
        static constexpr std::uint32_t kOpenPulseUs{1000U};
        static constexpr std::uint32_t kClosedPulseUs{2000U};

        // `timer` inizializzato da CubeMX (HAL_TIM_PWM_Init e
        // HAL_TIM_MspPostInit gia eseguiti), `channel` TIM_CHANNEL_1..4.
        Stm32PwmServoActuator(TIM_HandleTypeDef& timer, std::uint32_t channel, std::uint32_t travel_ms) noexcept;

        // Una volta all'avvio: prescaler per 1 MHz, controllo del periodo,
        // impulso di Open (1000 us) e solo dopo HAL_TIM_PWM_Start, cosi il
        // servo non passa mai dal centro. La posizione parte da Open. Il PWM
        // resta attivo: il servo tiene la posizione fino al comando
        // successivo. Ritorna false se il timer non e pronto, se il suo
        // clock non si divide in 1 MHz esatti, se il periodo non e 20 ms o se
        // il PWM non parte: la posizione resta Unknown e open() e close()
        // ritornano false.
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
        static constexpr std::uint32_t kCountHz{1000000U};
        static constexpr std::uint32_t kPeriodCounts{20000U};

        [[nodiscard]]
        bool move(std::uint32_t pulse_us, ports::BreakerPosition target, std::uint32_t now_ms) noexcept;

        TIM_HandleTypeDef& timer_;
        std::uint32_t channel_;
        std::uint32_t travel_ms_;

        bool started_{false};

        ports::BreakerPosition position_{ports::BreakerPosition::Unknown};
        ports::BreakerPosition target_{ports::BreakerPosition::Unknown};
        std::uint32_t moved_ms_{0U};
    };
}
