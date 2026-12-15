#include "Dht11Driver.hpp"

namespace app::devices::dht11
{
    Dht11Driver::Dht11Driver(ports::ISingleWireSampler& sampler, Dht11Stats* const stats) noexcept
        : sampler_{sampler},
          stats_{stats}
    {
    }

    void Dht11Driver::count(volatile std::uint32_t Dht11Stats::*const counter) const noexcept
    {
        if ((stats_ != nullptr) && ((stats_->*counter) != 0xFFFFFFFFU))
        {
            stats_->*counter = (stats_->*counter) + 1U;
        }
    }

    bool Dht11Driver::beginRead() noexcept
    {
        return sampler_.beginRead();
    }

    ports::AmbientReadStatus Dht11Driver::completeRead(ports::AmbientReading& out) noexcept
    {
        switch (sampler_.completeRead(durations_))
        {
            case ports::SingleWireReadStatus::Ok:
                break;

            case ports::SingleWireReadStatus::NotReady:
                return ports::AmbientReadStatus::NotReady;

            case ports::SingleWireReadStatus::Failed:
                count(&Dht11Stats::sampler_failed_count);
                return ports::AmbientReadStatus::Failed;
        }

        DecodedFrame frame{};

        switch (decode(durations_.data(), durations_.size(), frame))
        {
            case DecodeResult::Ok:
                out.temperature_dc = frame.temperature_dc;
                out.humidity_dpct = frame.humidity_dpct;
                count(&Dht11Stats::ok_count);
                return ports::AmbientReadStatus::Ok;

            case DecodeResult::ChecksumError:
                count(&Dht11Stats::checksum_error_count);
                return ports::AmbientReadStatus::Failed;

            case DecodeResult::InvalidData:
                count(&Dht11Stats::invalid_data_count);
                return ports::AmbientReadStatus::Failed;
        }

        return ports::AmbientReadStatus::Failed;
    }
}
