#include "Stm32PwmServoActuator.hpp"

namespace app::platform::stm32
{
    namespace
    {
        // Clock che arriva al timer. Vale per i timer sull'APB1 del dominio
        // D2 (TIM2-7, TIM12-14): sono gli unici che questo adattatore accetta.
        // Con l'APB1 non diviso il timer riceve PCLK1; diviso, 2 x PCLK1 (o
        // 4 x PCLK1 con TIMPRE, al massimo HCLK).
        [[nodiscard]]
        std::uint32_t apb1TimerClockHz() noexcept
        {
            const std::uint32_t pclk1{HAL_RCC_GetPCLK1Freq()};

            if ((RCC->D2CFGR & RCC_D2CFGR_D2PPRE1_2) == 0U)
            {
                return pclk1;
            }

            if ((RCC->CFGR & RCC_CFGR_TIMPRE) == 0U)
            {
                return 2U * pclk1;
            }

            const std::uint32_t hclk{HAL_RCC_GetHCLKFreq()};
            return ((4U * pclk1) < hclk) ? (4U * pclk1) : hclk;
        }

        [[nodiscard]]
        bool isApb1Timer(const TIM_TypeDef* const instance) noexcept
        {
            return (instance == TIM2) || (instance == TIM3) || (instance == TIM4) || (instance == TIM5) ||
                   (instance == TIM6) || (instance == TIM7) || (instance == TIM12) || (instance == TIM13) ||
                   (instance == TIM14);
        }
    }

    Stm32PwmServoActuator::Stm32PwmServoActuator(
        TIM_HandleTypeDef& timer,
        const std::uint32_t channel,
        const std::uint32_t travel_ms) noexcept
        : timer_{timer},
          channel_{channel},
          travel_ms_{travel_ms}
    {
    }

    bool Stm32PwmServoActuator::start() noexcept
    {
        started_ = false;
        position_ = ports::BreakerPosition::Unknown;
        target_ = ports::BreakerPosition::Unknown;

        if ((timer_.Instance == nullptr) || !isApb1Timer(timer_.Instance) ||
            (timer_.State != HAL_TIM_STATE_READY))
        {
            return false;
        }

        const std::uint32_t timer_hz{apb1TimerClockHz()};

        if ((timer_hz < kCountHz) || ((timer_hz % kCountHz) != 0U))
        {
            return false;
        }

        // 20 ms a 1 MHz: ARR 19999, come nel .ioc.
        if ((__HAL_TIM_GET_AUTORELOAD(&timer_) + 1U) != kPeriodCounts)
        {
            return false;
        }

        // Prescaler e compare sono precaricati: l'evento di update li applica
        // subito, prima che il PWM parta. Il primo impulso e gia quello di
        // Open: il servo va li dritto, senza passare dal centro (1500 us, il
        // Pulse del .ioc).
        __HAL_TIM_SET_PRESCALER(&timer_, (timer_hz / kCountHz) - 1U);
        __HAL_TIM_SET_COMPARE(&timer_, channel_, kOpenPulseUs);
        timer_.Instance->EGR = TIM_EGR_UG;

        if (HAL_TIM_PWM_Start(&timer_, channel_) != HAL_OK)
        {
            return false;
        }

        // Comandato a Open all'avvio: e la posizione di partenza. Senza
        // feedback non si aspetta la corsa (il servo la finisce in meno di
        // un secondo, prima che la rete sia su).
        position_ = ports::BreakerPosition::Open;
        target_ = ports::BreakerPosition::Open;
        started_ = true;
        return true;
    }

    bool Stm32PwmServoActuator::open(const std::uint32_t now_ms) noexcept
    {
        return move(kOpenPulseUs, ports::BreakerPosition::Open, now_ms);
    }

    bool Stm32PwmServoActuator::close(const std::uint32_t now_ms) noexcept
    {
        return move(kClosedPulseUs, ports::BreakerPosition::Closed, now_ms);
    }

    bool Stm32PwmServoActuator::move(
        const std::uint32_t pulse_us,
        const ports::BreakerPosition target,
        const std::uint32_t now_ms) noexcept
    {
        if (!started_)
        {
            return false;
        }

        // CCR precaricato da CubeMX (OCPreload): il nuovo impulso parte dal
        // periodo successivo, mai un impulso troncato.
        __HAL_TIM_SET_COMPARE(&timer_, channel_, pulse_us);

        target_ = target;
        moved_ms_ = now_ms;
        position_ = ports::BreakerPosition::Moving;
        return true;
    }

    void Stm32PwmServoActuator::tick(const std::uint32_t now_ms) noexcept
    {
        if (position_ != ports::BreakerPosition::Moving)
        {
            return;
        }

        // Differenza senza segno: corretta anche col wrap del contatore.
        if (static_cast<std::uint32_t>(now_ms - moved_ms_) >= travel_ms_)
        {
            position_ = target_;
        }
    }
}
