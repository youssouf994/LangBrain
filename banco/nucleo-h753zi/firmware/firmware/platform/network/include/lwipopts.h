#ifndef LANGBRAIN_LWIPOPTS_H
#define LANGBRAIN_LWIPOPTS_H

/*
 * Configurazione di lwIP per langbrain-node: IPv4 su Ethernet, indirizzo da
 * DHCP con un indirizzo statico di riserva, TCP in chiaro (server HTTP con
 * le netconn), stack eseguito in un thread FreeRTOS.
 *
 * Derivata da cabinPoc togliendo TLS (altcp + mbedTLS), MQTT e SNTP. I
 * valori tarati sul banco con cabinPoc (TCP_MSS, TCP_WND, MEM_SIZE, pool
 * dei pbuf e dei segmenti) sono rimasti invariati, anche dove il motivo
 * originale (il record TLS) non c'e piu.
 */

/* ---------- Sistema operativo ---------- */

/* lwIP gira nel proprio thread e viene usato tramite callback. */
#define NO_SYS                          0
#define SYS_LIGHTWEIGHT_PROT            1
#define LWIP_TCPIP_CORE_LOCKING         1

/* Netconn per il server HTTP (HttpServer, un task e una connessione alla
 * volta); niente socket BSD. */
#define LWIP_NETCONN                    1
#define LWIP_SOCKET                     0

/* netconn_recv con timeout: il server chiude una richiesta che non arriva
 * intera entro 3 s. */
#define LWIP_SO_RCVTIMEO                1

/* Code dei netconn (sys_mbox, code CMSIS dall'heap di FreeRTOS): i
 * pacchetti ricevuti di una connessione e le connessioni in attesa di
 * accept. Con 0, il valore di lwIP, la coda non si puo creare. */
#define DEFAULT_TCP_RECVMBOX_SIZE       8
#define DEFAULT_ACCEPTMBOX_SIZE         2

/* Una sola connessione in attesa oltre a quella servita. */
#define TCP_LISTEN_BACKLOG              1

/* Il netconn in ascolto, quello servito e uno appena accettato. */
#define MEMP_NUM_NETCONN                3

/* Serve al thread che sorveglia il cavo per alzare e abbassare la netif. */
#define LWIP_NETIF_API                  1

/*
 * Thread di lwIP a priorita sotto il normale. Lo stack da 8 KiB era
 * dimensionato per l'handshake mbedTLS: senza TLS e abbondante, lasciato
 * com'era (si puo ridurre dopo averlo misurato).
 */
#define TCPIP_THREAD_NAME               "tcpip"
#define TCPIP_THREAD_STACKSIZE          8192
#define TCPIP_THREAD_PRIO               osPriorityBelowNormal
#define TCPIP_MBOX_SIZE                 8
#define DEFAULT_THREAD_STACKSIZE        1024

/* ---------- Memoria ---------- */

#define MEM_ALIGNMENT                   4
#define MEM_SIZE                        (64 * 1024)

/*
 * Il MAC Ethernet legge e scrive i pacchetti tramite DMA e non puo
 * accedere alla DTCM, dove il linker mette le variabili ordinarie.
 * Tutta la memoria statica di lwIP (heap e pool) viene quindi collocata
 * nella sezione .lwip_memory, che il linker script assegna alla RAM D2.
 *
 * L'#undef serve nei file che includono arch.h prima di questo header:
 * li arch.h ha gia definito la versione predefinita.
 */
#undef LWIP_DECLARE_MEMORY_ALIGNED
#define LWIP_DECLARE_MEMORY_ALIGNED(variable_name, size) \
    u8_t variable_name[LWIP_MEM_ALIGN_BUFFER(size)] \
        __attribute__((section(".lwip_memory"), aligned(32)))

/* La ricezione usa un pool dedicato definito in ethernetif.c. */
#define LWIP_SUPPORT_CUSTOM_PBUF        1
#define PBUF_POOL_SIZE                  12
#define PBUF_POOL_BUFSIZE               1536

#define MEMP_NUM_TCP_PCB                4
#define MEMP_NUM_TCP_PCB_LISTEN         1
#define MEMP_NUM_TCP_SEG                32
#define MEMP_NUM_UDP_PCB                2

/* Timer: LWIP_NUM_SYS_TIMEOUT_INTERNAL conta gia quelli di DHCP e ACD;
 * il margine di 8 (in cabinPoc per SNTP e MQTT) resta per l'applicazione. */
#define MEMP_NUM_SYS_TIMEOUT            (LWIP_NUM_SYS_TIMEOUT_INTERNAL + 8)

/* ---------- Protocolli ---------- */

#define LWIP_IPV4                       1
#define LWIP_IPV6                       0
#define LWIP_ARP                        1
#define LWIP_ETHERNET                   1

/* Risposta al ping. */
#define LWIP_ICMP                       1

/* Indirizzo dal DHCP; se non arriva entro il tempo fissato in app.cpp,
 * EthernetNetwork ferma il DHCP e applica l'indirizzo statico di riserva.
 * Con il DHCP lwIP 2.2 attiva anche l'ACD (controllo ARP dell'indirizzo
 * offerto, acd.c). */
#define LWIP_DHCP                       1
#define LWIP_DNS                        0
#define LWIP_RAW                        0
#define LWIP_IGMP                       0

/* UDP serve al DHCP. */
#define LWIP_UDP                        1

#define LWIP_TCP                        1
#define TCP_TTL                         255
#define TCP_MSS                         (1500 - 40)
#define TCP_SND_BUF                     (4 * TCP_MSS)
#define TCP_SND_QUEUELEN                (4 * (TCP_SND_BUF / TCP_MSS))
/* Valore tarato in cabinPoc (W-92) per contenere un record TLS intero:
 * 6 x MSS = 8760 byte, dentro il pool dei pbuf. Lasciato invariato. */
#define TCP_WND                         (6 * TCP_MSS)

#define LWIP_NETIF_LINK_CALLBACK        1
#define LWIP_STATS                      0

/* Niente altcp: senza TLS non serve lo strato di astrazione sopra TCP. */
#define LWIP_ALTCP                      0

/* ---------- Checksum ---------- */

/*
 * Il MAC dell'STM32H7 calcola e verifica in hardware i checksum IP, TCP e
 * UDP. Resta software soltanto la generazione del checksum ICMP.
 */
#define CHECKSUM_GEN_IP                 0
#define CHECKSUM_GEN_UDP                0
#define CHECKSUM_GEN_TCP                0
#define CHECKSUM_CHECK_IP               0
#define CHECKSUM_CHECK_UDP              0
#define CHECKSUM_CHECK_TCP              0
#define CHECKSUM_GEN_ICMP               1
#define CHECKSUM_CHECK_ICMP             0

#endif /* LANGBRAIN_LWIPOPTS_H */
