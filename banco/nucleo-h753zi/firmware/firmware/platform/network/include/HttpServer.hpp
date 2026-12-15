#pragma once

#include <cstddef>
#include <cstdint>

#include "EthernetNetwork.hpp"
#include "FreeRTOS.h"
#include "HttpApi.hpp"
#include "task.h"

struct netconn;

namespace app::platform::network
{
    // Server HTTP in chiaro sopra le netconn di lwIP (livello 2): un task
    // dedicato, una connessione alla volta, Connection: close. Trasporta e
    // basta: i byte ricevuti vanno a http::HttpApi, che prepara la risposta.
    //
    // Per ogni connessione: ricezione fino alla richiesta intera
    // (http::checkFrame), al massimo http::kMaxRequestBytes e 3 s in tutto;
    // poi la risposta, la chiusura e la riga di log. Allo scadere dei 3 s
    // con una richiesta a meta risponde 408; senza nessun byte chiude e basta.
    //
    // I buffer sono membri (memoria statica dell'oggetto): nessuna
    // allocazione per richiesta oltre ai pbuf e ai netbuf di lwIP.
    class HttpServer final
    {
    public:
        // Chiamata dal task del server dopo ogni risposta inviata.
        using LogFunction = void (*)(const http::RequestLog& log);

        HttpServer(std::uint16_t port, http::HttpApi& api, const EthernetNetwork& network, LogFunction log) noexcept
            : port_{port},
              api_{api},
              network_{network},
              log_{log}
        {
        }

        // Crea il task. Una volta, a scheduler avviato.
        [[nodiscard]]
        bool start() noexcept;

    private:
        // 4 KiB: HttpApi::handle (snprintf, lettore JSON, RequestLog), le
        // chiamate netconn e la funzione di log (vsnprintf sulla UART).
        static constexpr std::uint32_t kStackWords{1024U};

        static constexpr std::uint32_t kReceiveTimeoutMs{3000U};

        static void threadEntry(void* argument);
        void run() noexcept;
        void serve(struct netconn* client) noexcept;
        void send(struct netconn* client, std::size_t length) noexcept;

        std::uint16_t port_;
        http::HttpApi& api_;
        const EthernetNetwork& network_;
        LogFunction log_;

        bool started_{false};

        char request_[http::kMaxRequestBytes]{};
        char response_[http::kMaxResponseBytes]{};

        StaticTask_t control_block_{};
        StackType_t stack_[kStackWords]{};
    };
}
