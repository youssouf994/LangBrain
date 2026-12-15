#pragma once

#ifdef __cplusplus
extern "C"
{
#endif

/* Dal task di default (main.c), a scheduler avviato: avvia la rete e il
   task del LED. Va chiamata una sola volta. */
void app_init(void);

#ifdef __cplusplus
}
#endif
