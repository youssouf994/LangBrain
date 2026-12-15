#pragma once

// API HTTP del nodo verso LangBrain (livello 7, logica pura).
//
// Riceve i byte di una richiesta HTTP/1.1 e prepara i byte della risposta:
// parsing della richiesta, controllo del token, scelta del percorso, corpo
// JSON del comando del servo e stato HTTP dall'esito del comando. Nessun
// accesso a HAL, RTOS o lwIP, nessuna allocazione: il trasporto (task e
// netconn) sta in platform/network/HttpServer, il servo e il sensore
// arrivano dalle due interfacce qui sotto.
//
// Contratto (una richiesta per connessione, Connection: close):
//   GET  /devices/humidity     -> 200 {"value": 45.0}
//   GET  /devices/temperature  -> 200 {"value": 23.4}
//   GET  /devices/servo        -> 200 {"value": "ON"} oppure "OFF"
//   POST /devices/servo        {"value": "ON"|"OFF", "command_id": "<id>"}
//                              -> 200 {"value": "ON", "outcome": "executed"}
// Ogni richiesta porta Authorization: Bearer <token>. Errori:
// {"error": "<motivo>"} con 400, 401, 404, 405, 408, 409, 413, 500, 503.

#include "CommandOutcome.hpp"

#include <cstddef>
#include <cstdint>

namespace app::http
{
    // Richiesta intera (riga, header e corpo) al massimo.
    inline constexpr std::size_t kMaxRequestBytes{1024U};

    // Le risposte sono brevi: riga di stato, quattro header e un JSON piccolo.
    inline constexpr std::size_t kMaxResponseBytes{256U};

    // command_id: un UUID ne usa 36.
    inline constexpr std::size_t kMaxCommandIdLength{64U};

    // Gli ultimi command_id eseguiti: una ripetizione di uno di questi non
    // riesegue il comando.
    inline constexpr std::size_t kRememberedCommandIds{8U};

    // Oltre questa eta la lettura del sensore non si consegna (503).
    inline constexpr std::uint32_t kMaxReadingAgeMs{60000U};

    // Le due posizioni del servo viste da fuori.
    enum class ServoState : std::uint8_t
    {
        Off,
        On,
    };

    [[nodiscard]]
    constexpr const char* servoStateName(const ServoState state) noexcept
    {
        return (state == ServoState::On) ? "ON" : "OFF";
    }

    // Ultima lettura valida del sensore ambiente, con il suo istante.
    struct SensorSnapshot
    {
        bool valid{false};
        std::int16_t temperature_dc{0};
        std::int16_t humidity_dpct{0};
        std::uint32_t taken_ms{0U};
    };

    class IServoControl
    {
    public:
        virtual ~IServoControl() = default;

        // Ultimo stato raggiunto; durante una corsa, quello di prima.
        [[nodiscard]]
        virtual ServoState state() const noexcept = 0;

        // Esegue il comando e ritorna quando l'esito e noto (entro 2 s).
        [[nodiscard]]
        virtual commands::CommandOutcome command(ServoState target) noexcept = 0;
    };

    class ISensorSource
    {
    public:
        virtual ~ISensorSource() = default;

        [[nodiscard]]
        virtual SensorSnapshot snapshot() const noexcept = 0;
    };

    // Che cosa c'e nei byte ricevuti finora. Incomplete: manca ancora una
    // parte (fine degli header o corpo dichiarato da Content-Length).
    // TooLarge: la richiesta supera, o supererebbe, kMaxRequestBytes.
    enum class FrameStatus : std::uint8_t
    {
        Incomplete,
        Complete,
        TooLarge,
    };

    [[nodiscard]]
    FrameStatus checkFrame(const char* data, std::size_t length) noexcept;

    enum class BodyError : std::uint8_t
    {
        None,
        InvalidJson,
        // value assente, non stringa o diverso da ON/OFF (maiuscole o minuscole).
        InvalidValue,
        MissingCommandId,
        // command_id non stringa, vuoto, piu lungo di 64 o con caratteri
        // fuori da ASCII stampabile, virgolette o barre rovesciate.
        InvalidCommandId,
    };

    struct ServoCommandBody
    {
        ServoState value{ServoState::Off};
        char command_id[kMaxCommandIdLength + 1U]{};
    };

    // Corpo del POST: un oggetto JSON; le chiavi diverse da value e
    // command_id sono ammesse e ignorate.
    [[nodiscard]]
    BodyError parseServoBody(const char* body, std::size_t length, ServoCommandBody& out) noexcept;

    // 200 eseguito o gia in posizione, 500 guasto dell'attuatore, 409 ogni
    // altro rifiuto del sequencer.
    [[nodiscard]]
    int statusForOutcome(commands::CommandOutcome outcome) noexcept;

    // Una riga di log per richiesta e, per un POST arrivato al servo, una
    // per il comando.
    struct RequestLog
    {
        char method[8]{};
        char path[48]{};
        int status{0};

        // true se la richiesta e un comando valido per il servo.
        bool command{false};
        // true se il command_id era gia stato eseguito: il servo non si e mosso.
        bool repeated{false};
        ServoState command_value{ServoState::Off};
        char command_id[kMaxCommandIdLength + 1U]{};
        commands::CommandOutcome outcome{commands::CommandOutcome::Execute};
    };

    class HttpApi final
    {
    public:
        // `token` deve vivere quanto l'oggetto; vuoto o nullptr: nessuna
        // richiesta e autorizzata.
        HttpApi(const char* token, IServoControl& servo, ISensorSource& sensor) noexcept;

        // Elabora i byte ricevuti e scrive la risposta in `response`;
        // ritorna quanti byte inviare. `now_ms` serve per l'eta della
        // lettura del sensore.
        [[nodiscard]]
        std::size_t handle(
            const char* request,
            std::size_t length,
            std::uint32_t now_ms,
            char* response,
            std::size_t capacity,
            RequestLog& log) noexcept;

        // Risposta d'errore senza richiesta da elaborare (per esempio 408
        // allo scadere del tempo di ricezione).
        [[nodiscard]]
        static std::size_t formatError(int status, const char* reason, char* response, std::size_t capacity) noexcept;

    private:
        struct RememberedId
        {
            bool used{false};
            char id[kMaxCommandIdLength + 1U]{};
        };

        [[nodiscard]]
        bool wasExecuted(const char* command_id) const noexcept;
        void rememberExecuted(const char* command_id) noexcept;

        const char* token_;
        IServoControl& servo_;
        ISensorSource& sensor_;

        RememberedId executed_[kRememberedCommandIds]{};
        std::size_t next_executed_{0U};
    };
}
