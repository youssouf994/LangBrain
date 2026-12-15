#include "Stm32GpioBreakerActuator.hpp"

namespace app::platform::stm32
{
    namespace
    {
        // Abilita il clock della porta e la restituisce; nullptr se la lettera
        // non e una porta di questo MCU. Come in Stm32CriticalInputs: GPIOD si
        // abilita qui, nessuna modifica al .ioc.
        [[nodiscard]]
        GPIO_TypeDef* enablePort(const char letter) noexcept
        {
            switch (letter)
            {
                case 'A':
                    __HAL_RCC_GPIOA_CLK_ENABLE();
                    return GPIOA;
                case 'B':
                    __HAL_RCC_GPIOB_CLK_ENABLE();
                    return GPIOB;
                case 'C':
                    __HAL_RCC_GPIOC_CLK_ENABLE();
                    return GPIOC;
                case 'D':
                    __HAL_RCC_GPIOD_CLK_ENABLE();
                    return GPIOD;
                case 'E':
                    __HAL_RCC_GPIOE_CLK_ENABLE();
                    return GPIOE;
                case 'F':
                    __HAL_RCC_GPIOF_CLK_ENABLE();
                    return GPIOF;
                case 'G':
                    __HAL_RCC_GPIOG_CLK_ENABLE();
                    return GPIOG;
                case 'H':
                    __HAL_RCC_GPIOH_CLK_ENABLE();
                    return GPIOH;
                case 'I':
                    __HAL_RCC_GPIOI_CLK_ENABLE();
                    return GPIOI;
                case 'J':
                    __HAL_RCC_GPIOJ_CLK_ENABLE();
                    return GPIOJ;
                case 'K':
                    __HAL_RCC_GPIOK_CLK_ENABLE();
                    return GPIOK;
                default:
                    return nullptr;
            }
        }
    }

    Stm32GpioBreakerActuator::Stm32GpioBreakerActuator(
        const char port_letter,
        const std::uint8_t pin,
        const std::uint32_t travel_ms) noexcept
        : port_letter_{port_letter},
          pin_{pin},
          travel_ms_{travel_ms}
    {
    }

    bool Stm32GpioBreakerActuator::start() noexcept
    {
        started_ = false;
        position_ = ports::BreakerPosition::Unknown;
        target_ = ports::BreakerPosition::Unknown;

        if (pin_ > 15U)
        {
            return false;
        }

        GPIO_TypeDef* const port{enablePort(port_letter_)};

        if (port == nullptr)
        {
            return false;
        }

        port_ = port;
        mask_ = static_cast<std::uint16_t>(1U << pin_);

        // Livello basso prima di fare del pin un'uscita: nessun impulso.
        HAL_GPIO_WritePin(port_, mask_, GPIO_PIN_RESET);

        GPIO_InitTypeDef init{};
        init.Pin = mask_;
        init.Mode = GPIO_MODE_OUTPUT_PP;
        init.Pull = GPIO_NOPULL;
        init.Speed = GPIO_SPEED_FREQ_LOW;
        HAL_GPIO_Init(port_, &init);

        started_ = true;
        return true;
    }

    bool Stm32GpioBreakerActuator::open(const std::uint32_t now_ms) noexcept
    {
        return move(false, ports::BreakerPosition::Open, now_ms);
    }

    bool Stm32GpioBreakerActuator::close(const std::uint32_t now_ms) noexcept
    {
        return move(true, ports::BreakerPosition::Closed, now_ms);
    }

    bool Stm32GpioBreakerActuator::move(
        const bool level,
        const ports::BreakerPosition target,
        const std::uint32_t now_ms) noexcept
    {
        if (!started_)
        {
            return false;
        }

        HAL_GPIO_WritePin(port_, mask_, level ? GPIO_PIN_SET : GPIO_PIN_RESET);

        target_ = target;
        moved_ms_ = now_ms;
        position_ = ports::BreakerPosition::Moving;
        return true;
    }

    void Stm32GpioBreakerActuator::tick(const std::uint32_t now_ms) noexcept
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
