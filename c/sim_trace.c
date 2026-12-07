/* Effect tracing: audio_binding.c calls the effect processor through this wrapper (see CMakeLists.txt). Used to see which
 * effect runs and what it does to the level; later it counts effects per block for the performance model. */
#include "sim.h"
#include "audio/effects/effect_processor.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

static int s_trace = -1;
static uint32_t s_calls;
extern void sim_perf_effect(int family, int algo, int enabled);

gp100_effect_processor_result_t sim_effect_processor_process(
    gp100_effect_processor_t *p, gp100_effect_family_t family, const gp100_effect_slot_state_t *slot, float *audio, size_t frames)
{
    if (s_trace < 0) s_trace = getenv("GP100_SIM_TRACE") != NULL;
    float before = 0.0f;
    if (s_trace) for (size_t i = 0; i < frames * 2u; ++i) before = fmaxf(before, fabsf(audio[i]));
    gp100_effect_processor_result_t r = gp100_effect_processor_process(p, family, slot, audio, frames);
    sim_perf_effect((int)family, (int)slot->algorithm_index, slot->enabled);
    if (s_trace && (s_calls++ % 2000u) < 12u)
    {
        float after = 0.0f;
        for (size_t i = 0; i < frames * 2u; ++i) after = fmaxf(after, fabsf(audio[i]));
        fprintf(stderr, "trace t=%.3f family=%d algo=%u enabled=%d result=%d in=%.4f out=%.4f\n", sim_now_seconds(), (int)family,
                slot->algorithm_index, slot->enabled, (int)r, before, after);
    }
    return r;
}
