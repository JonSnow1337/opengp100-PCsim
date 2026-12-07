/* Performance model v1: what one 64-frame block costs on the pedal, in pedal cycles.
 *
 *   work   = base + sum over enabled effects of cost[family][algorithm]        (storage/patch_chain.c table x 10,000)
 *   work  *= 1 + jitter * N(0,1)
 *   work  += cold-cache penalty for a few blocks after the chain changed
 *   cycles = work / (1 - u)        u = share of the CPU that the USB audio interrupts take, random per block
 *
 * The cost table of the firmware (what the editor refuses against) is used as it is, except NAM: the firmware charges
 * 51 units because it was measured with Windows audio running; without it NAM is 31 units. A cabinet next to NAM costs
 * 25 % more (nam_cab_factor): NAM alone 45 %, NAM + cab 70-80 % on the pedal without Windows audio. All constants are
 * parameters (sim_perf_set / the Tweak panel); calibrate.py + fit.py write the measured ones.
 * Main-loop passes are charged a constant: an idle pass is cheap, a pass that did something costs more. */
#include "sim.h"
#include "audio/effects/effect_catalog.h"
#include "storage/patch_chain.h"
#include <math.h>
#include <string.h>

typedef struct { const char *name; double value; double def; } param_t;
enum { P_CPU_MHZ, P_BASE, P_USB_U, P_USB_SIGMA, P_USB_BINT, P_USB_SCALE, P_JITTER, P_COLD_BLOCKS, P_COLD_FACTOR,
       P_NAM_UNITS, P_NAM_CAB, P_UNIT_CYCLES, P_PASS_IDLE, P_PASS_WORK, P_SEED, P_ENABLED, P_COUNT };
static param_t s_p[P_COUNT] = {
    [P_CPU_MHZ]    = {"cpu_mhz", 600.0, 600.0},
    [P_BASE]       = {"base_cycles", 82700.0, 82700.0},          /* empty chain: 9.5 % of 870,748 */
    [P_USB_U]      = {"usb_u", 0.27, 0.27},                       /* CPU share of 16k USB IRQs/s with Windows audio on */
    [P_USB_SIGMA]  = {"usb_sigma", 0.05, 0.05},                   /* block-to-block spread of that share (peak/last 1.28) */
    [P_USB_BINT]   = {"usb_binterval", 1.0, 1.0},                 /* isochronous bInterval: 4 = 1/4 of the packets */
    [P_USB_SCALE]  = {"usb_cost_scale", 1.0, 1.0},                /* e.g. 0.6 for "USB hot path in ITCM" */
    [P_JITTER]     = {"jitter", 0.015, 0.015},
    [P_COLD_BLOCKS] = {"cold_cache_blocks", 4.0, 4.0},
    [P_COLD_FACTOR] = {"cold_cache_factor", 1.5, 1.5},
    [P_NAM_UNITS]  = {"nam_units", 31.0, 31.0},
    [P_NAM_CAB]    = {"nam_cab_factor", 1.25, 1.25},              /* cabinet cost x this when a NAM block runs too (cache contention) */
    [P_UNIT_CYCLES] = {"unit_cycles", 10000.0, 10000.0},
    [P_PASS_IDLE]  = {"main_loop_pass_cycles", 1500.0, 1500.0},
    [P_PASS_WORK]  = {"main_loop_work_cycles", 20000.0, 20000.0},
    [P_SEED]       = {"seed", 12345.0, 12345.0},
    [P_ENABLED]    = {"model_on", 1.0, 1.0},                      /* 0: every block costs 10 % (no timing effects) */
};

#define MAX_CHAIN 16
static struct { int family, algo; double cycles; } s_chain[MAX_CHAIN], s_last[MAX_CHAIN];
static int s_n, s_lastN;
static double s_work, s_cabCycles;
static int s_namOn;
static uint32_t s_signature, s_prevSignature, s_coldLeft;
static uint64_t s_rng;
static int s_usbOn;
static double s_lastU, s_lastCycles;
static double s_overrides[16][64];             /* per family/algorithm cost in units, <0 = not set */
static int s_overridesInit;

static void overrides_init(void)
{
    for (int f = 0; f < 16; ++f) for (int a = 0; a < 64; ++a) s_overrides[f][a] = -1.0;
    s_overridesInit = 1;
}

static double rnd(void)                         /* uniform [0,1) */
{
    s_rng ^= s_rng << 13; s_rng ^= s_rng >> 7; s_rng ^= s_rng << 17;
    return (double)(s_rng >> 11) / 9007199254740992.0;
}
static double gauss(void)                       /* Irwin-Hall approximation, clamped */
{
    double s = -6.0;
    for (int i = 0; i < 12; ++i) s += rnd();
    return s > 3.5 ? 3.5 : s < -3.5 ? -3.5 : s;
}

SIM_API int sim_perf_set(const char *name, double value)
{
    for (int i = 0; i < P_COUNT; ++i)
        if (!strcmp(s_p[i].name, name))
        {
            s_p[i].value = value;
            if (i == P_CPU_MHZ) sim_set_cpu_hz(value * 1e6);
            if (i == P_SEED) s_rng = (uint64_t)value * 2654435761u + 88172645463325252ull;
            return 0;
        }
    return -1;
}
SIM_API double sim_perf_get(const char *name)
{
    for (int i = 0; i < P_COUNT; ++i) if (!strcmp(s_p[i].name, name)) return s_p[i].value;
    return NAN;
}
SIM_API const char *sim_perf_param_name(int index) { return index >= 0 && index < P_COUNT ? s_p[index].name : NULL; }
SIM_API void sim_perf_reset_defaults(void) { for (int i = 0; i < P_COUNT; ++i) sim_perf_set(s_p[i].name, s_p[i].def); if (!s_overridesInit) overrides_init(); else overrides_init(); }

/* cost override for one effect (units of 10,000 cycles); units < 0 removes the override */
SIM_API void sim_perf_set_cost(int family, int algo, double units)
{
    if (!s_overridesInit) overrides_init();
    if (family >= 0 && family < 16 && algo >= 0 && algo < 64) s_overrides[family][algo] = units;
}

SIM_API void sim_usb_audio_set(int on)
{
    extern void sim_usb_audio_flag(int); extern int sim_usb_refused(void);
    /* the pedal refuses to start a stream while its USB sound card is off (a stream that runs keeps running) */
    s_usbOn = on != 0 && !sim_usb_refused();
    sim_usb_audio_flag(on);
}

void sim_perf_begin_block(void)
{
    if (!s_overridesInit) overrides_init();
    if (s_rng == 0u) s_rng = 12345u * 2654435761u + 88172645463325252ull;
    s_n = 0; s_work = 0.0; s_cabCycles = 0.0; s_namOn = 0; s_signature = 2166136261u;
}

void sim_perf_effect(int family, int algo, int enabled)
{
    double units = 0.0;
    if (enabled)
    {
        if (family >= 0 && family < 16 && algo >= 0 && algo < 64 && s_overrides[family][algo] >= 0.0) units = s_overrides[family][algo];
        else if (family == GP100_EFFECT_PRE_FX && algo == GP100_PRE_FX_NAM) units = s_p[P_NAM_UNITS].value;
        else units = (double)gp100_patch_effect_cpu_cost((gp100_effect_family_t)family, (size_t)algo);
    }
    double cycles = units * s_p[P_UNIT_CYCLES].value;
    s_work += cycles;
    if (enabled && family == GP100_EFFECT_CABINET) s_cabCycles += cycles;
    if (enabled && family == GP100_EFFECT_PRE_FX && algo == GP100_PRE_FX_NAM) s_namOn = 1;
    s_signature = (s_signature ^ (uint32_t)(family * 131 + algo * 7 + (enabled ? 1 : 0))) * 16777619u;
    if (s_n < MAX_CHAIN) { s_chain[s_n].family = family; s_chain[s_n].algo = algo; s_chain[s_n].cycles = cycles; ++s_n; }
}

uint32_t sim_perf_end_block(void)
{
    const double budget = (double)sim_budget_cycles();
    if (s_p[P_ENABLED].value == 0.0) { s_lastCycles = 0.1 * budget; return (uint32_t)s_lastCycles; }
    if (s_signature != s_prevSignature) { s_prevSignature = s_signature; s_coldLeft = (uint32_t)s_p[P_COLD_BLOCKS].value; }
    double work = s_p[P_BASE].value + s_work;
    if (s_namOn) work += (s_p[P_NAM_CAB].value - 1.0) * s_cabCycles;
    work *= 1.0 + s_p[P_JITTER].value * gauss();
    if (s_coldLeft)
    {
        work *= 1.0 + (s_p[P_COLD_FACTOR].value - 1.0) * (double)s_coldLeft / (s_p[P_COLD_BLOCKS].value > 0 ? s_p[P_COLD_BLOCKS].value : 1.0);
        --s_coldLeft;
    }
    double u = 0.0;
    if (s_usbOn)
    {
        u = s_p[P_USB_U].value * s_p[P_USB_SCALE].value / (s_p[P_USB_BINT].value > 0 ? s_p[P_USB_BINT].value : 1.0);
        u += s_p[P_USB_SIGMA].value * s_p[P_USB_SCALE].value / (s_p[P_USB_BINT].value > 0 ? s_p[P_USB_BINT].value : 1.0) * gauss();
        if (u < 0.0) u = 0.0;
        if (u > 0.9) u = 0.9;
    }
    s_lastU = u;
    s_lastCycles = work / (1.0 - u);
    memcpy(s_last, s_chain, sizeof(s_chain)); s_lastN = s_n;
    return (uint32_t)s_lastCycles;
}

/* what the front end shows: cost of each effect in the last block (before USB), and the last USB share */
SIM_API int sim_perf_last_chain(int *family, int *algo, double *cycles, int max)
{
    int n = s_lastN < max ? s_lastN : max;
    for (int i = 0; i < n; ++i) { family[i] = s_last[i].family; algo[i] = s_last[i].algo; cycles[i] = s_last[i].cycles; }
    return n;
}
SIM_API double sim_perf_last_usb_share(void) { return s_lastU; }

uint32_t sim_perf_pass_cycles(bool didWork) { return (uint32_t)(didWork ? s_p[P_PASS_WORK].value : s_p[P_PASS_IDLE].value); }

/* bytes the effect takes from the 3 MB effect-state pool (shown in the memory panel) */
SIM_API uint32_t sim_effect_state_bytes(int family, int algo)
{
    return (uint32_t)gp100_patch_state_bytes((gp100_effect_family_t)family, (size_t)algo);
}
