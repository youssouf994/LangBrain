#pragma once

// Sequenza di un comando su un attuatore a due stati (livello 7),
// provvisoria: interruttore simulato da banco, apparato dev2 (decisioni del
// 12 ottobre, breaker). Si ricondurra a T47, quando anche il 7SR10 passera
// dietro IBreakerActuator: allora questo sequencer sparisce e resta
// CommandSequencer.
//
// Stesso contratto di CommandSequencer (un comando alla volta, esito da
// raccogliere, identificativo consumato, modalita protetta e interblocchi,
// dry-run), ma senza bus: le fasi sono
//   selezione   in start(): modalita protetta -> interblocchi -> comando gia
//               eseguito (duplicate) -> posizione gia raggiunta
//               (already-in-position) -> dry-run (nessuna chiamata
//               all'attuatore);
//   esecuzione  open()/close() dell'attuatore (se lo rifiuta: write-failed);
//   verifica    a tempo: l'attuatore porta la posizione da Moving a quella
//               comandata dopo il suo tempo di corsa; senza feedback fisico
//               (W). Se non ci arriva entro verify_timeout_ms (rete per un
//               servo futuro): verify-timeout.
// La posizione Unknown (prima manovra dopo l'avvio) ammette entrambi i
// comandi: il banco non ha modo di rileggerla.
//
// tick() fa avanzare anche il tempo dell'attuatore: va chiamato a ogni giro,
// anche a riposo. Logica pura: il tempo e iniettato, nessun heap.

#include "BreakerCommand.hpp"
#include "CommandOutcome.hpp"
#include "IBreakerActuator.hpp"

#include <cstdint>

namespace app::commands
{
    // L'interruttore simulato e "dev2": indice nella numerazione dei target
    // (dev0 il 7SR10, dev1 il sensore ambiente, che non riceve comandi).
    inline constexpr std::uint8_t kBreakerDeviceIndex{2U};

    // Tempo di corsa dell'interruttore simulato, costante del banco.
    inline constexpr std::uint32_t kBreakerTravelMs{300U};

    // Rete di sicurezza della verifica: due corse piu un secondo.
    [[nodiscard]]
    constexpr std::uint32_t breakerVerifyTimeoutMs(const std::uint32_t travel_ms) noexcept
    {
        return (2U * travel_ms) + 1000U;
    }

    struct BreakerActuatorSequencerConfig
    {
        // Come commands.enabled: a false ogni comando si ferma alla selezione.
        bool enabled{false};

        std::uint32_t verify_timeout_ms{breakerVerifyTimeoutMs(kBreakerTravelMs)};
    };

    enum class BreakerStep : std::uint8_t
    {
        Idle,

        // Manovra avviata, si aspetta la posizione.
        Moving,
    };

    class BreakerActuatorSequencer final
    {
    public:
        explicit BreakerActuatorSequencer(
            ports::IBreakerActuator& actuator,
            const BreakerActuatorSequencerConfig& config = BreakerActuatorSequencerConfig{}) noexcept
            : actuator_{actuator},
              config_{config}
        {
        }

        // Come CommandSequencer::setProtectedMode: un comando in corso ha gia
        // mosso l'attuatore e arriva al suo esito.
        void setProtectedMode(const bool protected_mode) noexcept
        {
            protected_mode_ = protected_mode;
        }

        void setInterlocksClear(const bool clear) noexcept
        {
            interlocks_clear_ = clear;
        }

        // Avvia un comando. false solo se un altro e in corso o il suo esito
        // non e stato raccolto (Busy); ogni rifiuto di selezione ritorna true
        // e lascia l'esito in takeCompletion().
        [[nodiscard]]
        bool start(BreakerCommand command, std::uint32_t command_id, bool dry_run, std::uint32_t now_ms) noexcept;

        // Da chiamare a ogni giro: fa avanzare l'attuatore e chiude la verifica.
        void tick(std::uint32_t now_ms) noexcept;

        [[nodiscard]]
        bool takeCompletion(CommandOutcome& outcome) noexcept;

        [[nodiscard]]
        BreakerStep step() const noexcept
        {
            return step_;
        }

        [[nodiscard]]
        bool hasLastOutcome() const noexcept
        {
            return has_last_outcome_;
        }

        [[nodiscard]]
        CommandOutcome lastOutcome() const noexcept
        {
            return last_outcome_;
        }

        [[nodiscard]]
        bool enabled() const noexcept
        {
            return config_.enabled;
        }

    private:
        void finish(CommandOutcome outcome) noexcept;

        ports::IBreakerActuator& actuator_;
        BreakerActuatorSequencerConfig config_;

        BreakerStep step_{BreakerStep::Idle};
        ports::BreakerPosition target_{ports::BreakerPosition::Unknown};
        std::uint32_t started_ms_{0U};

        std::uint32_t last_executed_id_{0U};
        bool has_executed_{false};

        bool protected_mode_{false};
        bool interlocks_clear_{true};

        CommandOutcome last_outcome_{CommandOutcome::Execute};
        bool has_last_outcome_{false};
        bool completion_pending_{false};
    };
}
