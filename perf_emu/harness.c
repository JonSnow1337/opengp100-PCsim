/* Profiling harness: builds a chain from a job description in RAM and runs the REAL effect processors block by block.
 * Runs only in Unicorn (perf_emu/profile.py). It mirrors audio_binding.c: state in the effect-state pool, one processor per
 * block, same bind/prepare calls. The emulator hooks perf_mark() to count cycles per effect and block. */
#include "audio/effects/effect_processor.h"
#include "audio/effects/nam/nam.h"
#include "storage/patch_chain.h"
#include "audio/transport/audio_transport.h"
#include <string.h>

typedef struct { uint32_t family, algo; } perf_block_t;
typedef struct {
    uint32_t count;              /* blocks in the chain */
    perf_block_t block[8];
    uint32_t blocks_to_run;      /* audio blocks to process */
    uint32_t capture_addr;       /* NAM capture file in (emulated) flash, 0 = none */
    uint32_t capture_size;
    uint32_t status;             /* 0 = not run, 1 = done, >=100 = error code */
} perf_job_t;

perf_job_t perf_job;
extern uint8_t __effect_state_start__[];
static gp100_effect_processor_t s_proc[GP100_PATCH_MAX_BLOCKS] __attribute__((section(".sdram_bss"), aligned(32)));
static gp100_preset_record_t s_preset;
static gp100_effect_runtime_t s_runtime;
static float s_audio[GP100_AUDIO_BLOCK_SAMPLES];
static float s_gate[GP100_AUDIO_BLOCK_FRAMES];
const char perf_fcb[0x200] __attribute__((section(".boot_hdr.conf"), used)) = {0};

/* Emulator hooks (code addresses are looked up in the ELF): tag 0xB000|n = effect n start, 0xE000|n = end, 0xA000 = block start, 0xF000 = block end. */
void __attribute__((noinline)) perf_mark(uint32_t tag) { __asm volatile("" ::"r"(tag) : "memory"); }
void __attribute__((noinline)) perf_done(void) { __asm volatile("" ::: "memory"); }
void perf_run(void);
void Reset_Handler(void) { perf_run(); for (;;) {} }

static const uint8_t *capture_reader(uint8_t slot, size_t *size)
{
    (void)slot;
    if (perf_job.capture_addr == 0u) return NULL;
    *size = perf_job.capture_size;
    return (const uint8_t *)(uintptr_t)perf_job.capture_addr;
}

static bool asset_reader(void *ctx, uint32_t off, uint8_t *dst, size_t n)
{
    (void)ctx;
    memcpy(dst, (const void *)(uintptr_t)(0x60000000u + off), n);     /* XIP flash read */
    return true;
}

void perf_run(void)
{
    gp100_patch_init(&s_preset);
    for (uint32_t i = 0; i < perf_job.count; ++i)
    {
        gp100_patch_result_t r = gp100_patch_insert(&s_preset, i, (gp100_effect_family_t)perf_job.block[i].family, perf_job.block[i].algo);
        if (r != GP100_PATCH_OK && r != GP100_PATCH_CPU_LIMIT) { perf_job.status = 101u; return; }
    }
    uint32_t actions[GP100_EFFECT_FAMILY_COUNT];
    if (!gp100_effect_runtime_apply_preset(&s_runtime, &s_preset, actions)) { perf_job.status = 102u; return; }
    gp100_nam_set_user_capture_reader(capture_reader);
    size_t used = 0;
    for (size_t i = 0; i < GP100_PATCH_MAX_BLOCKS; ++i)
    {
        const gp100_effect_slot_state_t *slot = &s_runtime.slots[i];
        gp100_effect_processor_reset(&s_proc[i]);
        if (!slot->algorithm_loaded) continue;
        size_t bytes = gp100_patch_state_bytes(slot->family, slot->algorithm_index);
        if (!bytes || !gp100_effect_processor_bind(&s_proc[i], slot->family, __effect_state_start__ + used)) { perf_job.status = 103u; return; }
        memset(__effect_state_start__ + used, 0, bytes);
        used += bytes;
        gp100_effect_processor_set_asset_reader(&s_proc[i], asset_reader, NULL);
        gp100_effect_processor_set_gate_detector(&s_proc[i], s_gate, GP100_AUDIO_BLOCK_FRAMES);
        gp100_effect_processor_set_tempo_bpm(&s_proc[i], 120u);
        if (!gp100_effect_processor_prepare_slot(&s_proc[i], slot->family, slot)) { perf_job.status = 104u; return; }
    }
    uint32_t seed = 12345u;
    float lp = 0.0f;
    for (uint32_t b = 0; b < perf_job.blocks_to_run; ++b)
    {
        for (size_t i = 0; i < GP100_AUDIO_BLOCK_FRAMES; ++i)            /* low-passed noise: guitar-like level */
        {
            seed = seed * 1664525u + 1013904223u;
            float n = (float)(int32_t)seed * (1.0f / 2147483648.0f);
            lp += 0.15f * (n - lp);
            s_audio[2 * i] = s_audio[2 * i + 1] = 0.5f * lp;
            s_gate[i] = s_audio[2 * i];
        }
        perf_mark(0xA000u);
        for (size_t pos = 0; pos < gp100_patch_count(&s_preset); ++pos)
        {
            gp100_patch_block_t blk;
            if (!gp100_patch_block_at(&s_preset, pos, &blk)) continue;
            const gp100_effect_slot_state_t *slot = &s_runtime.slots[blk.id];
            if (!slot->algorithm_loaded || !slot->enabled) continue;
            perf_mark(0xB000u | (uint32_t)pos);
            (void)gp100_effect_processor_process(&s_proc[blk.id], slot->family, slot, s_audio, GP100_AUDIO_BLOCK_FRAMES);
            perf_mark(0xE000u | (uint32_t)pos);
        }
        perf_mark(0xF000u);
    }
    perf_job.status = 1u;
    perf_done();
}
