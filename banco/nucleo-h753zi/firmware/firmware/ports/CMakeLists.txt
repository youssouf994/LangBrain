# Porte (interfacce) fra la logica pura e la piattaforma: solo header.
add_library(firmware_ports INTERFACE)

target_include_directories(firmware_ports
    INTERFACE
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)
