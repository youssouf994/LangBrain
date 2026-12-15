cmake_minimum_required(VERSION 3.22)

# ---------------------------------------------------------
# Language standards
# ---------------------------------------------------------

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS ON)

# ---------------------------------------------------------
# Build type
# ---------------------------------------------------------

if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE "Debug")
endif()

# ---------------------------------------------------------
# Host unit tests
# ---------------------------------------------------------

# Quando questa opzione e attiva, CMake configura solamente i moduli
# portabili (senza HAL, CMSIS, FreeRTOS o lwIP) e i test eseguibili sul PC.
option(
    LANGBRAIN_BUILD_HOST_TESTS
    "Compila i moduli portabili e i test per il computer host"
    OFF
)

if(LANGBRAIN_BUILD_HOST_TESTS)
    project(langbrainHostTests LANGUAGES CXX)

    message("Configuring langbrain-node host tests")

    enable_testing()

    add_subdirectory(firmware/ports)
    add_subdirectory(firmware/devices/drivers/dht11)
    add_subdirectory(firmware/application/commands)
    add_subdirectory(firmware/application/http)

    add_subdirectory(tests)

    # Le parti STM32 sottostanti non devono essere elaborate.
    return()
endif()

# ---------------------------------------------------------
# Firmware
# ---------------------------------------------------------

project(langbrainNode LANGUAGES C CXX ASM)

message("Build type: ${CMAKE_BUILD_TYPE}")

set(CMAKE_EXPORT_COMPILE_COMMANDS TRUE)

# L'eseguibile deve esistere prima di cmake/stm32cubemx, che gli aggiunge
# sorgenti e librerie con target_sources() e target_link_libraries().
add_executable(${CMAKE_PROJECT_NAME})

add_subdirectory(cmake/stm32cubemx)

# ---------------------------------------------------------
# Firmware modules
# ---------------------------------------------------------

add_subdirectory(firmware/ports)
add_subdirectory(firmware/devices/drivers/dht11)
add_subdirectory(firmware/application/commands)
add_subdirectory(firmware/application/http)
add_subdirectory(firmware/platform/stm32)
add_subdirectory(firmware/platform/network)

# ---------------------------------------------------------
# User application sources
# ---------------------------------------------------------

target_sources(${CMAKE_PROJECT_NAME}
    PRIVATE
        Core/Src/app.cpp
)

# ---------------------------------------------------------
# Token del server HTTP (Authorization: Bearer <token>)
#
# Si sceglie alla configurazione:
#   cmake --preset Release -DLANGBRAIN_TOKEN=<token>
# Il valore di default e solo per le prove a banco: chiunque legga questo
# file lo conosce. Il token finisce nel firmware e in CMakeCache.txt.
# ---------------------------------------------------------

set(LANGBRAIN_TOKEN_DEFAULT "langbrain-banco-PROVA-non-segreto")
set(LANGBRAIN_TOKEN "${LANGBRAIN_TOKEN_DEFAULT}" CACHE STRING "Token Bearer del server HTTP del nodo")

# Caratteri di un token Bearer (RFC 6750, b64token): niente spazi,
# virgolette o barre rovesciate, che romperebbero anche la definizione.
if(NOT LANGBRAIN_TOKEN MATCHES "^[A-Za-z0-9._~+/=-]+$")
    message(FATAL_ERROR "LANGBRAIN_TOKEN vuoto o con caratteri non ammessi (A-Z a-z 0-9 . _ ~ + / = -)")
endif()

if(LANGBRAIN_TOKEN STREQUAL LANGBRAIN_TOKEN_DEFAULT)
    message(WARNING "LANGBRAIN_TOKEN e il valore di prova: impostalo con -DLANGBRAIN_TOKEN=<token> fuori dal banco")
endif()

# Solo app.cpp lo usa: non entra negli altri file compilati.
set_property(SOURCE Core/Src/app.cpp APPEND PROPERTY COMPILE_DEFINITIONS "LANGBRAIN_TOKEN=\"${LANGBRAIN_TOKEN}\"")

# ---------------------------------------------------------
# C++ embedded options
# ---------------------------------------------------------

target_compile_options(${CMAKE_PROJECT_NAME}
    PRIVATE
        $<$<COMPILE_LANGUAGE:CXX>:-fno-exceptions>
        $<$<COMPILE_LANGUAGE:CXX>:-fno-rtti>
)

# Remove wrong libob.a dependency when using C++
list(REMOVE_ITEM CMAKE_C_IMPLICIT_LINK_LIBRARIES ob)

# ---------------------------------------------------------
# Firmware libraries
# ---------------------------------------------------------

target_link_libraries(${CMAKE_PROJECT_NAME}
        platform_network
        platform_stm32
        device_dht11
        application_commands
)
