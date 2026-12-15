#pragma once

// Driver del DHT11 (livello 5), provvisorio: sensore di prova da banco
// (decisioni DHT11 del 12 ottobre).
//
// Implementa ports::IAmbientSensor sopra un ports::ISingleWireSampler: lo
// stesso rapporto che c'e tra il trasporto seriale (livello 2, trasporta) e il
// driver Modbus (livello 5, interpreta). Il campionatore porta la linea
// bassa, rilascia e consegna le 40 durate degli impulsi alti; qui si
// decodificano in bit, byte e checksum (Dht11Frame) e si ricavano umidita e
// temperatura in decimi. Nessun accesso alla piattaforma, nessun heap.

#include <cstdint>

#include "Dht11Frame.hpp"
#include "IAmbientSensor.hpp"
#include "ISingleWireSampler.hpp"

namespace app::devices::dht11
{
    // Contatori della decodifica, per GDB (prova da banco). Qui vanno gli
    // errori di checksum e di dati incoerenti: non diventano codici di stato.
    struct Dht11Stats
    {
        volatile std::uint32_t ok_count;
        volatile std::uint32_t checksum_error_count;
        volatile std::uint32_t invalid_data_count;

        // Il campionatore non ha risposto o ha sforato i tempi.
        volatile std::uint32_t sampler_failed_count;
    };

    class Dht11Driver final : public ports::IAmbientSensor
    {
    public:
        // `stats` e facoltativo: se c'e, deve vivere piu del driver.
        explicit Dht11Driver(ports::ISingleWireSampler& sampler, Dht11Stats* stats = nullptr) noexcept;

        [[nodiscard]]
        bool beginRead() noexcept override;

        // NotReady se il campionatore non ha ancora finito l'impulso di avvio
        // (nessun conteggio); Failed se non ha risposto, se il checksum non
        // torna o se i dati sono impossibili; Ok con i valori in decimi.
        [[nodiscard]]
        ports::AmbientReadStatus completeRead(ports::AmbientReading& out) noexcept override;

    private:
        void count(volatile std::uint32_t Dht11Stats::*counter) const noexcept;

        ports::ISingleWireSampler& sampler_;
        Dht11Stats* stats_;
        ports::SingleWireDurations durations_{};
    };
}
