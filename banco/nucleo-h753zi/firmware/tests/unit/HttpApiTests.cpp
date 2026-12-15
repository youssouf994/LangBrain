// Test host di HttpApi: parsing della richiesta, token, JSON del comando del
// servo, ripetizioni del command_id, limiti di lunghezza e scelta dello
// stato HTTP. Servo e sensore sono finti.

#include "HttpApi.hpp"

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>

namespace
{
    using app::commands::CommandOutcome;
    using app::http::BodyError;
    using app::http::FrameStatus;
    using app::http::HttpApi;
    using app::http::ISensorSource;
    using app::http::IServoControl;
    using app::http::RequestLog;
    using app::http::SensorSnapshot;
    using app::http::ServoCommandBody;
    using app::http::ServoState;

    constexpr const char* kToken{"token-di-prova"};

    int g_failures{0};

    void check(const bool condition, const char* const what)
    {
        if (!condition)
        {
            std::printf("FALLITO: %s\n", what);
            ++g_failures;
        }
    }

    class FakeServo final : public IServoControl
    {
    public:
        ServoState state() const noexcept override
        {
            return state_;
        }

        CommandOutcome command(const ServoState target) noexcept override
        {
            ++calls;
            last_target = target;

            if (next_outcome == CommandOutcome::Execute)
            {
                state_ = target;
            }

            return next_outcome;
        }

        CommandOutcome next_outcome{CommandOutcome::Execute};
        int calls{0};
        ServoState last_target{ServoState::Off};

    private:
        ServoState state_{ServoState::Off};
    };

    class FakeSensor final : public ISensorSource
    {
    public:
        SensorSnapshot snapshot() const noexcept override
        {
            return value;
        }

        SensorSnapshot value{true, 234, 450, 1000U};
    };

    struct Result
    {
        int status{0};
        std::string response;
        RequestLog log{};
    };

    Result send(HttpApi& api, const std::string& request, const std::uint32_t now_ms = 2000U)
    {
        char response[app::http::kMaxResponseBytes];
        Result result{};
        const std::size_t length{api.handle(request.data(), request.size(), now_ms, response, sizeof(response), result.log)};
        result.response.assign(response, length);
        result.status = result.log.status;
        return result;
    }

    std::string request(
        const std::string& method,
        const std::string& path,
        const std::string& body = "",
        const std::string& authorization = std::string{"Bearer "} + kToken)
    {
        std::string text{method + " " + path + " HTTP/1.1\r\nHost: nodo\r\n"};

        if (!authorization.empty())
        {
            text += "Authorization: " + authorization + "\r\n";
        }

        if (!body.empty())
        {
            text += "Content-Type: application/json\r\nContent-Length: " + std::to_string(body.size()) + "\r\n";
        }

        return text + "\r\n" + body;
    }

    std::string servoBody(const std::string& value, const std::string& command_id)
    {
        return "{\"value\": \"" + value + "\", \"command_id\": \"" + command_id + "\"}";
    }

    bool contains(const std::string& text, const std::string& part)
    {
        return text.find(part) != std::string::npos;
    }

    BodyError parseBody(const std::string& body, ServoCommandBody& out)
    {
        return app::http::parseServoBody(body.data(), body.size(), out);
    }
}

int main()
{
    // ---------- Richieste valide ----------
    {
        FakeServo servo;
        FakeSensor sensor;
        HttpApi api{kToken, servo, sensor};

        const Result humidity{send(api, request("GET", "/devices/humidity"))};
        check(humidity.status == 200, "GET humidity: 200");
        check(contains(humidity.response, "{\"value\": 45.0}"), "GET humidity: valore");
        check(contains(humidity.response, "HTTP/1.1 200 OK\r\n"), "riga di stato");
        check(contains(humidity.response, "Connection: close\r\n"), "Connection: close");
        check(contains(humidity.response, "Content-Length: 15\r\n"), "Content-Length della risposta");

        const Result temperature{send(api, request("GET", "/devices/temperature"))};
        check(temperature.status == 200, "GET temperature: 200");
        check(contains(temperature.response, "{\"value\": 23.4}"), "GET temperature: valore");

        const Result state{send(api, request("GET", "/devices/servo"))};
        check(state.status == 200, "GET servo: 200");
        check(contains(state.response, "{\"value\": \"OFF\"}"), "GET servo: OFF all'avvio");

        const Result on{send(api, request("POST", "/devices/servo", servoBody("ON", "id-1")))};
        check(on.status == 200, "POST ON: 200");
        check(servo.calls == 1 && servo.last_target == ServoState::On, "POST ON: servo comandato a ON");
        check(contains(on.response, "\"value\": \"ON\""), "POST ON: stato nella risposta");
        check(contains(on.response, "\"outcome\": \"executed\""), "POST ON: esito nella risposta");
        check(on.log.command && !on.log.repeated, "POST ON: riga di comando nel log");
        check(std::strcmp(on.log.command_id, "id-1") == 0, "POST ON: command_id nel log");
        check(std::strcmp(on.log.method, "POST") == 0, "log: metodo");
        check(std::strcmp(on.log.path, "/devices/servo") == 0, "log: percorso");

        const Result after{send(api, request("GET", "/devices/servo"))};
        check(contains(after.response, "{\"value\": \"ON\"}"), "GET servo dopo ON");

        // Minuscole, spazi e chiavi in piu ammessi; query ignorata; schema
        // Bearer senza distinzione di maiuscole.
        const Result off{send(
            api,
            request(
                "POST",
                "/devices/servo?x=1",
                "  {\"command_id\":\"id-2\" , \"extra\": [1, {\"a\": null}], \"value\":\"off\"} ",
                std::string{"bearer "} + kToken))};
        check(off.status == 200, "POST off minuscolo: 200");
        check(servo.calls == 2 && servo.last_target == ServoState::Off, "POST off minuscolo: servo a OFF");

        // Gia in posizione: 200, il sequencer decide.
        servo.next_outcome = CommandOutcome::AlreadyInPosition;
        const Result already{send(api, request("POST", "/devices/servo", servoBody("OFF", "id-3")))};
        check(already.status == 200, "gia in posizione: 200");
        check(contains(already.response, "already-in-position"), "gia in posizione: esito");
    }

    // ---------- JSON rotto ----------
    {
        FakeServo servo;
        FakeSensor sensor;
        HttpApi api{kToken, servo, sensor};

        const char* const broken[]{
            "",
            "{",
            "{\"value\": \"ON\", \"command_id\": \"a\"",
            "{\"value\": \"ON\" \"command_id\": \"a\"}",
            "{\"value\": ON, \"command_id\": \"a\"}",
            "{\"value\": \"ON\", \"command_id\": \"a\",}",
            "{'value': 'ON', 'command_id': 'a'}",
            "{\"value\": \"ON\", \"command_id\": \"a\"} x",
            "[\"ON\"]",
            "{\"value\": \"O\\qN\", \"command_id\": \"a\"}",
            "{\"value\": \"ON\", \"command_id\": \"a\", \"n\": 01}",
        };

        for (const char* const body : broken)
        {
            const Result result{send(api, request("POST", "/devices/servo", body))};
            if (result.status != 400 || !contains(result.response, "invalid json"))
            {
                std::printf("  corpo: %s\n", body);
            }
            check(result.status == 400, "JSON rotto: 400");
            check(contains(result.response, "{\"error\": \"invalid json\"}"), "JSON rotto: motivo");
        }

        check(servo.calls == 0, "JSON rotto: servo mai comandato");

        // Richiesta HTTP malformata.
        const Result malformed{send(api, "GARBAGE\r\n\r\n")};
        check(malformed.status == 400, "riga di richiesta malformata: 400");

        const Result bad_version{send(api, "GET /devices/servo HTTP/2\r\n\r\n")};
        check(bad_version.status == 400, "versione non ammessa: 400");

        const Result chunked{send(
            api,
            "POST /devices/servo HTTP/1.1\r\nAuthorization: Bearer token-di-prova\r\n"
            "Transfer-Encoding: chunked\r\n\r\n")};
        check(chunked.status == 400, "chunked: 400");
    }

    // ---------- Token ----------
    {
        FakeServo servo;
        FakeSensor sensor;
        HttpApi api{kToken, servo, sensor};

        const Result wrong{send(api, request("GET", "/devices/servo", "", "Bearer sbagliato"))};
        check(wrong.status == 401, "token sbagliato: 401");
        check(contains(wrong.response, "WWW-Authenticate: Bearer\r\n"), "401: WWW-Authenticate");
        check(contains(wrong.response, "{\"error\": \"unauthorized\"}"), "401: motivo");

        const Result missing{send(api, request("GET", "/devices/servo", "", ""))};
        check(missing.status == 401, "token mancante: 401");

        const Result scheme{send(api, request("GET", "/devices/servo", "", std::string{"Basic "} + kToken))};
        check(scheme.status == 401, "schema diverso da Bearer: 401");

        const Result prefix{send(api, request("GET", "/devices/servo", "", "Bearer token-di-prov"))};
        check(prefix.status == 401, "token troncato: 401");

        const Result longer{send(api, request("GET", "/devices/servo", "", "Bearer token-di-prova2"))};
        check(longer.status == 401, "token piu lungo: 401");

        // Un POST senza token non arriva al servo.
        const Result post{send(api, request("POST", "/devices/servo", servoBody("ON", "x"), "Bearer no"))};
        check(post.status == 401 && servo.calls == 0, "POST senza token: 401, servo fermo");

        // 401 prima di 404: senza token non si scopre quali percorsi esistono.
        const Result unknown{send(api, request("GET", "/segreto", "", "Bearer no"))};
        check(unknown.status == 401, "percorso sconosciuto senza token: 401");

        // Token vuoto: nessuna richiesta passa, neanche "Bearer " vuoto.
        HttpApi closed{"", servo, sensor};
        const Result empty{send(closed, request("GET", "/devices/servo", "", "Bearer x"))};
        check(empty.status == 401, "token configurato vuoto: 401");
    }

    // ---------- value non ammesso, command_id ----------
    {
        FakeServo servo;
        FakeSensor sensor;
        HttpApi api{kToken, servo, sensor};

        const char* const bad_values[]{
            "{\"value\": \"MAYBE\", \"command_id\": \"a\"}",
            "{\"value\": \"\", \"command_id\": \"a\"}",
            "{\"value\": \"ONN\", \"command_id\": \"a\"}",
            "{\"value\": 1, \"command_id\": \"a\"}",
            "{\"value\": true, \"command_id\": \"a\"}",
            "{\"command_id\": \"a\"}",
            "{\"value\": \"\\u00d6N\", \"command_id\": \"a\"}",
        };

        for (const char* const body : bad_values)
        {
            const Result result{send(api, request("POST", "/devices/servo", body))};
            check(result.status == 400, "value non ammesso: 400");
            check(contains(result.response, "invalid value"), "value non ammesso: motivo");
        }

        const Result missing{send(api, request("POST", "/devices/servo", "{\"value\": \"ON\"}"))};
        check(missing.status == 400, "command_id mancante: 400");
        check(contains(missing.response, "missing command_id"), "command_id mancante: motivo");

        const Result empty_id{send(api, request("POST", "/devices/servo", servoBody("ON", "")))};
        check(empty_id.status == 400 && contains(empty_id.response, "invalid command_id"), "command_id vuoto: 400");

        const Result numeric_id{send(api, request("POST", "/devices/servo", "{\"value\": \"ON\", \"command_id\": 7}"))};
        check(numeric_id.status == 400 && contains(numeric_id.response, "invalid command_id"),
              "command_id numerico: 400");

        const Result long_id{send(api, request("POST", "/devices/servo", servoBody("ON", std::string(65U, 'a'))))};
        check(long_id.status == 400, "command_id di 65 caratteri: 400");

        const Result quote_id{send(api, request("POST", "/devices/servo", servoBody("ON", "a\\\"b")))};
        check(quote_id.status == 400, "command_id con virgolette: 400");

        check(servo.calls == 0, "corpi non validi: servo mai comandato");

        // Un UUID e 64 caratteri passano.
        const Result uuid{
            send(api, request("POST", "/devices/servo", servoBody("ON", "3f2b8c1e-9d4a-4c7b-8e2f-1a6d5b9c0e7f")))};
        check(uuid.status == 200, "command_id UUID: 200");

        const Result max_id{send(api, request("POST", "/devices/servo", servoBody("OFF", std::string(64U, 'b'))))};
        check(max_id.status == 200, "command_id di 64 caratteri: 200");
    }

    // ---------- command_id ripetuto ----------
    {
        FakeServo servo;
        FakeSensor sensor;
        HttpApi api{kToken, servo, sensor};

        const Result first{send(api, request("POST", "/devices/servo", servoBody("ON", "cmd-1")))};
        check(first.status == 200 && servo.calls == 1, "primo comando eseguito");

        const Result other{send(api, request("POST", "/devices/servo", servoBody("OFF", "cmd-2")))};
        check(other.status == 200 && servo.calls == 2, "secondo comando eseguito");

        // Ripetizione di cmd-1: 200, nessuna manovra, stato attuale (OFF).
        const Result repeat{send(api, request("POST", "/devices/servo", servoBody("ON", "cmd-1")))};
        check(repeat.status == 200, "ripetizione: 200");
        check(servo.calls == 2, "ripetizione: servo non comandato");
        check(repeat.log.repeated, "ripetizione: segnata nel log");
        check(contains(repeat.response, "\"outcome\": \"duplicate\""), "ripetizione: esito duplicate");
        check(contains(repeat.response, "\"value\": \"OFF\""), "ripetizione: stato attuale");

        // Un comando rifiutato non e eseguito: lo stesso id si puo ritentare.
        servo.next_outcome = CommandOutcome::Busy;
        const Result busy{send(api, request("POST", "/devices/servo", servoBody("ON", "cmd-3")))};
        check(busy.status == 409, "Busy: 409");
        check(contains(busy.response, "{\"error\": \"busy\"}"), "Busy: motivo");

        servo.next_outcome = CommandOutcome::Execute;
        const Result retry{send(api, request("POST", "/devices/servo", servoBody("ON", "cmd-3")))};
        check(retry.status == 200 && !retry.log.repeated, "ritentativo dopo un rifiuto: eseguito");

        // Si ricordano gli ultimi kRememberedCommandIds: il piu vecchio esce.
        for (unsigned i{0U}; i < app::http::kRememberedCommandIds; ++i)
        {
            (void)send(api, request("POST", "/devices/servo", servoBody("OFF", "riempi-" + std::to_string(i))));
        }
        const int calls_before{servo.calls};
        const Result forgotten{send(api, request("POST", "/devices/servo", servoBody("ON", "cmd-1")))};
        check(!forgotten.log.repeated && servo.calls == calls_before + 1, "id dimenticato: rieseguito");
    }

    // ---------- Esiti del sequencer ----------
    {
        FakeServo servo;
        FakeSensor sensor;
        HttpApi api{kToken, servo, sensor};

        servo.next_outcome = CommandOutcome::WriteFailed;
        const Result write_failed{send(api, request("POST", "/devices/servo", servoBody("ON", "w")))};
        check(write_failed.status == 500, "WriteFailed: 500");
        check(contains(write_failed.response, "write-failed"), "WriteFailed: motivo");

        servo.next_outcome = CommandOutcome::VerifyTimeout;
        const Result timeout{send(api, request("POST", "/devices/servo", servoBody("ON", "v")))};
        check(timeout.status == 500, "VerifyTimeout: 500");

        servo.next_outcome = CommandOutcome::Interlock;
        const Result interlock{send(api, request("POST", "/devices/servo", servoBody("ON", "i")))};
        check(interlock.status == 409, "Interlock: 409");

        check(app::http::statusForOutcome(CommandOutcome::DryRun) == 409, "DryRun: 409");
        check(app::http::statusForOutcome(CommandOutcome::ProtectedMode) == 409, "ProtectedMode: 409");
        check(app::http::statusForOutcome(CommandOutcome::Duplicate) == 200, "Duplicate: 200");
    }

    // ---------- Percorsi, metodi, sensore ----------
    {
        FakeServo servo;
        FakeSensor sensor;
        HttpApi api{kToken, servo, sensor};

        check(send(api, request("GET", "/devices/pressure")).status == 404, "percorso sconosciuto: 404");
        check(send(api, request("GET", "/devices/servo/")).status == 404, "barra finale: 404");

        const Result post_sensor{send(api, request("POST", "/devices/humidity", "{}"))};
        check(post_sensor.status == 405, "POST su un sensore: 405");
        check(contains(post_sensor.response, "Allow: GET\r\n"), "405: Allow");

        const Result put_servo{send(api, request("PUT", "/devices/servo", servoBody("ON", "p")))};
        check(put_servo.status == 405, "PUT sul servo: 405");
        check(contains(put_servo.response, "Allow: GET, POST\r\n"), "405 servo: Allow");

        // Lettura vecchia di 60 s esatti: ancora buona; un ms dopo, 503.
        sensor.value.taken_ms = 1000U;
        check(send(api, request("GET", "/devices/temperature"), 61000U).status == 200, "lettura di 60 s: 200");
        const Result old{send(api, request("GET", "/devices/temperature"), 61001U)};
        check(old.status == 503 && contains(old.response, "reading too old"), "lettura oltre 60 s: 503");

        // Contatore dei ms passato per lo zero.
        sensor.value.taken_ms = 0xFFFFFF00U;
        check(send(api, request("GET", "/devices/humidity"), 0x100U).status == 200, "wrap del contatore: 200");

        sensor.value.valid = false;
        const Result never{send(api, request("GET", "/devices/humidity"))};
        check(never.status == 503 && contains(never.response, "sensor not read yet"), "sensore mai letto: 503");

        // Valori negativi in decimi.
        sensor.value = SensorSnapshot{true, -5, 0, 2000U};
        const Result negative{send(api, request("GET", "/devices/temperature"))};
        check(contains(negative.response, "{\"value\": -0.5}"), "temperatura negativa");
    }

    // ---------- Corpo troppo lungo e frame ----------
    {
        FakeServo servo;
        FakeSensor sensor;
        HttpApi api{kToken, servo, sensor};

        // Content-Length oltre il limite: 413 senza leggere il corpo.
        const std::string declared{
            "POST /devices/servo HTTP/1.1\r\nAuthorization: Bearer token-di-prova\r\n"
            "Content-Length: 2000\r\n\r\n"};
        check(app::http::checkFrame(declared.data(), declared.size()) == FrameStatus::TooLarge,
              "checkFrame: Content-Length oltre il limite");
        const Result too_large{send(api, declared)};
        check(too_large.status == 413, "corpo troppo lungo: 413");
        check(contains(too_large.response, "request too large"), "413: motivo");

        // Corpo vero che porta la richiesta oltre 1024 byte.
        const std::string padding(1000U, ' ');
        const std::string long_body{"{\"value\": \"ON\", \"command_id\": \"l\"" + padding + "}"};
        const Result long_request{send(api, request("POST", "/devices/servo", long_body))};
        check(long_request.status == 413, "richiesta oltre 1024 byte: 413");
        check(servo.calls == 0, "richiesta troppo lunga: servo fermo");

        // Header senza fine entro 1024 byte.
        const std::string endless{"GET /devices/servo HTTP/1.1\r\nX: " + std::string(1100U, 'x')};
        check(app::http::checkFrame(endless.data(), app::http::kMaxRequestBytes) == FrameStatus::TooLarge,
              "checkFrame: header senza fine");

        // Esattamente 1024 byte: ammessa.
        std::size_t pad{0U};
        std::string exact{request("POST", "/devices/servo", servoBody("ON", "e"))};
        while (exact.size() < app::http::kMaxRequestBytes)
        {
            ++pad;
            exact = request("POST", "/devices/servo", servoBody("ON", "e") + std::string(pad, ' '));
        }
        check(exact.size() == app::http::kMaxRequestBytes, "richiesta di prova di 1024 byte");
        check(send(api, exact).status == 200, "richiesta di 1024 byte: 200");

        const std::string over{request("POST", "/devices/servo", servoBody("ON", "f") + std::string(pad + 1U, ' '))};
        check(over.size() == app::http::kMaxRequestBytes + 1U, "richiesta di prova di 1025 byte");
        check(send(api, over).status == 413, "richiesta di 1025 byte: 413");

        // Frame incompleti: header a meta, corpo a meta.
        const std::string full{request("POST", "/devices/servo", servoBody("ON", "f"))};
        check(app::http::checkFrame(full.data(), 20U) == FrameStatus::Incomplete, "checkFrame: header a meta");
        check(app::http::checkFrame(full.data(), full.size() - 3U) == FrameStatus::Incomplete,
              "checkFrame: corpo a meta");
        check(app::http::checkFrame(full.data(), full.size()) == FrameStatus::Complete, "checkFrame: completo");

        const Result partial{send(api, full.substr(0U, full.size() - 3U))};
        check(partial.status == 400 && contains(partial.response, "incomplete request"), "corpo a meta: 400");

        // Risposta d'errore per il timeout di ricezione.
        char response[app::http::kMaxResponseBytes];
        const std::size_t length{HttpApi::formatError(408, "request timeout", response, sizeof(response))};
        const std::string timeout(response, length);
        check(contains(timeout, "HTTP/1.1 408 Request Timeout\r\n"), "408: riga di stato");
        check(contains(timeout, "{\"error\": \"request timeout\"}"), "408: corpo");
    }

    // ---------- parseServoBody da solo ----------
    {
        ServoCommandBody body{};
        check(parseBody("{\"value\":\"On\",\"command_id\":\"z\"}", body) == BodyError::None, "On misto: ammesso");
        check(body.value == ServoState::On, "On misto: ON");
        check(parseBody("{\"value\":\"oFF\",\"command_id\":\"\\u0041\"}", body) == BodyError::None,
              "escape \\u nel command_id");
        check(std::strcmp(body.command_id, "A") == 0, "escape \\u decodificato");
        check(parseBody("{\"value\":\"ON\",\"command_id\":\"z\",\"value\":\"OFF\"}", body) == BodyError::None &&
                  body.value == ServoState::Off,
              "chiave ripetuta: vale l'ultima");
    }

    if (g_failures == 0)
    {
        std::printf("http_api: OK\n");
    }
    return (g_failures == 0) ? 0 : 1;
}
