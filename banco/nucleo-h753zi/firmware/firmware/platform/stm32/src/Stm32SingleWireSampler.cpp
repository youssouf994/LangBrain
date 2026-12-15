#include "Stm32SingleWireSampler.hpp"

namespace app::platform::stm32
{
    SingleWireStats g_single_wire_stats{};

    namespace
    {
        // Abilita il clock della porta e la restituisce; nullptr se la lettera
        // non e una porta di questo MCU.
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

        void incrementSaturating(volatile std::uint32_t& counter) noexcept
        {
            if (counter != 0xFFFFFFFFU)
            {
                counter = counter + 1U;
            }
        }

        enum class CaptureFailure : std::uint8_t
        {
            None,
            NoResponse,
            Timing,
        };
    }

    Stm32SingleWireSampler::Stm32SingleWireSampler(const char port_letter, const std::uint8_t pin) noexcept
        : port_letter_{port_letter},
          pin_{pin}
    {
    }

    bool Stm32SingleWireSampler::start() noexcept
    {
        started_ = false;
        pending_ = false;

        if (pin_ > 15U)
        {
            return false;
        }

        port_ = enablePort(port_letter_);

        if (port_ == nullptr)
        {
            return false;
        }

        mask_ = static_cast<std::uint16_t>(1U << pin_);

        // Linea alta (rilasciata) prima di passare a uscita, per non fare un
        // impulso basso all'avvio.
        HAL_GPIO_WritePin(port_, mask_, GPIO_PIN_SET);

        GPIO_InitTypeDef init{};
        init.Pin = mask_;
        init.Mode = GPIO_MODE_OUTPUT_OD;
        init.Pull = GPIO_PULLUP;
        init.Speed = GPIO_SPEED_FREQ_LOW;
        HAL_GPIO_Init(port_, &init);

        // Contatore dei cicli del DWT. Sul Cortex-M7 va sbloccato con LAR.
        cycles_per_us_ = SystemCoreClock / 1000000U;

        if (cycles_per_us_ == 0U)
        {
            return false;
        }

        CoreDebug->DEMCR = CoreDebug->DEMCR | CoreDebug_DEMCR_TRCENA_Msk;
        DWT->LAR = 0xC5ACCE55U;
        DWT->CYCCNT = 0U;
        DWT->CTRL = DWT->CTRL | DWT_CTRL_CYCCNTENA_Msk;

        // Il contatore deve contare davvero: un emulatore senza DWT lo lascia
        // fermo, e senza tempi la lettura non ha senso.
        const std::uint32_t first{DWT->CYCCNT};

        for (std::uint32_t attempt{0U}; attempt < 1000U; ++attempt)
        {
            if (DWT->CYCCNT != first)
            {
                started_ = true;
                return true;
            }
        }

        return false;
    }

    void Stm32SingleWireSampler::releaseLine() const noexcept
    {
        port_->BSRR = mask_;
    }

    void Stm32SingleWireSampler::pullLineLow() const noexcept
    {
        port_->BSRR = static_cast<std::uint32_t>(mask_) << 16U;
    }

    bool Stm32SingleWireSampler::waitForLevel(
        const bool level,
        const std::uint32_t timeout_cycles,
        std::uint32_t& edge_cycles) const noexcept
    {
        const std::uint32_t begin{DWT->CYCCNT};

        while (((port_->IDR & mask_) != 0U) != level)
        {
            if ((DWT->CYCCNT - begin) > timeout_cycles)
            {
                return false;
            }
        }

        edge_cycles = DWT->CYCCNT;
        return true;
    }

    bool Stm32SingleWireSampler::beginRead() noexcept
    {
        if (!started_)
        {
            return false;
        }

        pullLineLow();
        begin_cycles_ = DWT->CYCCNT;
        pending_ = true;
        incrementSaturating(g_single_wire_stats.begin_count);
        return true;
    }

    ports::SingleWireReadStatus Stm32SingleWireSampler::completeRead(ports::SingleWireDurations& durations_us) noexcept
    {
        if (!started_ || !pending_)
        {
            return ports::SingleWireReadStatus::Failed;
        }

        if ((DWT->CYCCNT - begin_cycles_) < (kStartPulseMinUs * cycles_per_us_))
        {
            return ports::SingleWireReadStatus::NotReady;
        }

        pending_ = false;

        const std::uint32_t timeout_cycles{kEdgeTimeoutUs * cycles_per_us_};
        CaptureFailure failure{CaptureFailure::None};
        std::uint32_t edge{0U};

        // Sezione critica: dal rilascio della linea all'ultimo bit. Salva e
        // ripristina PRIMASK, come Stm32InterruptLock.
        const std::uint32_t saved_primask{__get_PRIMASK()};
        __disable_irq();

        const std::uint32_t section_begin{DWT->CYCCNT};
        releaseLine();

        // 1) la linea risale con la pull-up (subito dopo il rilascio e ancora
        //    bassa: senza questa attesa il passo successivo scatterebbe a
        //    vuoto); 2) il sensore la porta bassa; 3) la rilascia (fine dei
        //    80 us bassi); 4) la riporta bassa (fine dei 80 us alti, inizio
        //    del primo bit).
        if (!waitForLevel(true, timeout_cycles, edge) || !waitForLevel(false, timeout_cycles, edge))
        {
            failure = CaptureFailure::NoResponse;
        }
        else if (!waitForLevel(true, timeout_cycles, edge) || !waitForLevel(false, timeout_cycles, edge))
        {
            failure = CaptureFailure::Timing;
        }
        else
        {
            // Ogni bit: fine dell'impulso basso (fronte di salita), poi la
            // durata dell'impulso alto fino al fronte di discesa.
            for (std::size_t bit{0U}; bit < cycles_.size(); ++bit)
            {
                std::uint32_t rise{0U};
                std::uint32_t fall{0U};

                if (!waitForLevel(true, timeout_cycles, rise) || !waitForLevel(false, timeout_cycles, fall))
                {
                    failure = CaptureFailure::Timing;
                    break;
                }

                const std::uint32_t width{fall - rise};
                cycles_[bit] = static_cast<std::uint16_t>((width > 0xFFFFU) ? 0xFFFFU : width);
            }
        }

        const std::uint32_t section_cycles{DWT->CYCCNT - section_begin};

        if (saved_primask == 0U)
        {
            __enable_irq();
        }

        const std::uint32_t critical_us{section_cycles / cycles_per_us_};
        g_single_wire_stats.last_critical_us = critical_us;

        if (critical_us > g_single_wire_stats.max_critical_us)
        {
            g_single_wire_stats.max_critical_us = critical_us;
        }

        if (failure == CaptureFailure::NoResponse)
        {
            incrementSaturating(g_single_wire_stats.no_response_count);
            return ports::SingleWireReadStatus::Failed;
        }

        if (failure == CaptureFailure::Timing)
        {
            incrementSaturating(g_single_wire_stats.timing_error_count);
            return ports::SingleWireReadStatus::Failed;
        }

        // Da cicli a microsecondi: solo qui, a interrupt di nuovo abilitati.
        for (std::size_t bit{0U}; bit < cycles_.size(); ++bit)
        {
            durations_us[bit] = static_cast<std::uint16_t>(static_cast<std::uint32_t>(cycles_[bit]) / cycles_per_us_);
        }

        incrementSaturating(g_single_wire_stats.sampled_count);
        return ports::SingleWireReadStatus::Ok;
    }
}
