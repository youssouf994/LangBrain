// Test d'esempio dell'ossatura dei test host: decodifica di un frame DHT11.
// Ogni test e un eseguibile che ritorna 0 se tutti i controlli passano.

#include "Dht11Frame.hpp"

#include <cstdint>
#include <cstdio>

namespace
{
    int g_failures{0};

    void check(const bool condition, const char* const what)
    {
        if (!condition)
        {
            std::printf("FALLITO: %s\n", what);
            ++g_failures;
        }
    }
}

int main()
{
    using namespace app::devices::dht11;

    // 45,0 %RH e 23,4 gradi: 45 + 0 + 23 + 4 = 72.
    {
        const std::uint8_t bytes[kByteCount]{45U, 0U, 23U, 4U, 72U};
        DecodedFrame frame{};
        check(decodeBytes(bytes, frame) == DecodeResult::Ok, "frame valido");
        check(frame.humidity_dpct == 450, "umidita in decimi");
        check(frame.temperature_dc == 234, "temperatura in decimi");
    }

    // Checksum sbagliato.
    {
        const std::uint8_t bytes[kByteCount]{45U, 0U, 23U, 4U, 73U};
        DecodedFrame frame{};
        check(decodeBytes(bytes, frame) == DecodeResult::ChecksumError, "checksum sbagliato");
    }

    // Dalle durate degli impulsi: tutti zero (27 us) danno il frame nullo,
    // che ha checksum giusto.
    {
        std::uint16_t pulses[kBitCount]{};
        for (auto& pulse : pulses)
        {
            pulse = 27U;
        }
        DecodedFrame frame{};
        check(decode(pulses, kBitCount, frame) == DecodeResult::Ok, "frame nullo");
        check(decode(pulses, kBitCount - 1U, frame) == DecodeResult::InvalidData, "lunghezza sbagliata");
    }

    if (g_failures == 0)
    {
        std::printf("dht11_frame_example: OK\n");
    }
    return (g_failures == 0) ? 0 : 1;
}
