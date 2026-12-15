# Sensore ambiente DHT11 (livello 5): decodifica pura del frame a 40 bit e
# driver sopra la porta del campionatore. Provvisorio, sensore di prova da
# banco. Nessuna dipendenza da HAL o RTOS.
add_library(device_dht11 STATIC)

target_sources(device_dht11
    PRIVATE
        src/Dht11Frame.cpp
        src/Dht11Driver.cpp
)

target_include_directories(device_dht11
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_link_libraries(device_dht11
    PUBLIC
        firmware_ports
)
