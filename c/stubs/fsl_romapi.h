/* Sim stub of the RT1052 ROM FlexSPI NOR API. board/flash_storage.c (the real firmware file) runs on top of it;
 * sim_flash.c implements these on a memory-mapped 8 MB image placed at the XIP address 0x60000000. */
#ifndef SIM_FSL_ROMAPI_H
#define SIM_FSL_ROMAPI_H
#include "fsl_common.h"
#define FLEXSPI_CFG_BLK_TAG 0x42464346u

typedef struct
{
    uint32_t tag;
    uint8_t reserved[0x40 - 4];
    uint8_t busyOffset;
    uint8_t busyBitPolarity;
    uint8_t reserved2[448 - 0x42];
} flexspi_mem_config_t;

typedef struct
{
    flexspi_mem_config_t memConfig;
    uint32_t pageSize;
    uint32_t sectorSize;
    uint8_t reserved[512 - 448 - 8];
} flexspi_nor_config_t;

status_t ROM_FLEXSPI_NorFlash_Init(uint32_t instance, flexspi_nor_config_t *config);
status_t ROM_FLEXSPI_NorFlash_ProgramPage(uint32_t instance, flexspi_nor_config_t *config, uint32_t dstAddr, const uint32_t *src);
status_t ROM_FLEXSPI_NorFlash_EraseSector(uint32_t instance, flexspi_nor_config_t *config, uint32_t address);
void ROM_FLEXSPI_NorFlash_ClearCache(uint32_t instance);
static inline void SCB_InvalidateDCache_by_Addr(void *addr, int32_t size) { (void)addr; (void)size; }
#endif
