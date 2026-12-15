#include "HttpApi.hpp"

#include <cstdio>
#include <string_view>

namespace app::http
{
    namespace
    {
        using commands::CommandOutcome;

        constexpr std::string_view kHeaderEnd{"\r\n\r\n"};
        constexpr std::string_view kLineEnd{"\r\n"};

        // ---------- Caratteri ----------

        [[nodiscard]]
        constexpr char toLower(const char c) noexcept
        {
            return ((c >= 'A') && (c <= 'Z')) ? static_cast<char>(c - 'A' + 'a') : c;
        }

        [[nodiscard]]
        constexpr bool isDigit(const char c) noexcept
        {
            return (c >= '0') && (c <= '9');
        }

        [[nodiscard]]
        constexpr bool isHexDigit(const char c) noexcept
        {
            return isDigit(c) || ((c >= 'a') && (c <= 'f')) || ((c >= 'A') && (c <= 'F'));
        }

        [[nodiscard]]
        constexpr bool isJsonSpace(const char c) noexcept
        {
            return (c == ' ') || (c == '\t') || (c == '\r') || (c == '\n');
        }

        // tchar della RFC 9110: i caratteri ammessi nel nome di un header e
        // nel metodo.
        [[nodiscard]]
        constexpr bool isTokenChar(const char c) noexcept
        {
            if (((c >= 'a') && (c <= 'z')) || ((c >= 'A') && (c <= 'Z')) || isDigit(c))
            {
                return true;
            }

            switch (c)
            {
                case '!':
                case '#':
                case '$':
                case '%':
                case '&':
                case '\'':
                case '*':
                case '+':
                case '-':
                case '.':
                case '^':
                case '_':
                case '`':
                case '|':
                case '~':
                    return true;
                default:
                    return false;
            }
        }

        [[nodiscard]]
        bool equalsIgnoreCase(const std::string_view a, const std::string_view b) noexcept
        {
            if (a.size() != b.size())
            {
                return false;
            }

            for (std::size_t i{0U}; i < a.size(); ++i)
            {
                if (toLower(a[i]) != toLower(b[i]))
                {
                    return false;
                }
            }

            return true;
        }

        [[nodiscard]]
        std::string_view trim(std::string_view text) noexcept
        {
            while (!text.empty() && ((text.front() == ' ') || (text.front() == '\t')))
            {
                text.remove_prefix(1U);
            }

            while (!text.empty() && ((text.back() == ' ') || (text.back() == '\t')))
            {
                text.remove_suffix(1U);
            }

            return text;
        }

        // Confronto senza uscita anticipata sui byte: il tempo non dice
        // quanti caratteri del token sono giusti.
        [[nodiscard]]
        bool tokenMatches(const std::string_view given, const std::string_view expected) noexcept
        {
            if (expected.empty() || (given.size() != expected.size()))
            {
                return false;
            }

            unsigned difference{0U};
            for (std::size_t i{0U}; i < expected.size(); ++i)
            {
                difference |= static_cast<unsigned>(static_cast<unsigned char>(given[i]) ^
                                                    static_cast<unsigned char>(expected[i]));
            }

            return difference == 0U;
        }

        // Copia per il log: troncata e con i caratteri non stampabili
        // sostituiti da '?'.
        template <std::size_t N>
        void copyForLog(char (&out)[N], const std::string_view text) noexcept
        {
            std::size_t i{0U};
            for (; (i < text.size()) && (i + 1U < N); ++i)
            {
                const char c{text[i]};
                out[i] = ((c >= 0x20) && (c < 0x7F)) ? c : '?';
            }
            out[i] = '\0';
        }

        // Content-Length: solo cifre, al massimo kMaxRequestBytes (oltre e
        // comunque troppo lungo). false se non e un numero.
        [[nodiscard]]
        bool parseContentLength(const std::string_view text, std::size_t& value, bool& too_large) noexcept
        {
            if (text.empty())
            {
                return false;
            }

            value = 0U;
            too_large = false;

            for (const char c : text)
            {
                if (!isDigit(c))
                {
                    return false;
                }

                if (!too_large)
                {
                    value = (value * 10U) + static_cast<std::size_t>(c - '0');
                    if (value > kMaxRequestBytes)
                    {
                        too_large = true;
                    }
                }
            }

            return true;
        }

        // ---------- Richiesta ----------

        enum class Method : std::uint8_t
        {
            Get,
            Post,
            Other,
        };

        enum class Route : std::uint8_t
        {
            Humidity,
            Temperature,
            Servo,
            Unknown,
        };

        struct ParsedRequest
        {
            std::string_view method_text;
            std::string_view path;
            Method method{Method::Other};
            bool has_authorization{false};
            std::string_view authorization;
            std::string_view body;
        };

        enum class ParseError : std::uint8_t
        {
            None,
            Malformed,
            TooLarge,
            Incomplete,
            UnsupportedEncoding,
        };

        [[nodiscard]]
        ParseError parseRequest(const std::string_view data, ParsedRequest& out) noexcept
        {
            if (data.size() > kMaxRequestBytes)
            {
                return ParseError::TooLarge;
            }

            const std::size_t header_end{data.find(kHeaderEnd)};
            if (header_end == std::string_view::npos)
            {
                return (data.size() >= kMaxRequestBytes) ? ParseError::TooLarge : ParseError::Incomplete;
            }

            const std::string_view head{data.substr(0U, header_end + kLineEnd.size())};

            // Riga di richiesta: METODO SP PERCORSO SP HTTP/1.x
            const std::size_t line_end{head.find(kLineEnd)};
            const std::string_view request_line{head.substr(0U, line_end)};

            const std::size_t first_space{request_line.find(' ')};
            if ((first_space == std::string_view::npos) || (first_space == 0U))
            {
                return ParseError::Malformed;
            }

            const std::size_t second_space{request_line.find(' ', first_space + 1U)};
            if (second_space == std::string_view::npos)
            {
                return ParseError::Malformed;
            }

            out.method_text = request_line.substr(0U, first_space);
            out.path = request_line.substr(first_space + 1U, second_space - first_space - 1U);
            const std::string_view version{request_line.substr(second_space + 1U)};

            for (const char c : out.method_text)
            {
                if (!isTokenChar(c))
                {
                    return ParseError::Malformed;
                }
            }

            if (out.path.empty() || (out.path.front() != '/') || (out.path.find(' ') != std::string_view::npos))
            {
                return ParseError::Malformed;
            }

            if ((version != "HTTP/1.1") && (version != "HTTP/1.0"))
            {
                return ParseError::Malformed;
            }

            if (out.method_text == "GET")
            {
                out.method = Method::Get;
            }
            else if (out.method_text == "POST")
            {
                out.method = Method::Post;
            }
            else
            {
                out.method = Method::Other;
            }

            // Header: Nome: valore. Interessano Authorization, Content-Length
            // e Transfer-Encoding; gli altri si ignorano.
            bool has_length{false};
            std::size_t content_length{0U};
            std::size_t position{line_end + kLineEnd.size()};

            while (position < head.size())
            {
                const std::size_t next{head.find(kLineEnd, position)};
                const std::string_view line{head.substr(position, next - position)};
                position = next + kLineEnd.size();

                const std::size_t colon{line.find(':')};
                if ((colon == std::string_view::npos) || (colon == 0U))
                {
                    return ParseError::Malformed;
                }

                const std::string_view name{line.substr(0U, colon)};
                for (const char c : name)
                {
                    if (!isTokenChar(c))
                    {
                        return ParseError::Malformed;
                    }
                }

                const std::string_view value{trim(line.substr(colon + 1U))};

                if (equalsIgnoreCase(name, "Authorization"))
                {
                    out.has_authorization = true;
                    out.authorization = value;
                }
                else if (equalsIgnoreCase(name, "Content-Length"))
                {
                    std::size_t parsed{0U};
                    bool too_large{false};

                    if (!parseContentLength(value, parsed, too_large))
                    {
                        return ParseError::Malformed;
                    }

                    if (too_large)
                    {
                        return ParseError::TooLarge;
                    }

                    if (has_length && (parsed != content_length))
                    {
                        return ParseError::Malformed;
                    }

                    has_length = true;
                    content_length = parsed;
                }
                else if (equalsIgnoreCase(name, "Transfer-Encoding"))
                {
                    return ParseError::UnsupportedEncoding;
                }
            }

            const std::size_t body_begin{header_end + kHeaderEnd.size()};

            if ((body_begin + content_length) > kMaxRequestBytes)
            {
                return ParseError::TooLarge;
            }

            if ((data.size() - body_begin) < content_length)
            {
                return ParseError::Incomplete;
            }

            // Byte oltre il corpo dichiarato: una seconda richiesta sulla
            // stessa connessione, che non si serve (Connection: close).
            out.body = data.substr(body_begin, content_length);
            return ParseError::None;
        }

        [[nodiscard]]
        Route routeFor(std::string_view path) noexcept
        {
            // La query non conta.
            const std::size_t query{path.find('?')};
            if (query != std::string_view::npos)
            {
                path = path.substr(0U, query);
            }

            if (path == "/devices/humidity")
            {
                return Route::Humidity;
            }

            if (path == "/devices/temperature")
            {
                return Route::Temperature;
            }

            if (path == "/devices/servo")
            {
                return Route::Servo;
            }

            return Route::Unknown;
        }

        // ---------- JSON ----------

        // Lettore di un JSON in un buffer, senza allocazioni. Valida la
        // grammatica (RFC 8259); i soli valori che conserva sono le stringhe
        // che il chiamante chiede.
        class JsonReader
        {
        public:
            explicit JsonReader(const std::string_view text) noexcept
                : text_{text}
            {
            }

            void skipSpace() noexcept
            {
                while ((position_ < text_.size()) && isJsonSpace(text_[position_]))
                {
                    ++position_;
                }
            }

            [[nodiscard]]
            bool atEnd() const noexcept
            {
                return position_ >= text_.size();
            }

            [[nodiscard]]
            char peek() const noexcept
            {
                return atEnd() ? '\0' : text_[position_];
            }

            [[nodiscard]]
            bool consume(const char c) noexcept
            {
                if (peek() != c || atEnd())
                {
                    return false;
                }

                ++position_;
                return true;
            }

            // Stringa JSON. In `out` (se c'e) i caratteri ASCII stampabili,
            // fino a `capacity - 1`; `length` e la lunghezza intera, `ascii`
            // false se contiene caratteri fuori da 0x20-0x7E.
            [[nodiscard]]
            bool readString(char* const out, const std::size_t capacity, std::size_t& length, bool& ascii) noexcept
            {
                length = 0U;
                ascii = true;

                if (!consume('"'))
                {
                    return false;
                }

                for (;;)
                {
                    if (atEnd())
                    {
                        return false;
                    }

                    char c{text_[position_++]};

                    if (c == '"')
                    {
                        break;
                    }

                    if (static_cast<unsigned char>(c) < 0x20U)
                    {
                        return false;
                    }

                    if (c == '\\')
                    {
                        if (atEnd())
                        {
                            return false;
                        }

                        const char escape{text_[position_++]};

                        switch (escape)
                        {
                            case '"':
                            case '\\':
                            case '/':
                                c = escape;
                                break;
                            case 'b':
                            case 'f':
                            case 'n':
                            case 'r':
                            case 't':
                                c = '\0';
                                ascii = false;
                                break;
                            case 'u':
                            {
                                unsigned code{0U};
                                for (int digit{0}; digit < 4; ++digit)
                                {
                                    if (atEnd() || !isHexDigit(text_[position_]))
                                    {
                                        return false;
                                    }

                                    const char h{toLower(text_[position_++])};
                                    code = (code * 16U) +
                                           static_cast<unsigned>(isDigit(h) ? (h - '0') : (h - 'a' + 10));
                                }

                                if ((code >= 0x20U) && (code < 0x7FU))
                                {
                                    c = static_cast<char>(code);
                                }
                                else
                                {
                                    c = '\0';
                                    ascii = false;
                                }
                                break;
                            }
                            default:
                                return false;
                        }
                    }
                    else if ((static_cast<unsigned char>(c) >= 0x7FU))
                    {
                        ascii = false;
                        c = '\0';
                    }

                    if ((c != '\0') && (out != nullptr) && ((length + 1U) < capacity))
                    {
                        out[length] = c;
                    }

                    ++length;
                }

                if ((out != nullptr) && (capacity > 0U))
                {
                    out[(length < capacity) ? length : (capacity - 1U)] = '\0';
                }

                return true;
            }

            // Un valore qualsiasi, solo validato.
            [[nodiscard]]
            bool skipValue(const int depth) noexcept
            {
                if (depth > kMaxDepth)
                {
                    return false;
                }

                skipSpace();

                switch (peek())
                {
                    case '{':
                        return skipObject(depth);
                    case '[':
                        return skipArray(depth);
                    case '"':
                    {
                        std::size_t length{0U};
                        bool ascii{true};
                        return readString(nullptr, 0U, length, ascii);
                    }
                    case 't':
                        return literal("true");
                    case 'f':
                        return literal("false");
                    case 'n':
                        return literal("null");
                    default:
                        return number();
                }
            }

        private:
            static constexpr int kMaxDepth{16};

            [[nodiscard]]
            bool literal(const std::string_view word) noexcept
            {
                if (text_.substr(position_, word.size()) != word)
                {
                    return false;
                }

                position_ += word.size();
                return true;
            }

            [[nodiscard]]
            bool digits() noexcept
            {
                const std::size_t begin{position_};
                while (!atEnd() && isDigit(peek()))
                {
                    ++position_;
                }
                return position_ > begin;
            }

            [[nodiscard]]
            bool number() noexcept
            {
                (void)consume('-');

                if (consume('0'))
                {
                    // Nessuna cifra dopo uno zero iniziale.
                }
                else if (!digits())
                {
                    return false;
                }

                if (consume('.') && !digits())
                {
                    return false;
                }

                if ((peek() == 'e') || (peek() == 'E'))
                {
                    ++position_;
                    if (!consume('+'))
                    {
                        (void)consume('-');
                    }

                    if (!digits())
                    {
                        return false;
                    }
                }

                return true;
            }

            [[nodiscard]]
            bool skipObject(const int depth) noexcept
            {
                (void)consume('{');
                skipSpace();

                if (consume('}'))
                {
                    return true;
                }

                for (;;)
                {
                    skipSpace();
                    std::size_t length{0U};
                    bool ascii{true};

                    if (!readString(nullptr, 0U, length, ascii))
                    {
                        return false;
                    }

                    skipSpace();
                    if (!consume(':') || !skipValue(depth + 1))
                    {
                        return false;
                    }

                    skipSpace();
                    if (consume('}'))
                    {
                        return true;
                    }

                    if (!consume(','))
                    {
                        return false;
                    }
                }
            }

            [[nodiscard]]
            bool skipArray(const int depth) noexcept
            {
                (void)consume('[');
                skipSpace();

                if (consume(']'))
                {
                    return true;
                }

                for (;;)
                {
                    if (!skipValue(depth + 1))
                    {
                        return false;
                    }

                    skipSpace();
                    if (consume(']'))
                    {
                        return true;
                    }

                    if (!consume(','))
                    {
                        return false;
                    }
                }
            }

            std::string_view text_;
            std::size_t position_{0U};
        };

        // ---------- Risposta ----------

        [[nodiscard]]
        const char* reasonPhrase(const int status) noexcept
        {
            switch (status)
            {
                case 200:
                    return "OK";
                case 400:
                    return "Bad Request";
                case 401:
                    return "Unauthorized";
                case 404:
                    return "Not Found";
                case 405:
                    return "Method Not Allowed";
                case 408:
                    return "Request Timeout";
                case 409:
                    return "Conflict";
                case 413:
                    return "Content Too Large";
                case 500:
                    return "Internal Server Error";
                case 503:
                    return "Service Unavailable";
                default:
                    return "Error";
            }
        }

        [[nodiscard]]
        std::size_t formatResponse(
            const int status,
            const char* const extra_header,
            const char* const body,
            char* const response,
            const std::size_t capacity) noexcept
        {
            if ((response == nullptr) || (capacity == 0U))
            {
                return 0U;
            }

            std::size_t body_length{0U};
            while (body[body_length] != '\0')
            {
                ++body_length;
            }

            const int written{std::snprintf(
                response,
                capacity,
                "HTTP/1.1 %d %s\r\n"
                "Content-Type: application/json\r\n"
                "Content-Length: %u\r\n"
                "Connection: close\r\n"
                "%s"
                "\r\n"
                "%s",
                status,
                reasonPhrase(status),
                static_cast<unsigned>(body_length),
                extra_header,
                body)};

            if (written < 0)
            {
                return 0U;
            }

            // Troncata: non succede con le risposte di questo modulo
            // (kMaxResponseBytes basta), ma non si manda mai oltre il buffer.
            return (static_cast<std::size_t>(written) < capacity) ? static_cast<std::size_t>(written) : capacity - 1U;
        }

        [[nodiscard]]
        std::size_t formatErrorWithHeader(
            const int status,
            const char* const reason,
            const char* const extra_header,
            char* const response,
            const std::size_t capacity) noexcept
        {
            char body[96];
            (void)std::snprintf(body, sizeof(body), "{\"error\": \"%s\"}", reason);
            return formatResponse(status, extra_header, body, response, capacity);
        }

        // Decimi come numero JSON: 234 -> 23.4, -5 -> -0.5.
        void formatTenths(char (&out)[16], const std::int16_t tenths) noexcept
        {
            const int value{tenths};
            const int magnitude{(value < 0) ? -value : value};
            (void)std::snprintf(out, sizeof(out), "%s%d.%d", (value < 0) ? "-" : "", magnitude / 10, magnitude % 10);
        }
    }

    // ---------- Funzioni pubbliche ----------

    FrameStatus checkFrame(const char* const data, const std::size_t length) noexcept
    {
        if (data == nullptr)
        {
            return FrameStatus::Incomplete;
        }

        ParsedRequest request{};

        switch (parseRequest(std::string_view{data, length}, request))
        {
            case ParseError::Incomplete:
                return FrameStatus::Incomplete;
            case ParseError::TooLarge:
                return FrameStatus::TooLarge;
            case ParseError::None:
            case ParseError::Malformed:
            case ParseError::UnsupportedEncoding:
                break;
        }

        // Anche una richiesta malformata e "completa": si risponde 400.
        return FrameStatus::Complete;
    }

    BodyError parseServoBody(const char* const body, const std::size_t length, ServoCommandBody& out) noexcept
    {
        if (body == nullptr)
        {
            return BodyError::InvalidJson;
        }

        JsonReader reader{std::string_view{body, length}};

        // value: "ON"/"OFF" sta in 4 caratteri; piu lungo e comunque non ammesso.
        char value[8]{};
        std::size_t value_length{0U};
        bool value_ascii{true};
        bool value_seen{false};
        bool value_is_string{false};

        char command_id[kMaxCommandIdLength + 1U]{};
        std::size_t command_id_length{0U};
        bool command_id_ascii{true};
        bool command_id_seen{false};
        bool command_id_is_string{false};

        reader.skipSpace();
        if (!reader.consume('{'))
        {
            return BodyError::InvalidJson;
        }

        reader.skipSpace();
        if (!reader.consume('}'))
        {
            for (;;)
            {
                reader.skipSpace();

                char key[16]{};
                std::size_t key_length{0U};
                bool key_ascii{true};

                if (!reader.readString(key, sizeof(key), key_length, key_ascii))
                {
                    return BodyError::InvalidJson;
                }

                reader.skipSpace();
                if (!reader.consume(':'))
                {
                    return BodyError::InvalidJson;
                }

                reader.skipSpace();

                const std::string_view key_text{key, (key_length < sizeof(key)) ? key_length : 0U};

                if (key_ascii && (key_text == "value"))
                {
                    value_seen = true;
                    value_is_string = (reader.peek() == '"');

                    if (value_is_string
                            ? !reader.readString(value, sizeof(value), value_length, value_ascii)
                            : !reader.skipValue(0))
                    {
                        return BodyError::InvalidJson;
                    }
                }
                else if (key_ascii && (key_text == "command_id"))
                {
                    command_id_seen = true;
                    command_id_is_string = (reader.peek() == '"');

                    if (command_id_is_string
                            ? !reader.readString(command_id, sizeof(command_id), command_id_length, command_id_ascii)
                            : !reader.skipValue(0))
                    {
                        return BodyError::InvalidJson;
                    }
                }
                else if (!reader.skipValue(0))
                {
                    return BodyError::InvalidJson;
                }

                reader.skipSpace();
                if (reader.consume('}'))
                {
                    break;
                }

                if (!reader.consume(','))
                {
                    return BodyError::InvalidJson;
                }
            }
        }

        reader.skipSpace();
        if (!reader.atEnd())
        {
            return BodyError::InvalidJson;
        }

        // value: ON oppure OFF, senza distinguere maiuscole e minuscole.
        if (!value_seen || !value_is_string || !value_ascii || (value_length >= sizeof(value)))
        {
            return BodyError::InvalidValue;
        }

        const std::string_view value_text{value, value_length};
        if (equalsIgnoreCase(value_text, "ON"))
        {
            out.value = ServoState::On;
        }
        else if (equalsIgnoreCase(value_text, "OFF"))
        {
            out.value = ServoState::Off;
        }
        else
        {
            return BodyError::InvalidValue;
        }

        if (!command_id_seen)
        {
            return BodyError::MissingCommandId;
        }

        if (!command_id_is_string || !command_id_ascii || (command_id_length == 0U) ||
            (command_id_length > kMaxCommandIdLength))
        {
            return BodyError::InvalidCommandId;
        }

        // Finisce nella risposta e nel log: niente virgolette ne barre.
        for (std::size_t i{0U}; i < command_id_length; ++i)
        {
            if ((command_id[i] == '"') || (command_id[i] == '\\'))
            {
                return BodyError::InvalidCommandId;
            }
        }

        for (std::size_t i{0U}; i <= command_id_length; ++i)
        {
            out.command_id[i] = command_id[i];
        }

        return BodyError::None;
    }

    int statusForOutcome(const CommandOutcome outcome) noexcept
    {
        switch (outcome)
        {
            case CommandOutcome::Execute:
            case CommandOutcome::AlreadyInPosition:
            case CommandOutcome::Duplicate:
                return 200;

            case CommandOutcome::WriteFailed:
            case CommandOutcome::VerifyTimeout:
            case CommandOutcome::VerifyFailed:
            case CommandOutcome::EchoMismatch:
                return 500;

            default:
                return 409;
        }
    }

    HttpApi::HttpApi(const char* const token, IServoControl& servo, ISensorSource& sensor) noexcept
        : token_{token},
          servo_{servo},
          sensor_{sensor}
    {
    }

    std::size_t HttpApi::formatError(
        const int status,
        const char* const reason,
        char* const response,
        const std::size_t capacity) noexcept
    {
        return formatErrorWithHeader(status, reason, "", response, capacity);
    }

    bool HttpApi::wasExecuted(const char* const command_id) const noexcept
    {
        const std::string_view id{command_id};

        for (const RememberedId& remembered : executed_)
        {
            if (remembered.used && (id == remembered.id))
            {
                return true;
            }
        }

        return false;
    }

    void HttpApi::rememberExecuted(const char* const command_id) noexcept
    {
        RememberedId& slot{executed_[next_executed_]};

        std::size_t i{0U};
        for (; (command_id[i] != '\0') && (i < kMaxCommandIdLength); ++i)
        {
            slot.id[i] = command_id[i];
        }
        slot.id[i] = '\0';
        slot.used = true;

        next_executed_ = (next_executed_ + 1U) % kRememberedCommandIds;
    }

    std::size_t HttpApi::handle(
        const char* const request,
        const std::size_t length,
        const std::uint32_t now_ms,
        char* const response,
        const std::size_t capacity,
        RequestLog& log) noexcept
    {
        log = RequestLog{};
        copyForLog(log.method, "?");
        copyForLog(log.path, "?");

        const auto reply = [&](const int status, const char* const extra_header, const char* const body) {
            log.status = status;
            return formatResponse(status, extra_header, body, response, capacity);
        };

        const auto fail = [&](const int status, const char* const reason, const char* const extra_header = "") {
            log.status = status;
            return formatErrorWithHeader(status, reason, extra_header, response, capacity);
        };

        if (request == nullptr)
        {
            return fail(400, "empty request");
        }

        ParsedRequest parsed{};

        switch (parseRequest(std::string_view{request, length}, parsed))
        {
            case ParseError::None:
                break;
            case ParseError::TooLarge:
                return fail(413, "request too large");
            case ParseError::Incomplete:
                return fail(400, "incomplete request");
            case ParseError::UnsupportedEncoding:
                return fail(400, "transfer-encoding not supported");
            case ParseError::Malformed:
                return fail(400, "malformed request");
        }

        copyForLog(log.method, parsed.method_text);
        copyForLog(log.path, parsed.path);

        // Authorization: Bearer <token>; lo schema senza distinguere
        // maiuscole e minuscole.
        {
            constexpr std::string_view kScheme{"Bearer"};
            const std::string_view value{parsed.authorization};
            const bool has_scheme{parsed.has_authorization && (value.size() > kScheme.size()) &&
                                  equalsIgnoreCase(value.substr(0U, kScheme.size()), kScheme) &&
                                  ((value[kScheme.size()] == ' ') || (value[kScheme.size()] == '\t'))};

            const std::string_view expected{(token_ != nullptr) ? std::string_view{token_} : std::string_view{}};

            if (!has_scheme || !tokenMatches(trim(value.substr(kScheme.size())), expected))
            {
                return fail(401, "unauthorized", "WWW-Authenticate: Bearer\r\n");
            }
        }

        const Route route{routeFor(parsed.path)};

        if (route == Route::Unknown)
        {
            return fail(404, "not found");
        }

        if (route != Route::Servo)
        {
            if (parsed.method != Method::Get)
            {
                return fail(405, "method not allowed", "Allow: GET\r\n");
            }

            const SensorSnapshot snapshot{sensor_.snapshot()};

            if (!snapshot.valid)
            {
                return fail(503, "sensor not read yet");
            }

            if (static_cast<std::uint32_t>(now_ms - snapshot.taken_ms) > kMaxReadingAgeMs)
            {
                return fail(503, "reading too old");
            }

            char number[16];
            formatTenths(number, (route == Route::Temperature) ? snapshot.temperature_dc : snapshot.humidity_dpct);

            char body[48];
            (void)std::snprintf(body, sizeof(body), "{\"value\": %s}", number);
            return reply(200, "", body);
        }

        if (parsed.method == Method::Get)
        {
            char body[32];
            (void)std::snprintf(body, sizeof(body), "{\"value\": \"%s\"}", servoStateName(servo_.state()));
            return reply(200, "", body);
        }

        if (parsed.method != Method::Post)
        {
            return fail(405, "method not allowed", "Allow: GET, POST\r\n");
        }

        ServoCommandBody command{};

        switch (parseServoBody(parsed.body.data(), parsed.body.size(), command))
        {
            case BodyError::None:
                break;
            case BodyError::InvalidJson:
                return fail(400, "invalid json");
            case BodyError::InvalidValue:
                return fail(400, "invalid value");
            case BodyError::MissingCommandId:
                return fail(400, "missing command_id");
            case BodyError::InvalidCommandId:
                return fail(400, "invalid command_id");
        }

        log.command = true;
        log.command_value = command.value;
        for (std::size_t i{0U}; i < sizeof(log.command_id); ++i)
        {
            log.command_id[i] = command.command_id[i];
        }

        // Ripetizione di un comando gia eseguito: non si riesegue.
        if (wasExecuted(command.command_id))
        {
            log.repeated = true;
            log.outcome = CommandOutcome::Duplicate;
        }
        else
        {
            log.outcome = servo_.command(command.value);

            if (log.outcome == CommandOutcome::Execute)
            {
                rememberExecuted(command.command_id);
            }
        }

        const int status{statusForOutcome(log.outcome)};

        if (status != 200)
        {
            return fail(status, commands::outcomeReason(log.outcome));
        }

        char body[64];
        (void)std::snprintf(
            body,
            sizeof(body),
            "{\"value\": \"%s\", \"outcome\": \"%s\"}",
            servoStateName(servo_.state()),
            commands::outcomeReason(log.outcome));
        return reply(200, "", body);
    }
}
