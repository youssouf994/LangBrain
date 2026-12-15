#pragma once

// Porta di un campionatore a filo singolo (livello porte), provvisoria:
// serve al sensore ambiente di prova da banco (decisioni DHT11 del 12
// ottobre).
//
// Il rapporto e lo stesso tra ISerialTransport e il driver Modbus: il
// livello 2 trasporta, il 5 interpreta. Chi implementa questa porta (la
// piattaforma) porta la linea bassa, rilascia, campiona la risposta e
// consegna solo le durate grezze degli impulsi alti; non sa che cosa
// significhino. La decodifica in bit, byte e checksum e di chi la usa
// (devices/drivers/dht11).
//
// La lettura e in due fasi perche l'avvio vuole la linea bassa per almeno
// 18 ms: beginRead porta la linea bassa e ritorna subito; completeRead,
// chiamata dopo, rilascia la linea e campiona (la parte con gli interrupt
// mascherati, qualche ms).

#include <array>
#include <cstddef>
#include <cstdint>

namespace app::ports
{
    // Impulsi alti che il sensore manda dopo la risposta: uno per bit.
    inline constexpr std::size_t kSingleWireSampleCount{40U};

    // Durate degli impulsi alti, in microsecondi, nell'ordine di arrivo.
    using SingleWireDurations = std::array<std::uint16_t, kSingleWireSampleCount>;

    enum class SingleWireReadStatus : std::uint8_t
    {
        // Le 40 durate sono state riempite.
        Ok,

        // completeRead chiamata prima che l'impulso di avvio sia durato
        // abbastanza: non e un fallimento e la lettura in corso resta aperta.
        NotReady,

        // Nessuna risposta o temporizzazione fuori limite, oppure nessuna
        // lettura aperta. La lettura e chiusa e la linea rilasciata.
        Failed,
    };

    class ISingleWireSampler
    {
    public:
        virtual ~ISingleWireSampler() = default;

        // Porta la linea bassa e ritorna. false se il campionatore non e
        // utilizzabile (linea non configurata, base dei tempi assente): la
        // linea resta rilasciata e nessuna lettura parte.
        [[nodiscard]]
        virtual bool beginRead() noexcept = 0;

        // Chiude la lettura aperta da beginRead. Senza una lettura aperta
        // ritorna Failed. `durations_us` e scritto solo con Ok.
        [[nodiscard]]
        virtual SingleWireReadStatus completeRead(SingleWireDurations& durations_us) noexcept = 0;
    };
}
