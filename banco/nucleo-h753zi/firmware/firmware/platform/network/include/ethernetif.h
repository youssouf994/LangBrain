/**
  ******************************************************************************
  * @file    LwIP/LwIP_HTTP_Server_Netconn_RTOS/Inc/ethernetif.h
  * @author  MCD Application Team
  * @brief   Header for ethernetif.c module
  *
  * Adattato per CABIN-TWIN-POC dall'esempio ST LwIP_HTTP_Server_Netconn_RTOS
  * (NUCLEO-H743ZI, STM32Cube FW_H7 V1.13.0): aggiunti ethernetif_is_ready e
  * le guardie per l'inclusione da C++.
  ******************************************************************************
  * @attention
  *
  * Copyright (c) 2017 STMicroelectronics.
  * All rights reserved.
  *
  * This software is licensed under terms that can be found in the LICENSE file
  * in the root directory of this software component.
  * If no LICENSE file comes with this software, it is provided AS-IS.
  *
  ******************************************************************************
  */

#ifndef __ETHERNETIF_H__
#define __ETHERNETIF_H__

#include "lwip/err.h"
#include "lwip/netif.h"
#include "cmsis_os2.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Funzione di inizializzazione da passare a netif_add. */
err_t ethernetif_init(struct netif *netif);

/* 1 quando MAC, thread di ricezione e PHY sono pronti. Va controllata prima
   di avviare ethernet_link_thread, che interroga il PHY. */
int ethernetif_is_ready(void);

/* Ciclo che sorveglia il cavo e alza o abbassa la netif. Non ritorna. */
void ethernet_link_thread( void * argument );

/* Un passo della sorveglianza del cavo (chiamato ogni 100 ms): ritorna 1 se
   il collegamento e attivo. Riavvio del collegamento (R-16): abbassa
   l'interfaccia, il passo successivo la rialza con il MAC ripartito. */
int ethernetif_poll_link(struct netif *netif);
void ethernetif_force_link_down(struct netif *netif);

#ifdef __cplusplus
}
#endif

#endif
