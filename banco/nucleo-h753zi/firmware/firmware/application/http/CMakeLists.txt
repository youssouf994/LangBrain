# API HTTP verso LangBrain: parsing della richiesta, token, JSON del comando
# del servo e scelta dello stato HTTP. Logica pura, nessuna dipendenza da
# HAL, RTOS o lwIP: si compila anche nei test host.
add_library(application_http STATIC
    src/HttpApi.cpp
)

target_include_directories(application_http
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_link_libraries(application_http
    PUBLIC
        application_commands
)
