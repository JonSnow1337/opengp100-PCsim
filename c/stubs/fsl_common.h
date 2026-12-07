/* Sim stub of the NXP SDK umbrella header: just the types and intrinsics the firmware's application layer uses. */
#ifndef SIM_FSL_COMMON_H
#define SIM_FSL_COMMON_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef int32_t status_t;
enum { kStatus_Success = 0, kStatus_Fail = 1, kStatus_InvalidArgument = 4, kStatus_Timeout = 7 };

/* Interrupt masking: the sim core is single threaded, so these only record the nesting. */
extern uint32_t sim_irq_disabled;
uint32_t DisableGlobalIRQ(void);
void EnableGlobalIRQ(uint32_t m);
static inline void __disable_irq(void) { sim_irq_disabled = 1u; }
static inline void __enable_irq(void) { sim_irq_disabled = 0u; }
static inline void __DMB(void) {}
static inline void __DSB(void) {}
static inline void __ISB(void) {}
static inline void __NOP(void) {}
void sim_wfi(void);
static inline void __WFI(void) { sim_wfi(); }
void sim_system_reset(void);
static inline void NVIC_SystemReset(void) { sim_system_reset(); }

/* Cycle counter: virtual pedal clock of the sim. */
typedef struct { volatile uint32_t CYCCNT; } sim_dwt_t;
extern sim_dwt_t sim_dwt;
#define DWT (&sim_dwt)

typedef struct { volatile uint32_t TYPE, RNR, RASR; } sim_mpu_t;
extern sim_mpu_t sim_mpu;
#define MPU (&sim_mpu)
#define MPU_TYPE_DREGION_Pos 8u
#define MPU_TYPE_DREGION_Msk (0xFFu << MPU_TYPE_DREGION_Pos)

typedef struct { volatile uint32_t DR; } sim_gpio_t;
extern sim_gpio_t sim_gpio1, sim_gpio3;
#define GPIO1 (&sim_gpio1)
#define GPIO3 (&sim_gpio3)

#define SysTick_IRQn 15
#endif
