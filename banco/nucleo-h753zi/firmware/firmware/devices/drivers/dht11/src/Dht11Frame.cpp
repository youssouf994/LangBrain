#include "Dht11Frame.hpp"

namespace app::devices::dht11
{
    namespace
    {
        constexpr std::uint8_t kMaxDecimalDigit{9U};
    }

    DecodeResult decodeBytes(const std::uint8_t (&bytes)[kByteCount], DecodedFrame& out) noexcept
    {
        const std::uint8_t sum{
            static_cast<std::uint8_t>(bytes[0] + bytes[1] + bytes[2] + bytes[3])
        };

        if (sum != bytes[4])
        {
            return DecodeResult::ChecksumError;
        }

        if ((bytes[1] > kMaxDecimalDigit) || (bytes[3] > kMaxDecimalDigit))
        {
            return DecodeResult::InvalidData;
        }

        // Al piu 255 * 10 + 9: sta nei 16 bit.
        out.humidity_dpct = static_cast<std::int16_t>((bytes[0] * 10) + bytes[1]);
        out.temperature_dc = static_cast<std::int16_t>((bytes[2] * 10) + bytes[3]);
        return DecodeResult::Ok;
    }

    DecodeResult decode(const std::uint16_t* const high_pulse_us, const std::size_t count, DecodedFrame& out) noexcept
    {
        if ((high_pulse_us == nullptr) || (count != kBitCount))
        {
            return DecodeResult::InvalidData;
        }

        std::uint8_t bytes[kByteCount]{};

        for (std::size_t bit{0U}; bit < kBitCount; ++bit)
        {
            if (high_pulse_us[bit] > kBitThresholdUs)
            {
                bytes[bit / 8U] = static_cast<std::uint8_t>(bytes[bit / 8U] | (0x80U >> (bit % 8U)));
            }
        }

        return decodeBytes(bytes, out);
    }
}
