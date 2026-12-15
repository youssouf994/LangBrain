#pragma once

// Porta dell'attuatore di un interruttore a due stati (aperto/chiuso),
// provvisoria: interruttore simulato da banco (decisioni del 12 ottobre,
// breaker). Oggi lo realizza un GPIO con un LED, domani un servo con PWM:
// la porta e la stessa, cambia solo l'adattatore del livello 2.
//
// Nessuna chiamata blocca: open() e close() avviano la manovra e tornano; la
// posizione passa per Moving e arriva a Open o Closed quando l'adattatore lo
// decide (oggi allo scadere di un tempo di corsa, senza feedback fisico). Il
// tempo glielo passa sempre chi chiama (open, close, tick): nessun clock
// interno.
//
// Nessun tipo di piattaforma: l'adattatore STM32 sta in platform/stm32.

#include <cstdint>

namespace app::ports
{
    enum class BreakerPosition : std::uint8_t
    {
        // Prima della prima manovra: l'adattatore non ha modo di conoscere la
        // posizione (all'avvio il pin e basso, ma non si dichiara "aperto").
        Unknown,

        Open,
        Closed,

        // Manovra in corso: il comando e partito, la posizione non e ancora
        // raggiunta.
        Moving,
    };

    class IBreakerActuator
    {
    public:
        virtual ~IBreakerActuator() = default;

        // Avviano la manovra all'istante `now_ms` (da cui parte il tempo di
        // corsa). false se l'attuatore non la accetta (non inizializzato):
        // nessuna uscita cambia.
        [[nodiscard]]
        virtual bool open(std::uint32_t now_ms) noexcept = 0;

        [[nodiscard]]
        virtual bool close(std::uint32_t now_ms) noexcept = 0;

        [[nodiscard]]
        virtual BreakerPosition position() const noexcept = 0;

        // Fa avanzare il tempo di corsa: da chiamare a ogni giro.
        virtual void tick(std::uint32_t now_ms) noexcept = 0;
    };
}
