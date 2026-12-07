/* Linker symbols the firmware expects from its linker script. */
#include <stdint.h>
uint8_t __effect_state_start__[0x300000] __attribute__((aligned(32)));
__asm__(".globl __effect_state_end__\n.set __effect_state_end__, __effect_state_start__ + 0x300000\n");
