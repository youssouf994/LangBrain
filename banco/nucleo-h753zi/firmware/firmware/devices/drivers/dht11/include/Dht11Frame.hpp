#pragma once

// Decodifica del frame del DHT11 (livello 5, logica pura).
//
// Il DHT11 risponde con 40 bit su un filo solo. Ogni bit e un impulso basso
// di circa 50 us seguito da un impulso alto: circa 27 us vale 0, circa 70 us
// vale 1. L'adattatore della piattaforma misura le 40 durate degli impulsi
// alti (in microsecondi, interi) e le passa qui; questo modulo non tocca
// l'hardware.
//
// I 5 byte sono, nell'ordine: umidita intera, umidita decimale, temperatura
// intera, temperatura decimale, checksum (somma dei primi quattro, a 8 bit).
// I bit arrivano dal piu significativo. Valori interi, nessuna virgola
// mobile: il risultato e in decimi di grado e decimi di punto percentuale.
//
// Provvisorio: sensore di prova da banco (decisioni DHT11 del 12 ottobre).

#include <cstddef>
#include <cstdint>

namespace app::devices::dht11
{
    inline constexpr std::size_t kBitCount{40U};
    inline constexpr std::size_t kByteCount{5U};

    // Oltre questa durata (strettamente) l'impulso alto vale 1. 26-28 us e 0,
    // 70 us e 1: la soglia sta nel mezzo.
    inline constexpr std::uint16_t kBitThresholdUs{50U};

    enum class DecodeResult : std::uint8_t
    {
        Ok,

        // La somma dei primi quattro byte non coincide col quinto.
        ChecksumError,

        // Checksum giusto ma dati impossibili (byte decimale oltre 9), oppure
        // ingresso nullo o di lunghezza diversa da 40 bit.
        InvalidData,
    };

    struct DecodedFrame
    {
        // Decimi di grado Celsius. Il DHT11 non misura sotto zero.
        std::int16_t temperature_dc{0};

        // Decimi di punto percentuale di umidita relativa.
        std::int16_t humidity_dpct{0};
    };

    // Dai 5 byte del frame. Un byte decimale oltre 9 e un dato impossibile:
    // il DHT11 lo mette a zero.
    [[nodiscard]]
    DecodeResult decodeBytes(const std::uint8_t (&bytes)[kByteCount], DecodedFrame& out) noexcept;

    // Dalle durate degli impulsi alti, una per bit, in microsecondi. `count`
    // deve valere kBitCount. `out` non viene toccato se il risultato non e Ok.
    [[nodiscard]]
    DecodeResult decode(const std::uint16_t* high_pulse_us, std::size_t count, DecodedFrame& out) noexcept;
}
