/* Flash: an 8 MB image mapped at 0x60000000 (the firmware reads some regions through that absolute address), and the
 * ROM FlexSPI API that board/flash_storage.c calls. NOR rules: erase sets 0xFF, program can only clear bits.
 * A flash write stalls the CPU on the real pedal; the stall is charged to virtual time here. */
#include "sim.h"
#include "fsl_romapi.h"
#include <stdio.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#define FLASH_SIZE 0x00800000u
#define XIP_BASE ((uintptr_t)0x60000000u)

static uint8_t *s_flash;
static uint32_t s_erases, s_programs;

/* The firmware's own initial flexspi config, shaped like the real one (same tag, page and sector size). */
const uint32_t g_gp100_flexspi_config[128] = {
    [0] = FLEXSPI_CFG_BLK_TAG,
    [448 / 4] = 256u,
    [452 / 4] = 4096u,
};

static int sim_sdram_load(void);
int sim_flash_open(const char *path)
{
#ifdef _WIN32
    HANDLE f = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return -1;
    HANDLE m = CreateFileMappingA(f, NULL, PAGE_READWRITE, 0, FLASH_SIZE, NULL);
    if (!m) return -1;
    s_flash = MapViewOfFileEx(m, FILE_MAP_ALL_ACCESS, 0, 0, FLASH_SIZE, (LPVOID)XIP_BASE);
    if (!s_flash) s_flash = MapViewOfFile(m, FILE_MAP_ALL_ACCESS, 0, 0, FLASH_SIZE);
#else
    int fd = open(path, O_RDWR);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || (uint64_t)st.st_size != FLASH_SIZE) { close(fd); return -2; }
    void *p = mmap((void *)XIP_BASE, FLASH_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED_NOREPLACE, fd, 0);
    close(fd);
    s_flash = p == MAP_FAILED ? NULL : p;
#endif
    if (!s_flash) return -3;
    if ((uintptr_t)s_flash != XIP_BASE) { fprintf(stderr, "sim: flash not at 0x60000000\n"); return -4; }
    return sim_sdram_load();
}

/* SDRAM at 0x80000000 (32 MB). Valeton's bootloader copies the slot's SDRAM image (factory effect tables, amp data)
 * there before the firmware starts; the firmware reads it through absolute addresses (effect_package.c). Same here. */
#define SDRAM_BASE ((uintptr_t)0x80000000u)
#define SDRAM_SIZE 0x02000000u
static int sim_sdram_load(void)
{
    void *p;
#ifdef _WIN32
    p = VirtualAlloc((LPVOID)SDRAM_BASE, SDRAM_SIZE, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
#else
    p = mmap((void *)SDRAM_BASE, SDRAM_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (p == MAP_FAILED) p = NULL;
#endif
    if (!p || (uintptr_t)p != SDRAM_BASE) { fprintf(stderr, "sim: SDRAM not at 0x80000000\n"); return -5; }
    const uint32_t *h = (const uint32_t *)(s_flash + 0x80000);        /* slot B header: itcm src/len, sdram src/len */
    if (h[4] == 0x55555555u && h[5] == 0xAAAAAAAAu && h[6] == 0xA5A5A5A5u && h[2] && h[3] && h[2] + h[3] <= FLASH_SIZE && h[3] <= SDRAM_SIZE)
        memcpy(p, s_flash + h[2], h[3]);
    return 0;
}

const uint8_t *sim_flash_base(void) { return s_flash; }
uint32_t sim_flash_erase_count(void) { return s_erases; }
uint32_t sim_flash_program_count(void) { return s_programs; }

/* Typical W25Q64 timings: sector erase 45 ms, page program 0.7 ms (interrupts are masked meanwhile on the pedal,
 * so these are CPU-visible stalls). Charged in cycles at 600 MHz. */
#define ERASE_CYCLES (45u * 600000u)
#define PROGRAM_CYCLES (700u * 600u)

status_t ROM_FLEXSPI_NorFlash_Init(uint32_t instance, flexspi_nor_config_t *config)
{
    (void)instance; (void)config;
    return s_flash ? kStatus_Success : kStatus_Fail;
}

status_t ROM_FLEXSPI_NorFlash_EraseSector(uint32_t instance, flexspi_nor_config_t *config, uint32_t address)
{
    (void)instance; (void)config;
    if (!s_flash || address >= FLASH_SIZE || (address & 0xFFFu)) return kStatus_InvalidArgument;
    memset(s_flash + address, 0xFF, 4096u);
    ++s_erases;
    sim_advance(ERASE_CYCLES);        /* the firmware has masked interrupts: time passes, the ISRs wait */
    return kStatus_Success;
}

status_t ROM_FLEXSPI_NorFlash_ProgramPage(uint32_t instance, flexspi_nor_config_t *config, uint32_t dstAddr, const uint32_t *src)
{
    (void)instance; (void)config;
    if (!s_flash || dstAddr >= FLASH_SIZE || (dstAddr & 0xFFu)) return kStatus_InvalidArgument;
    const uint8_t *s = (const uint8_t *)src;
    for (unsigned i = 0; i < 256u; ++i) s_flash[dstAddr + i] &= s[i];
    ++s_programs;
    sim_advance(PROGRAM_CYCLES);
    return kStatus_Success;
}

void ROM_FLEXSPI_NorFlash_ClearCache(uint32_t instance) { (void)instance; }
