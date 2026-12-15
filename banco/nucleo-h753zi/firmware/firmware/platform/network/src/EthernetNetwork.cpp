#include "EthernetNetwork.hpp"

#include "ethernetif.h"
#include "lwip/dhcp.h"
#include "lwip/ip4_addr.h"
#include "lwip/tcpip.h"

namespace app::platform::network
{
    namespace
    {
        [[nodiscard]]
        ip4_addr_t toLwip(const Ipv4Address& address) noexcept
        {
            ip4_addr_t result{};
            IP4_ADDR(
                &result,
                address.octets[0],
                address.octets[1],
                address.octets[2],
                address.octets[3]);
            return result;
        }

        // Periodo della sorveglianza del cavo e del DHCP.
        constexpr std::uint32_t kLinkPollMs{100U};
    }

    bool EthernetNetwork::start() noexcept
    {
        if (started_)
        {
            return true;
        }

        osThreadAttr_t attributes{};
        attributes.name = "network";
        attributes.cb_mem = &control_block_;
        attributes.cb_size = sizeof(control_block_);
        attributes.stack_mem = stack_;
        attributes.stack_size = sizeof(stack_);
        attributes.priority = osPriorityBelowNormal;

        started_ = (osThreadNew(&EthernetNetwork::threadEntry, this, &attributes)
                    != nullptr);
        return started_;
    }

    bool EthernetNetwork::linkUp() const noexcept
    {
        // Letture di soli flag: non richiedono il lock dello stack.
        return stackReady() &&
               (netif_is_link_up(&netif_) != 0) &&
               (netif_is_up(&netif_) != 0);
    }

    Ipv4Address EthernetNetwork::address() const noexcept
    {
        ip4_addr_t lwip_address{};
        ip4_addr_set_u32(&lwip_address, address_.load(std::memory_order_acquire));

        return Ipv4Address{{
            static_cast<std::uint8_t>(ip4_addr1(&lwip_address)),
            static_cast<std::uint8_t>(ip4_addr2(&lwip_address)),
            static_cast<std::uint8_t>(ip4_addr3(&lwip_address)),
            static_cast<std::uint8_t>(ip4_addr4(&lwip_address)),
        }};
    }

    void EthernetNetwork::threadEntry(void* const argument)
    {
        static_cast<EthernetNetwork*>(argument)->run();

        // run() ritorna soltanto se l'interfaccia non e utilizzabile.
        // Il thread resta fermo invece di terminare: la sua memoria e
        // statica e non c'e nulla da liberare.
        for (;;)
        {
            osDelay(osWaitForever);
        }
    }

    void EthernetNetwork::run() noexcept
    {
        // Crea il thread interno di lwIP e inizializza heap e pool.
        tcpip_init(nullptr, nullptr);

        // Le funzioni netif_* e dhcp_* appartengono al nucleo di lwIP: fuori
        // dal suo thread vanno chiamate tenendo il lock.
        LOCK_TCPIP_CORE();

        // ethernetif_init configura il PHY e, se il cavo e gia collegato,
        // avvia il MAC. tcpip_input consegna i frame ricevuti al thread
        // di lwIP. L'indirizzo parte vuoto: lo assegna il DHCP.
        struct netif* const added{
            netif_add(
                &netif_,
                IP4_ADDR_ANY4,
                IP4_ADDR_ANY4,
                IP4_ADDR_ANY4,
                nullptr,
                &ethernetif_init,
                &tcpip_input)
        };

        if (added != nullptr)
        {
            netif_set_default(&netif_);

            // dhcp_start rifiuta una netif abbassata (ERR_ARG) e in quel caso
            // il DHCP non esiste piu: al collegamento del cavo non ci sarebbe
            // nulla da far ripartire. ethernetif_init la lascia abbassata se
            // all'avvio il cavo e scollegato, quindi la si alza qui; lo stato
            // del cavo (link) resta quello letto dal PHY.
            netif_set_up(&netif_);

            // Con il cavo scollegato il DHCP resta in attesa e riparte da
            // solo quando il collegamento sale (dhcp_network_changed_link_up).
            (void)dhcp_start(&netif_);
        }

        UNLOCK_TCPIP_CORE();

        // Da qui gli altri thread possono passare lavoro a lwIP.
        stack_ready_.store(true, std::memory_order_release);

        if ((added == nullptr) || (ethernetif_is_ready() == 0))
        {
            return;
        }

        // Sorveglia il cavo, segue il DHCP e applica la riserva statica.
        // Non ritorna.
        for (;;)
        {
            if (restart_requested_.exchange(false, std::memory_order_acq_rel))
            {
                ethernetif_force_link_down(&netif_);
                restart_count_.fetch_add(1U, std::memory_order_relaxed);
            }

            // ethernetif_poll_link passa da netifapi, che prende il lock da
            // sola: va chiamata senza tenerlo.
            const bool link_up{ethernetif_poll_link(&netif_) != 0};

            LOCK_TCPIP_CORE();
            updateAddressLocked(link_up, xTaskGetTickCount());
            UNLOCK_TCPIP_CORE();

            osDelay(kLinkPollMs);
        }
    }

    void EthernetNetwork::updateAddressLocked(const bool link_up, const TickType_t now) noexcept
    {
        // Il tempo del DHCP si conta dal momento in cui il cavo risulta
        // collegato, non dall'avvio: un cavo inserito tardi ha i suoi 10 s.
        if (link_up && !link_was_up_)
        {
            link_up_since_ = now;
        }
        link_was_up_ = link_up;

        if (config_.fallback_enabled && !fallback_applied_ && link_up &&
            (dhcp_supplied_address(&netif_) == 0U) &&
            (static_cast<TickType_t>(now - link_up_since_) >= pdMS_TO_TICKS(config_.dhcp_timeout_ms)))
        {
            const ip4_addr_t address{toLwip(config_.fallback.address)};
            const ip4_addr_t netmask{toLwip(config_.fallback.netmask)};
            const ip4_addr_t gateway{toLwip(config_.fallback.gateway)};

            dhcp_release_and_stop(&netif_);
            netif_set_addr(&netif_, &address, &netmask, &gateway);
            fallback_applied_ = true;
        }

        AddressSource source{AddressSource::None};
        if (fallback_applied_)
        {
            source = AddressSource::Static;
        }
        else if (dhcp_supplied_address(&netif_) != 0U)
        {
            source = AddressSource::Dhcp;
        }

        address_.store(ip4_addr_get_u32(netif_ip4_addr(&netif_)), std::memory_order_release);
        source_.store(static_cast<std::uint8_t>(source), std::memory_order_release);
    }
}
