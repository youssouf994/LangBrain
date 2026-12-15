#pragma once

#include <atomic>
#include <cstdint>

#include "FreeRTOS.h"
#include "cmsis_os2.h"
#include "lwip/netif.h"
#include "task.h"

namespace app::platform::network
{
    // Indirizzo IPv4 scritto come quattro numeri, nell'ordine in cui si
    // leggono: {192, 168, 10, 51}.
    struct Ipv4Address
    {
        std::uint8_t octets[4];
    };

    struct Ipv4Config
    {
        Ipv4Address address;
        Ipv4Address netmask;
        Ipv4Address gateway;
    };

    // Indirizzo chiesto al DHCP. Con fallback_enabled, se non arriva entro
    // dhcp_timeout_ms dal momento in cui il cavo risulta collegato, il DHCP
    // si ferma e si usa fallback: da quel momento l'indirizzo resta statico
    // fino al riavvio. Senza, si aspetta il DHCP senza limite di tempo.
    struct NetworkConfig
    {
        Ipv4Config fallback;
        std::uint32_t dhcp_timeout_ms;
        bool fallback_enabled;
    };

    // Da dove viene l'indirizzo dell'interfaccia.
    enum class AddressSource : std::uint8_t
    {
        // Nessun indirizzo: cavo mai collegato o DHCP ancora in corso.
        None,
        Dhcp,
        // Indirizzo statico di riserva, dopo il timeout del DHCP.
        Static,
    };

    // Avvia lo stack lwIP e l'interfaccia Ethernet.
    //
    // Tutto il lavoro avviene in un thread proprio: l'inizializzazione del
    // PHY attende fino a due secondi. Se la rete non parte (MAC non pronto,
    // PHY assente) il resto del firmware continua a funzionare.
    //
    // Il thread sorveglia il cavo ogni 100 ms, alza o abbassa l'interfaccia,
    // segue il DHCP e, se la riserva e attiva, passa all'indirizzo statico
    // allo scadere del tempo.
    // Su richiesta (requestRestart) riavvia il collegamento: MAC fermato e
    // interfaccia abbassata, poi rialzata al passo successivo.
    class EthernetNetwork final
    {
    public:
        explicit constexpr EthernetNetwork(const NetworkConfig& config) noexcept
            : config_{config}
        {
        }

        // Crea il thread di rete. Va chiamata una sola volta, a scheduler
        // avviato. Restituisce false se il thread non puo essere creato.
        [[nodiscard]]
        bool start() noexcept;

        // true da quando lwIP accetta chiamate da altri thread.
        [[nodiscard]]
        bool stackReady() const noexcept
        {
            return stack_ready_.load(std::memory_order_acquire);
        }

        // true quando il cavo e collegato e l'interfaccia e attiva.
        [[nodiscard]]
        bool linkUp() const noexcept;

        // Indirizzo attuale dell'interfaccia (0.0.0.0 se non ce n'e uno),
        // aggiornato dal thread di rete a ogni passo. Da qualunque task.
        [[nodiscard]]
        Ipv4Address address() const noexcept;

        [[nodiscard]]
        AddressSource addressSource() const noexcept
        {
            return static_cast<AddressSource>(source_.load(std::memory_order_acquire));
        }

        // Chiede al thread di rete di riavviare il collegamento. Da
        // qualunque task, non blocca.
        void requestRestart() noexcept
        {
            restart_requested_.store(true, std::memory_order_release);
        }

        [[nodiscard]]
        std::uint32_t restartCount() const noexcept
        {
            return restart_count_.load(std::memory_order_relaxed);
        }

    private:
        // 3 KiB: il thread esegue l'inizializzazione del PHY e poi il ciclo
        // che sorveglia il cavo.
        static constexpr std::uint32_t kStackWords{768U};

        static void threadEntry(void* argument);
        void run() noexcept;

        // Un passo del DHCP e della riserva statica: va chiamato con il lock
        // di lwIP preso.
        void updateAddressLocked(bool link_up, TickType_t now) noexcept;

        NetworkConfig config_;

        struct netif netif_{};
        std::atomic<bool> stack_ready_{false};
        std::atomic<bool> restart_requested_{false};
        std::atomic<std::uint32_t> restart_count_{0U};

        // Indirizzo nel formato di lwIP (ordine di rete) e sua origine.
        std::atomic<std::uint32_t> address_{0U};
        std::atomic<std::uint8_t> source_{static_cast<std::uint8_t>(AddressSource::None)};

        // Stato del thread di rete, usato solo da lui.
        bool link_was_up_{false};
        TickType_t link_up_since_{0U};
        bool fallback_applied_{false};

        bool started_{false};

        // Memoria statica del thread: nessuna allocazione dall'heap.
        StaticTask_t control_block_{};
        StackType_t stack_[kStackWords]{};
    };
}
