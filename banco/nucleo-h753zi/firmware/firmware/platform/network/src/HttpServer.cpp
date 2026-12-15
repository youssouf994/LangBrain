#include "HttpServer.hpp"

#include <cstring>

#include "cmsis_os2.h"
#include "lwip/api.h"

namespace app::platform::network
{
    namespace
    {
        // Attesa dello stack lwIP all'avvio.
        constexpr std::uint32_t kStackPollMs{100U};

        // Pausa dopo un errore di netconn (bind, listen, accept) prima di
        // riprovare: evita un ciclo stretto se lwIP resta senza memoria.
        constexpr std::uint32_t kRetryDelayMs{1000U};
    }

    bool HttpServer::start() noexcept
    {
        if (started_)
        {
            return true;
        }

        osThreadAttr_t attributes{};
        attributes.name = "http";
        attributes.cb_mem = &control_block_;
        attributes.cb_size = sizeof(control_block_);
        attributes.stack_mem = stack_;
        attributes.stack_size = sizeof(stack_);
        attributes.priority = osPriorityBelowNormal;

        started_ = (osThreadNew(&HttpServer::threadEntry, this, &attributes) != nullptr);
        return started_;
    }

    void HttpServer::threadEntry(void* const argument)
    {
        static_cast<HttpServer*>(argument)->run();

        for (;;)
        {
            osDelay(osWaitForever);
        }
    }

    void HttpServer::run() noexcept
    {
        // Le netconn passano messaggi al thread di lwIP: deve esistere.
        while (!network_.stackReady())
        {
            osDelay(kStackPollMs);
        }

        for (;;)
        {
            struct netconn* const listener{netconn_new(NETCONN_TCP)};

            if (listener == nullptr)
            {
                osDelay(kRetryDelayMs);
                continue;
            }

            if ((netconn_bind(listener, IP4_ADDR_ANY, port_) != ERR_OK) ||
                (netconn_listen_with_backlog(listener, 1U) != ERR_OK))
            {
                (void)netconn_delete(listener);
                osDelay(kRetryDelayMs);
                continue;
            }

            // Una connessione alla volta: la prossima si accetta solo dopo
            // aver chiuso questa.
            for (;;)
            {
                struct netconn* client{nullptr};
                const err_t accepted{netconn_accept(listener, &client)};

                if (accepted != ERR_OK)
                {
                    // ERR_ABRT: un client e caduto prima dell'accept, si
                    // continua. Ogni altro errore: si ricrea il listener.
                    if (accepted == ERR_ABRT)
                    {
                        continue;
                    }
                    break;
                }

                serve(client);

                (void)netconn_close(client);
                (void)netconn_delete(client);
            }

            (void)netconn_delete(listener);
            osDelay(kRetryDelayMs);
        }
    }

    void HttpServer::send(struct netconn* const client, const std::size_t length) noexcept
    {
        if (length > 0U)
        {
            (void)netconn_write(client, response_, length, NETCONN_COPY);
        }
    }

    void HttpServer::serve(struct netconn* const client) noexcept
    {
        const std::uint32_t begin_ms{osKernelGetTickCount()};
        std::size_t length{0U};
        http::FrameStatus frame{http::FrameStatus::Incomplete};
        bool timed_out{false};
        bool closed{false};

        while (frame == http::FrameStatus::Incomplete)
        {
            const std::uint32_t elapsed{osKernelGetTickCount() - begin_ms};

            if (elapsed >= kReceiveTimeoutMs)
            {
                timed_out = true;
                break;
            }

            // Il tempo che resta dei 3 s complessivi (almeno 1 ms: 0 vuol
            // dire attesa senza limite).
            netconn_set_recvtimeout(client, static_cast<int>(kReceiveTimeoutMs - elapsed));

            struct netbuf* buffer{nullptr};
            const err_t received{netconn_recv(client, &buffer)};

            if (received == ERR_TIMEOUT)
            {
                timed_out = true;
                break;
            }

            if (received != ERR_OK)
            {
                // Il client ha chiuso o la connessione e caduta.
                closed = true;
                break;
            }

            // Si copia fino a riempire il buffer: oltre, checkFrame dice
            // TooLarge (header senza fine o Content-Length oltre il limite).
            do
            {
                void* data{nullptr};
                u16_t size{0U};
                netbuf_data(buffer, &data, &size);

                const std::size_t room{sizeof(request_) - length};
                const std::size_t copied{(size < room) ? size : room};
                std::memcpy(&request_[length], data, copied);
                length += copied;
            } while (netbuf_next(buffer) >= 0);

            netbuf_delete(buffer);

            frame = http::checkFrame(request_, length);
        }

        if (closed)
        {
            return;
        }

        http::RequestLog log{};

        if (timed_out)
        {
            // Nessun byte: una connessione aperta e lasciata li, si chiude.
            if (length == 0U)
            {
                return;
            }

            log.status = 408;
            std::strcpy(log.method, "?");
            std::strcpy(log.path, "?");
            send(client, http::HttpApi::formatError(408, "request timeout", response_, sizeof(response_)));
        }
        else
        {
            send(client, api_.handle(request_, length, osKernelGetTickCount(), response_, sizeof(response_), log));
        }

        if (log_ != nullptr)
        {
            log_(log);
        }
    }
}
