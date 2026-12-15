#include "BreakerActuatorSequencer.hpp"

namespace app::commands
{
    bool BreakerActuatorSequencer::start(
        const BreakerCommand command,
        const std::uint32_t command_id,
        const bool dry_run,
        const std::uint32_t now_ms) noexcept
    {
        // Un solo comando alla volta, e l'esito del precedente deve essere
        // stato raccolto.
        if ((step_ != BreakerStep::Idle) || completion_pending_)
        {
            return false;
        }

        const ports::BreakerPosition target{
            (command == BreakerCommand::Close) ? ports::BreakerPosition::Closed : ports::BreakerPosition::Open
        };

        if (protected_mode_)
        {
            finish(CommandOutcome::ProtectedMode);
            return true;
        }

        if (!interlocks_clear_)
        {
            finish(CommandOutcome::Interlock);
            return true;
        }

        if (has_executed_ && (command_id == last_executed_id_))
        {
            finish(CommandOutcome::Duplicate);
            return true;
        }

        const ports::BreakerPosition position{actuator_.position()};

        // Una manovra in corso non dovrebbe esserci (un comando alla volta):
        // se c'e, non se ne accoda un'altra.
        if (position == ports::BreakerPosition::Moving)
        {
            finish(CommandOutcome::Busy);
            return true;
        }

        // Manovra doppia: come per il rele. Con Unknown no, la posizione non
        // e nota e il primo comando deve poter partire.
        if (position == target)
        {
            finish(CommandOutcome::AlreadyInPosition);
            return true;
        }

        // In prova la selezione e tutto cio che si fa: l'attuatore non si tocca.
        if (dry_run || !config_.enabled)
        {
            finish(CommandOutcome::DryRun);
            return true;
        }

        // Da qui l'identificativo e consumato, anche se la manovra fallisce.
        last_executed_id_ = command_id;
        has_executed_ = true;

        const bool accepted{(command == BreakerCommand::Close) ? actuator_.close(now_ms) : actuator_.open(now_ms)};

        if (!accepted)
        {
            finish(CommandOutcome::WriteFailed);
            return true;
        }

        target_ = target;
        started_ms_ = now_ms;
        step_ = BreakerStep::Moving;
        return true;
    }

    void BreakerActuatorSequencer::tick(const std::uint32_t now_ms) noexcept
    {
        actuator_.tick(now_ms);

        if (step_ != BreakerStep::Moving)
        {
            return;
        }

        if (actuator_.position() == target_)
        {
            finish(CommandOutcome::Execute);
            return;
        }

        // Differenza senza segno: corretta anche col wrap del contatore.
        if (static_cast<std::uint32_t>(now_ms - started_ms_) >= config_.verify_timeout_ms)
        {
            finish(CommandOutcome::VerifyTimeout);
        }
    }

    bool BreakerActuatorSequencer::takeCompletion(CommandOutcome& outcome) noexcept
    {
        if (!completion_pending_)
        {
            return false;
        }

        completion_pending_ = false;
        outcome = last_outcome_;
        return true;
    }

    void BreakerActuatorSequencer::finish(const CommandOutcome outcome) noexcept
    {
        last_outcome_ = outcome;
        has_last_outcome_ = true;
        completion_pending_ = true;
        step_ = BreakerStep::Idle;
    }
}
