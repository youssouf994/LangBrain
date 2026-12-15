#pragma once

// Esito di un comando dal cloud (R-05, T12e, T28). Livello 7.
//
// Lo stesso valore va nel log in flash (RecordKind::Command, byte basso del
// dettaglio2) e, come testo, nel campo "reason" dell'ack su cmd/ack. I
// valori numerici sono scritti nel log: si aggiungono solo in coda e non
// cambiano mai. I testi sono un contratto con il gateway
// (RETE_ETHERNET_MQTT.md, paragrafo 6).
//
// Porting da cabinPoc: l'enum, outcomeReason e outcomeExecutes sono
// invariati (stessi valori numerici e stessi testi); tolta outcomeCode, che
// traduceva i rifiuti nei codici di stato 712/908/916 di status_codes.hpp
// (generato, non copiato). I riferimenti a log, gateway e firme nei commenti
// sotto descrivono cabinPoc.

#include <cstdint>

namespace app::commands
{
    enum class CommandOutcome : std::uint8_t
    {
        // Comando eseguito. Per un comando verso un apparato (T12e): coil
        // scritta e, dove previsto, stato atteso riletto entro il tempo di
        // verifica. Nel primo record del log, scritto alla ricezione, vuol
        // dire "ammesso all'esecuzione" (CommandGate).
        Execute = 0,

        // Tutto verificato, ma il nodo e in prova (commands.enabled = false):
        // per un comando verso un apparato la selezione e stata percorsa per
        // intero (modalita del rele, posizione dell'interruttore) senza
        // scrivere la coil.
        DryRun = 1,

        // Uscita dalla modalita protetta (protected_exit, T28): si esegue
        // anche in dry-run.
        LeaveProtectedMode = 2,

        // T28: busta non valida (712). Malformed: JSON, campi mancanti, in
        // piu o di forma sbagliata, type diverso da "cmd".
        Malformed = 3,
        BadSignature = 4,
        // Il nodo non conosce l'ora: la finestra non si controlla.
        NoTime = 5,
        // L'ora del nodo e prima di issued_at meno la tolleranza o dopo exp.
        Expired = 6,
        // Non piu prodotto da T28: l'anti-replay e seq (Replay), non il
        // request_id. Il valore resta per i record gia nel log.
        Duplicate = 7,
        UnknownCommand = 8,
        Interlock = 9,
        // T28: manovra in modalita protetta, comando non autorizzato (908).
        ProtectedMode = 10,

        // --- T12e: comandi verso un apparato ---------------------------------

        // target non e un apparato che riceve comandi ("dev0").
        UnknownTarget = 11,

        // Comando nella tabella ma non abilitato (enabled = false).
        CommandDisabled = 12,

        // Un altro comando e in corso: un solo comando alla volta.
        Busy = 13,

        // L'apparato non si interroga (offline, in errore di configurazione,
        // disabilitato, acquisizione sospesa): non si puo ne selezionare ne
        // verificare.
        DeviceUnavailable = 14,

        // La lettura della modalita del rele (blocco J) non e riuscita.
        ModeUnknown = 15,

        // D-74: il rele non e in Remote ne in Local & Remote (codice 413).
        NotRemote = 16,

        // Il comando si verifica sulla posizione dell'interruttore, ma non
        // c'e una lettura recente e coerente del blocco I (assente, vecchia o
        // indeterminata, 508).
        PositionUnknown = 17,

        // Manovra doppia: l'interruttore e gia nella posizione richiesta.
        AlreadyInPosition = 18,

        // La scrittura non e partita entro il tempo di selezione.
        SelectionExpired = 19,

        // La scrittura non ha avuto risposta valida (nessuna risposta, frame
        // guasto, eccezione): la coil potrebbe non essere stata scritta.
        WriteFailed = 20,

        // Il rele ha risposto con un'eco diversa dalla richiesta (codice 210).
        EchoMismatch = 21,

        // Scrittura confermata, ma entro il tempo di verifica il blocco I ha
        // mostrato solo stati diversi da quello atteso.
        VerifyFailed = 22,

        // Scrittura confermata, ma entro il tempo di verifica non e arrivata
        // nessuna lettura del blocco I.
        VerifyTimeout = 23,

        // --- T28: busta v2 (DG-76) e classi di comando (DG-68, DG-69) -------

        // seq non maggiore dell'ultimo salvato (712).
        Replay = 24,

        // "to" non e l'identita del nodo (712).
        WrongRecipient = 25,

        // exp prima di issued_at o oltre 10 minuti dopo (712).
        BadLifetime = 26,

        // class sconosciuta o diversa da quella del comando (712).
        BadClass = 27,

        // args mancanti, in piu o fuori dai limiti del comando (712).
        BadArgs = 28,

        // Q-F4: la chiave del cloud non c'e, nessun comando e verificabile
        // (916).
        NoCloudKey = 29,

        // DG-76: ora da RTC da piu di un'ora, ammessa solo la classe gestione
        // (908).
        StaleTime = 30,

        // Il seq non si e potuto salvare nell'area configurazione: il
        // comando non si esegue (DG-76, prima di eseguire).
        SeqNotSaved = 31,

        // Comando di gestione accettato (firma, seq salvato, evento di
        // sicurezza nel log) ma non ancora realizzato: fw_keep e fw_rollback
        // fino a T27, cert_renew fino a T29.
        NotAvailable = 32,

        // maintenance_window aperta o chiusa (duration_s 0).
        MaintenanceOpened = 33,
        MaintenanceClosed = 34,

        // log_level applicato alla seriale di servizio.
        LogLevelSet = 35,
    };

    [[nodiscard]]
    constexpr const char* outcomeReason(const CommandOutcome outcome) noexcept
    {
        switch (outcome)
        {
            case CommandOutcome::Execute:
                return "executed";
            case CommandOutcome::DryRun:
                return "dry-run";
            case CommandOutcome::LeaveProtectedMode:
                return "protected-mode-left";
            case CommandOutcome::Malformed:
                return "malformed";
            case CommandOutcome::BadSignature:
                return "bad-signature";
            case CommandOutcome::NoTime:
                return "no-time";
            case CommandOutcome::Expired:
                return "expired";
            case CommandOutcome::Duplicate:
                return "duplicate";
            case CommandOutcome::UnknownCommand:
                return "unknown-command";
            case CommandOutcome::Interlock:
                return "interlock";
            case CommandOutcome::ProtectedMode:
                return "protected-mode";
            case CommandOutcome::UnknownTarget:
                return "unknown-target";
            case CommandOutcome::CommandDisabled:
                return "command-disabled";
            case CommandOutcome::Busy:
                return "busy";
            case CommandOutcome::DeviceUnavailable:
                return "device-unavailable";
            case CommandOutcome::ModeUnknown:
                return "mode-unknown";
            case CommandOutcome::NotRemote:
                return "not-remote";
            case CommandOutcome::PositionUnknown:
                return "position-unknown";
            case CommandOutcome::AlreadyInPosition:
                return "already-in-position";
            case CommandOutcome::SelectionExpired:
                return "selection-expired";
            case CommandOutcome::WriteFailed:
                return "write-failed";
            case CommandOutcome::EchoMismatch:
                return "echo-mismatch";
            case CommandOutcome::VerifyFailed:
                return "verify-failed";
            case CommandOutcome::VerifyTimeout:
                return "verify-timeout";
            case CommandOutcome::Replay:
                return "replay";
            case CommandOutcome::WrongRecipient:
                return "wrong-recipient";
            case CommandOutcome::BadLifetime:
                return "bad-lifetime";
            case CommandOutcome::BadClass:
                return "bad-class";
            case CommandOutcome::BadArgs:
                return "bad-args";
            case CommandOutcome::NoCloudKey:
                return "no-cloud-key";
            case CommandOutcome::StaleTime:
                return "stale-time";
            case CommandOutcome::SeqNotSaved:
                return "seq-not-saved";
            case CommandOutcome::NotAvailable:
                return "not-available";
            case CommandOutcome::MaintenanceOpened:
                return "maintenance-opened";
            case CommandOutcome::MaintenanceClosed:
                return "maintenance-closed";
            case CommandOutcome::LogLevelSet:
                return "log-level-set";
        }

        return "unknown";
    }

    // L'ultimo esito definito: i test controllano che ognuno abbia un testo.
    inline constexpr CommandOutcome kLastCommandOutcome{CommandOutcome::LogLevelSet};

    // true se l'esito e un'azione del nodo andata a buon fine: "executed"
    // nell'ack. Una verifica fallita o scaduta e false anche se la coil e
    // stata scritta e confermata dall'eco: la manovra non e confermata dallo
    // stato, e il motivo (verify-failed, verify-timeout) lo dice.
    [[nodiscard]]
    constexpr bool outcomeExecutes(const CommandOutcome outcome) noexcept
    {
        return (outcome == CommandOutcome::Execute) || (outcome == CommandOutcome::LeaveProtectedMode) ||
               (outcome == CommandOutcome::MaintenanceOpened) || (outcome == CommandOutcome::MaintenanceClosed) ||
               (outcome == CommandOutcome::LogLevelSet);
    }
}
