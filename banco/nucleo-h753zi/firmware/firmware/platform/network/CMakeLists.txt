# Rete del nodo: stack lwIP (IPv4, TCP, UDP, DHCP), interfaccia Ethernet
# dell'STM32H7 con il PHY LAN8742. Dipende da HAL e FreeRTOS, quindi entra
# soltanto nella build del firmware.

set(LWIP_DIR ${CMAKE_SOURCE_DIR}/Middlewares/Third_Party/LwIP)
set(LAN8742_DIR ${CMAKE_SOURCE_DIR}/Drivers/BSP/Components/lan8742)

# ---------------------------------------------------------
# lwIP 2.2.1, copiato da STM32Cube FW_H7 V1.13.0 (via cabinPoc).
#
# Elenco esplicito: IPv4, ARP, ICMP, UDP, TCP, DHCP e ACD (il controllo ARP
# dell'indirizzo offerto dal DHCP). Niente altcp, MQTT, SNTP o client HTTP.
# Netconn (api_lib, api_msg, netbuf) per il server HTTP; niente socket.
# ---------------------------------------------------------
add_library(lwip_stack STATIC
    ${LWIP_DIR}/src/core/def.c
    ${LWIP_DIR}/src/core/inet_chksum.c
    ${LWIP_DIR}/src/core/init.c
    ${LWIP_DIR}/src/core/ip.c
    ${LWIP_DIR}/src/core/mem.c
    ${LWIP_DIR}/src/core/memp.c
    ${LWIP_DIR}/src/core/netif.c
    ${LWIP_DIR}/src/core/pbuf.c
    ${LWIP_DIR}/src/core/stats.c
    ${LWIP_DIR}/src/core/sys.c
    ${LWIP_DIR}/src/core/tcp.c
    ${LWIP_DIR}/src/core/tcp_in.c
    ${LWIP_DIR}/src/core/tcp_out.c
    ${LWIP_DIR}/src/core/udp.c
    ${LWIP_DIR}/src/core/timeouts.c
    ${LWIP_DIR}/src/core/ipv4/acd.c
    ${LWIP_DIR}/src/core/ipv4/dhcp.c
    ${LWIP_DIR}/src/core/ipv4/etharp.c
    ${LWIP_DIR}/src/core/ipv4/icmp.c
    ${LWIP_DIR}/src/core/ipv4/ip4.c
    ${LWIP_DIR}/src/core/ipv4/ip4_addr.c
    ${LWIP_DIR}/src/core/ipv4/ip4_frag.c
    ${LWIP_DIR}/src/api/api_lib.c
    ${LWIP_DIR}/src/api/api_msg.c
    ${LWIP_DIR}/src/api/err.c
    ${LWIP_DIR}/src/api/netbuf.c
    ${LWIP_DIR}/src/api/netifapi.c
    ${LWIP_DIR}/src/api/tcpip.c
    ${LWIP_DIR}/src/netif/ethernet.c
    ${LWIP_DIR}/system/OS/sys_arch.c
)

# lwipopts.h sta nella cartella include di questo modulo.
target_include_directories(lwip_stack
    PUBLIC
        ${LWIP_DIR}/src/include
        ${LWIP_DIR}/system
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

# sys_arch.c usa CMSIS-RTOS2 e FreeRTOS, i cui percorsi arrivano da CubeMX.
target_link_libraries(lwip_stack
    PUBLIC
        stm32cubemx
)

# Codice di terze parti: non partecipa al controllo dei warning del progetto.
target_compile_options(lwip_stack PRIVATE -w)

# ---------------------------------------------------------
# Interfaccia Ethernet, thread di rete (DHCP con riserva statica) e server
# HTTP (task con le netconn; la logica sta in application_http).
# ---------------------------------------------------------
add_library(platform_network STATIC
    src/ethernetif.c
    src/EthernetNetwork.cpp
    src/HttpServer.cpp
    ${LAN8742_DIR}/lan8742.c
)

target_include_directories(platform_network
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
    PRIVATE
        ${LAN8742_DIR}
)

target_link_libraries(platform_network
    PUBLIC
        lwip_stack
        application_http
        stm32cubemx
)
