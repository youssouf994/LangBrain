#pragma once

// Porta del sensore ambiente (temperatura e umidita), provvisoria: sensore di
// prova da banco collegato a un GPIO (decisioni DHT11 del 12 ottobre).
//
// La lettura e in due fasi perche il DHT11 vuole la linea bassa per almeno
// 18 ms prima di rispondere: aspettarli dentro una sola chiamata terrebbe
// fermo il task di acquisizione. beginRead porta la linea bassa e ritorna
// subito; completeRead, chiamata almeno 18 ms dopo, rilascia la linea e
// campiona la risposta (la parte con gli interrupt mascherati, qualche ms).
//
// Nessun tipo di piattaforma: l'adattatore STM32 sta in platform/stm32.

#include <cstdint>

namespace app::ports
{
    // Valori interi, nessuna virgola mobile: decimi di grado Celsius e
    // decimi di punto percentuale di umidita relativa.
    struct AmbientReading
    {
        std::int16_t temperature_dc{0};
        std::int16_t humidity_dpct{0};
    };

    enum class AmbientReadStatus : std::uint8_t
    {
        // Lettura valida: `out` e stato riempito.
        Ok,

        // completeRead chiamata prima che l'impulso di avvio sia durato
        // abbastanza: non e un fallimento del sensore e non va contato come
        // tale. La lettura in corso resta aperta.
        NotReady,

        // Nessuna risposta, temporizzazione fuori limite, checksum errato o
        // dati incoerenti. La lettura e chiusa e la linea rilasciata.
        Failed,
    };

    class IAmbientSensor
    {
    public:
        virtual ~IAmbientSensor() = default;

        // Porta la linea bassa e ritorna. false se il sensore non e utilizzabile
        // (linea non configurata, base dei tempi assente): nessuna lettura
        // parte e la linea resta rilasciata.
        [[nodiscard]]
        virtual bool beginRead() noexcept = 0;

        // Chiude la lettura aperta da beginRead. Senza una lettura aperta
        // ritorna Failed.
        [[nodiscard]]
        virtual AmbientReadStatus completeRead(AmbientReading& out) noexcept = 0;
    };
}
