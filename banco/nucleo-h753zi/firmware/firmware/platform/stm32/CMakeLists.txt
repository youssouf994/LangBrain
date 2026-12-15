# Adattatori STM32 dei due apparati di prova: campionatore a filo singolo
# del DHT11 (DWT, GPIO) e servo PWM dell'interruttore simulato (TIM4 CH4 su
# PD15, di CubeMX). Dipendono dalla HAL: entrano solo nella build del
# firmware.
#
# Stm32GpioBreakerActuator (uscita GPIO dell'interruttore simulato) e fuori
# dal build: PD15 ora e l'uscita PWM di TIM4. I sorgenti restano su disco.
add_library(platform_stm32 STATIC
    src/Stm32SingleWireSampler.cpp
    src/Stm32PwmServoActuator.cpp
)

target_include_directories(platform_stm32
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_link_libraries(platform_stm32
    PUBLIC
        firmware_ports
        stm32cubemx
)
