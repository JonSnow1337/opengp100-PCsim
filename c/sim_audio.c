/* Replacement of audio/transport/audio_transport.c: same API and the same ping-pong behaviour, driven by the
 * sim clock instead of SAI/eDMA.
 *
 * At every block boundary the "DMA" captures one input block (RX half) and starts playing the TX half that the
 * previous interrupt filled. The interrupt then runs the firmware callback on the block captured at the previous
 * boundary and publishes into the TX half that was just freed. If the callback finishes too late, that half is not
 * written and the DMA replays its old contents: the crackle. */
#include "sim.h"
#include "audio/transport/audio_transport.h"
#include "audio/effects/nam/nam.h"
#include "board/board.h"
#include <string.h>

#define PUBLISH_MARGIN_WORDS 8u
#define FLASH_GAIN_FULL 128
#define FLASH_WAIT_MS 40u
#define ALL_HALVES 3u

extern void sim_perf_begin_block(void);
extern uint32_t sim_perf_end_block(void);

static int32_t s_tx[2][SIM_BLOCK_SAMPLES];        /* SAI words (24 bit value << 8) */
static int32_t s_rx[2][SIM_BLOCK_SAMPLES];
static int32_t s_captured[SIM_BLOCK_SAMPLES];
static int32_t s_output[SIM_BLOCK_SAMPLES];
static uint32_t s_completed, s_capturedBlocks;
static gp100_audio_load_t s_load;
static bool s_initialized, s_running, s_quietRequested;
static uint8_t s_silentHalves;
static int32_t s_flashGain = FLASH_GAIN_FULL;
static gp100_audio_block_callback_t s_callback;
static void *s_callbackData;
static sim_io_t s_io;
static uint64_t s_boundaryCycle;     /* time of the boundary this interrupt belongs to */
static uint64_t s_boundaryIndex;     /* which half: boundary index & 1 */
static uint32_t s_hwBoundaries;
static uint32_t s_stats[8];
sim_block_hook_t sim_block_hook;

void sim_set_io(const sim_io_t *io) { if (io) s_io = *io; else memset(&s_io, 0, sizeof(s_io)); }
bool sim_audio_running(void) { return s_running; }

void sim_audio_get_stats(uint32_t out[8])
{
    out[0] = s_load.budget_cycles; out[1] = s_load.last_cycles; out[2] = s_load.peak_cycles;
    out[3] = s_load.over_budget_blocks; out[4] = s_load.late_tx_blocks; out[5] = s_completed;
    out[6] = s_hwBoundaries; out[7] = s_stats[0];
}
void sim_audio_peak_reset(void) { s_load.peak_cycles = 0u; }

/* Hardware half of a block boundary: capture input, play output. */
void sim_audio_hw_boundary(void)
{
    const unsigned half = (unsigned)(s_hwBoundaries & 1u);
    ++s_hwBoundaries;
    s_boundaryCycle = sim_cycles;
    s_boundaryIndex = s_hwBoundaries - 1u;
    if (!s_running) return;
    /* DMA starts playing the half that was filled one interrupt ago. */
    if (s_io.write_block)
    {
        int32_t pcm[SIM_BLOCK_SAMPLES];
        for (unsigned i = 0; i < SIM_BLOCK_SAMPLES; ++i) pcm[i] = s_tx[half ^ 1u][i] >> 8;
        s_io.write_block(s_io.user, pcm);
    }
    if (s_io.read_block)
    {
        int32_t in[SIM_BLOCK_SAMPLES];
        s_io.read_block(s_io.user, in);
        sim_tuner_feed(in, SIM_BLOCK_FRAMES, SIM_BLOCK_SAMPLES / SIM_BLOCK_FRAMES);
        for (unsigned i = 0; i < SIM_BLOCK_SAMPLES; ++i) s_rx[half][i] = (int32_t)((uint32_t)in[i] << 8);
    }
    else
    {
        memset(s_rx[half], 0, sizeof(s_rx[half]));
    }
}

static void publish_tx_half(unsigned half)
{
    const bool quiet = s_quietRequested;
    if (quiet && s_flashGain == 0)
    {
        memset(s_tx[half], 0, sizeof(s_tx[half]));
        s_silentHalves |= (uint8_t)(1u << half);
        return;
    }
    s_silentHalves &= (uint8_t)~(1u << half);
    if (!quiet && s_flashGain == FLASH_GAIN_FULL)
    {
        for (unsigned i = 0; i < SIM_BLOCK_SAMPLES; ++i) s_tx[half][i] = (int32_t)((uint32_t)s_output[i] << 8);
        return;
    }
    const int32_t target = quiet ? 0 : FLASH_GAIN_FULL;
    const int32_t step = quiet ? -1 : 1;
    for (unsigned i = 0; i < SIM_BLOCK_SAMPLES; i += 2u)
    {
        const int32_t l = (s_output[i] * s_flashGain) / FLASH_GAIN_FULL;
        const int32_t r = (s_output[i + 1u] * s_flashGain) / FLASH_GAIN_FULL;
        s_tx[half][i] = (int32_t)((uint32_t)l << 8);
        s_tx[half][i + 1u] = (int32_t)((uint32_t)r << 8);
        if (s_flashGain != target) s_flashGain += step;
    }
}

/* The DMA interrupt handler (DMA3_DMA19_IRQHandler). Called with s_inIsr set, so no other ISR runs inside. */
void sim_audio_isr(void)
{
    const uint32_t budget = s_load.budget_cycles;
    const uint64_t start = sim_cycles;
    const unsigned half = (unsigned)(s_boundaryIndex & 1u);
    if (!s_running) return;

    sim_perf_begin_block();
    if (s_callback) s_callback(s_captured, s_output, s_completed + 1u, s_callbackData);
    else memcpy(s_output, s_captured, sizeof(s_output));
    sim_advance_isr(sim_perf_end_block());          /* what this block takes on the pedal */
    const uint64_t end = sim_cycles;

    /* The freed half is still free if the DMA has not got to it: it plays the other half for one block time and has
     * 128 words, of which PUBLISH_MARGIN_WORDS must be left. Counted from the boundary, not the (maybe late) start. */
    const double usable = (double)budget * (double)(SIM_BLOCK_SAMPLES - PUBLISH_MARGIN_WORDS) / (double)SIM_BLOCK_SAMPLES;
    const bool canPublish = (budget == 0u || (end - start) < budget) && (double)(end - s_boundaryCycle) < usable;
    if (canPublish) publish_tx_half(half);
    else ++s_load.late_tx_blocks;
    if (sim_block_hook) sim_block_hook(s_completed, (uint32_t)(end - start), !canPublish, sim_main_passes());
    ++s_completed;

    /* RX half capture (factory services channel 3 first, then channel 19). */
    memcpy(s_captured, s_rx[half], sizeof(s_captured));
    for (unsigned i = 0; i < SIM_BLOCK_SAMPLES; ++i) s_captured[i] >>= 8;
    ++s_capturedBlocks;

    const uint32_t cycles = (uint32_t)(end - start);
    s_load.last_cycles = cycles;
    gp100_nam_guard_observe(cycles, budget);
    if (cycles > s_load.peak_cycles) s_load.peak_cycles = cycles;
    if (budget && cycles >= budget) ++s_load.over_budget_blocks;
}

/* ---- the firmware-facing transport API ---- */
void GP100_AudioTransportInit(void)
{
    s_running = false;
    s_initialized = true;
    s_completed = s_capturedBlocks = 0u;
    memset(&s_load, 0, sizeof(s_load));
    memset(s_tx, 0, sizeof(s_tx)); memset(s_rx, 0, sizeof(s_rx));
    memset(s_captured, 0, sizeof(s_captured)); memset(s_output, 0, sizeof(s_output));
    g_gp100_board_state.initialized |= kGP100_InitAudioTransport;
}

bool GP100_AudioTransportStart(void)
{
    if (!s_initialized) GP100_AudioTransportInit();
    if (s_running) return true;
    memset(s_tx, 0, sizeof(s_tx)); memset(s_rx, 0, sizeof(s_rx));
    memset(s_captured, 0, sizeof(s_captured)); memset(s_output, 0, sizeof(s_output));
    s_completed = s_capturedBlocks = 0u;
    s_quietRequested = false;
    s_silentHalves = 0u;
    s_flashGain = FLASH_GAIN_FULL;
    memset(&s_load, 0, sizeof(s_load));
    s_load.budget_cycles = sim_budget_cycles();
    s_running = true;
    return true;
}

void GP100_AudioTransportStop(void) { s_running = false; }
bool GP100_AudioTransportIsRunning(void) { return s_running; }

bool GP100_AudioTransportBeginFlashWrite(void)
{
    const uint32_t started = g_gp100_board_state.milliseconds;
    if (!s_running) return true;
    s_quietRequested = true;
    while (s_silentHalves != ALL_HALVES)
    {
        if (g_gp100_board_state.milliseconds - started >= FLASH_WAIT_MS)
        {
            s_quietRequested = false;
            return false;
        }
        __WFI();
    }
    return true;
}
void GP100_AudioTransportEndFlashWrite(void) { s_quietRequested = false; }

void GP100_AudioTransportSetCallback(gp100_audio_block_callback_t callback, void *userData)
{
    s_callbackData = userData;
    s_callback = callback;
}

void GP100_AudioTransportGetLoad(gp100_audio_load_t *load) { if (load) *load = s_load; }
void GP100_AudioTransportResetPeak(void) { s_load.peak_cycles = 0u; }
uint32_t GP100_AudioTransportCompletedBlocks(void) { return s_completed; }
uint32_t GP100_AudioTransportCapturedBlocks(void) { return s_capturedBlocks; }
