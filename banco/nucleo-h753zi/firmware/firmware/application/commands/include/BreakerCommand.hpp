#pragma once

// I due comandi che un attuatore a due stati (IBreakerActuator) capisce:
// apri e chiudi.
//
// Porting da cabinPoc: tolta breakerCommandFor, che riconosceva cb_open e
// cb_close nella tabella dei comandi del 7SR10 (CommandTable.hpp, non
// copiata). Chi riceve il comando (per esempio un server HTTP) sceglie
// direttamente il valore dell'enum.

#include <cstdint>

namespace app::commands
{
    enum class BreakerCommand : std::uint8_t
    {
        Open,
        Close,
    };
}
