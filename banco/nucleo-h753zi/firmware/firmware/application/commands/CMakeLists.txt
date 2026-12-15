# Logica di comando dell'attuatore a due stati (dev2): sequenza apri/chiudi
# con verifica a tempo. Logica pura, nessuna dipendenza da HAL o RTOS: si
# compila anche nei test host.
add_library(application_commands STATIC
    src/BreakerActuatorSequencer.cpp
)

target_include_directories(application_commands
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_link_libraries(application_commands
    PUBLIC
        firmware_ports
)
