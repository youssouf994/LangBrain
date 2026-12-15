# Test host: un eseguibile per file, registrato in CTest.
#
# add_unit_test(<target> <sorgente> <nome CTest> <librerie...>)
function(add_unit_test target_name source_file test_name)
    add_executable(${target_name})

    target_sources(${target_name}
        PRIVATE
            ${source_file}
    )

    target_link_libraries(${target_name}
        PRIVATE
            ${ARGN}
    )

    if(MSVC)
        target_compile_options(${target_name} PRIVATE /W4 /permissive-)
    else()
        target_compile_options(${target_name} PRIVATE -Wall -Wextra)
    endif()

    add_test(
        NAME ${test_name}
        COMMAND ${target_name}
    )
endfunction()

# Esempio: decodifica del frame DHT11.
add_unit_test(
    dht11_frame_example_tests
    unit/Dht11FrameExampleTests.cpp
    dht11_frame_example
    device_dht11
)

# API HTTP verso LangBrain: parsing, token, JSON, ripetizioni, limiti.
add_unit_test(
    http_api_tests
    unit/HttpApiTests.cpp
    http_api
    application_http
)
