/* Controls: replacement of board/input/control_input.c and analog_acquisition.c. The real button and encoder
 * scanners (input/control_input.c: debounce, hold, double press, quadrature, acceleration) run on a GPIO snapshot
 * that the front end changes, scanned every 200 us of virtual time, so the firmware sees what it sees on the pedal. */
#include "sim.h"
#include "board/board.h"
#include "board/input/analog_acquisition.h"
#include "board/input/control_input.h"
#include "input/control_input.h"
#include "input/event_queue.h"
#include "rhythm/rhythm_clock.h"
#include <stdatomic.h>
#include <string.h>

#define BUTTON_DIVIDER 5u
#define QUEUE_LEN 8192u

typedef struct { uint8_t state; uint16_t hold; } qstep_t;
typedef struct { qstep_t q[QUEUE_LEN]; uint32_t head, tail; uint8_t cur; uint16_t holdLeft; uint16_t gap; } enc_sim_t;

static gp100_button_scanner_t s_buttons;
static gp100_encoder_scanner_t s_encoders;
static gp100_event_queue_t s_queue;
static uint32_t s_encoderTick, s_buttonTick, s_dropped;
static uint8_t s_divider;
static bool s_running, s_initialized;
static enc_sim_t s_enc[GP100_ENCODER_COUNT];
static gp100_analog_pair_callback_t s_analogCb;
static void *s_analogUser;
static bool s_analogRunning;
static volatile uint16_t s_expression = 2048;      /* mid travel: presets with a volume pedal are not muted */
static uint32_t s_pairs;
static uint32_t s_tickCount;

static void set_pin(gp100_gpio_pin_t pin, bool high)
{
    sim_gpio_t *g = pin.bank == GP100_GPIO3 ? &sim_gpio3 : &sim_gpio1;
    if (high) g->DR |= 1u << pin.pin; else g->DR &= ~(1u << pin.pin);
}

/* Commands from other threads (GUI, TCP server) are queued and applied by the sim thread at its next 100 us tick: the
 * GPIO words are shared between buttons and encoders, so only one thread may touch them. */
enum { CMD_BUTTON, CMD_ENCODER };
typedef struct { int type, a, b, c; } cmd_t;
static cmd_t s_cmds[256];
static unsigned s_cmdCount;
static atomic_flag s_cmdLock = ATOMIC_FLAG_INIT;
static void post(cmd_t c)
{
    while (atomic_flag_test_and_set(&s_cmdLock)) {}
    if (s_cmdCount < 256u) s_cmds[s_cmdCount++] = c;
    atomic_flag_clear(&s_cmdLock);
}
static void apply_button(int button, int down)
{
    if (button < 0 || button >= (int)GP100_BUTTON_COUNT) return;
    set_pin(gp100_button_pins[button], !down);        /* active low */
}
void sim_button(int button, int down) { post((cmd_t){CMD_BUTTON, button, down, 0}); }

/* Queue `steps` detents (sign = direction). The quadrature states of one detent are 0>2>3>1>0 (positive) or
 * 0>1>3>2>0, each held 3 scans like a clean contact; detents are `interval_ticks` scans (200 us) apart. */
static void apply_encoder(int encoder, int steps, int interval_ticks)
{
    if (encoder < 0 || encoder >= (int)GP100_ENCODER_COUNT || steps == 0) return;
    static const uint8_t pos[4] = {2, 3, 1, 0}, neg[4] = {1, 3, 2, 0};
    enc_sim_t *e = &s_enc[encoder];
    const uint8_t *seq = steps > 0 ? pos : neg;
    int n = steps > 0 ? steps : -steps;
    if (interval_ticks < 12) interval_ticks = 12;
    for (int i = 0; i < n; ++i)
    {
        for (int k = 0; k < 4; ++k)
        {
            if (((e->head + 1u) % QUEUE_LEN) == e->tail) return;      /* queue full: drop */
            uint16_t hold = 3u;
            if (k == 3) hold = (uint16_t)(interval_ticks - 9);
            e->q[e->head] = (qstep_t){seq[k], hold};
            e->head = (e->head + 1u) % QUEUE_LEN;
        }
    }
}
SIM_API void sim_encoder_step_ex(int encoder, int steps, int interval_ticks) { post((cmd_t){CMD_ENCODER, encoder, steps, interval_ticks}); }
void sim_encoder_step(int encoder, int steps) { sim_encoder_step_ex(encoder, steps, 1100); }

void sim_expression(int value12) { s_expression = (uint16_t)(value12 < 0 ? 0 : value12 > 4095 ? 4095 : value12); }

static void drive_encoders(void)
{
    for (unsigned i = 0; i < GP100_ENCODER_COUNT; ++i)
    {
        enc_sim_t *e = &s_enc[i];
        if (e->holdLeft == 0u && e->tail != e->head)
        {
            e->cur = e->q[e->tail].state;
            e->holdLeft = e->q[e->tail].hold;
            e->tail = (e->tail + 1u) % QUEUE_LEN;
        }
        if (e->holdLeft) --e->holdLeft;
        set_pin(gp100_encoder_pins[i].phase_a, (e->cur & 1u) != 0u);
        set_pin(gp100_encoder_pins[i].phase_b, (e->cur & 2u) != 0u);
    }
}

static bool emit(void *ctx, gp100_event_t ev)
{
    if (!gp100_event_queue_push_safe((gp100_event_queue_t *)ctx, ev)) { ++s_dropped; return false; }
    return true;
}

/* rhythm clock (TMR4 on the pedal): a tick every 60e6/(bpm*TICKS_PER_QUARTER) us */
static bool s_rhythmRunning;
static uint16_t s_tempo;
static uint32_t s_rhythmPending;
static double s_rhythmAccUs;

bool GP100_RhythmClockStart(void) { s_rhythmPending = 0u; s_rhythmAccUs = 0.0; s_rhythmRunning = true; return true; }
void GP100_RhythmClockStop(void) { s_rhythmRunning = false; }
bool GP100_RhythmClockIsRunning(void) { return s_rhythmRunning; }
bool GP100_RhythmClockSetTempoBpm(uint16_t bpm)
{
    if (bpm < GP100_RHYTHM_MIN_TEMPO_BPM || bpm > GP100_RHYTHM_MAX_TEMPO_BPM) return false;
    s_tempo = bpm;
    return true;
}
uint16_t GP100_RhythmClockTempoBpm(void) { return s_tempo; }
uint32_t GP100_RhythmClockDrainPending(void)
{
    uint32_t p = s_rhythmPending;
    s_rhythmPending = 0u;
    return p;
}
uint32_t GP100_RhythmClockPending(void) { return s_rhythmPending; }
uint32_t GP100_RhythmClockTimerHz(void) { return 234375u; }
void GP100_RhythmClockInit(void) {}
static bool rhythm_start(void *c) { (void)c; return GP100_RhythmClockStart(); }
static void rhythm_stop(void *c) { (void)c; GP100_RhythmClockStop(); }
static bool rhythm_tempo(void *c, uint16_t bpm) { (void)c; return GP100_RhythmClockSetTempoBpm(bpm); }
static uint32_t rhythm_drain(void *c) { (void)c; return GP100_RhythmClockDrainPending(); }
void GP100_RhythmClockGetPlayerClock(gp100_rhythm_clock_t *clock)
{
    if (!clock) return;
    clock->start = rhythm_start; clock->stop = rhythm_stop;
    clock->set_tempo_bpm = rhythm_tempo; clock->drain_pending = rhythm_drain; clock->context = NULL;
}

/* QTMR runs independently even when input scans coalesce. */
void sim_rhythm_100us(void)
{
    if (s_rhythmRunning && s_tempo)
    {
        s_rhythmAccUs += 100.0;
        uint32_t hz = GP100_RhythmClockTimerHz();
        uint32_t us = 60000000u / ((uint32_t)s_tempo * GP100_RHYTHM_TICKS_PER_QUARTER);
        double periodUs = (uint64_t)us * hz / 1000000u * 1000000.0 / hz;
        while (s_rhythmAccUs >= periodUs) { s_rhythmAccUs -= periodUs; ++s_rhythmPending; }
    }
}

/* One 100 us tick: ADC pair, control scan (every second tick = 200 us). */
void sim_tick_100us(void)
{
    ++s_tickCount;
    if (s_cmdCount)
    {
        cmd_t local[256]; unsigned n;
        while (atomic_flag_test_and_set(&s_cmdLock)) {}
        n = s_cmdCount; memcpy(local, s_cmds, n * sizeof(cmd_t)); s_cmdCount = 0u;
        atomic_flag_clear(&s_cmdLock);
        for (unsigned i = 0; i < n; ++i)
        {
            if (local[i].type == CMD_BUTTON) apply_button(local[i].a, local[i].b);
            else apply_encoder(local[i].a, local[i].b, local[i].c);
        }
    }
    if (s_analogRunning)
    {
        uint16_t pair[GP100_ADC_CHANNEL_COUNT] = {0u, s_expression};
        ++s_pairs;
        if (s_analogCb) s_analogCb(pair, s_pairs, s_analogUser);
    }
    if ((s_tickCount & 1u) == 0u)
    {
        drive_encoders();
        if (!s_running) return;
        const uint32_t g1 = sim_gpio1.DR, g3 = sim_gpio3.DR;
        g_gp100_board_state.gpio1_snapshot = g1;
        g_gp100_board_state.gpio3_snapshot = g3;
        ++s_encoderTick;
        (void)gp100_scan_encoders(&s_encoders, g1, g3, s_encoderTick, emit, &s_queue);
        if (++s_divider >= BUTTON_DIVIDER)
        {
            s_divider = 0u;
            ++s_buttonTick;
            (void)gp100_scan_buttons(&s_buttons, g1, g3, s_buttonTick, emit, &s_queue);
        }
    }
}

void GP100_ControlInputInit(void)
{
    gp100_button_scanner_reset(&s_buttons);
    gp100_encoder_scanner_reset(&s_encoders);
    gp100_event_queue_reset(&s_queue);
    s_initialized = true;
}
bool GP100_ControlInputStart(void)
{
    if (!s_initialized) GP100_ControlInputInit();
    gp100_button_scanner_reset(&s_buttons);
    gp100_encoder_scanner_reset(&s_encoders);
    gp100_event_queue_reset(&s_queue);
    s_encoderTick = s_buttonTick = s_dropped = 0u;
    s_divider = 0u;
    s_running = true;
    return true;
}
void GP100_ControlInputStop(void) { s_running = false; }
bool GP100_ControlInputIsRunning(void) { return s_running; }
bool GP100_ControlInputPop(gp100_event_t *event)
{
    if (!event) return false;
    uint32_t m = DisableGlobalIRQ();
    bool have = gp100_event_queue_pop(&s_queue, event);
    sim_irq_disabled = m;
    return have;
}
uint32_t GP100_ControlInputDroppedEvents(void) { return s_dropped; }

void GP100_AnalogAcquisitionInit(void) {}
bool GP100_AnalogStart(void) { s_analogRunning = true; return true; }
void GP100_AnalogStop(void) { s_analogRunning = false; }
bool GP100_AnalogIsRunning(void) { return s_analogRunning; }
void GP100_AnalogSetPairCallback(gp100_analog_pair_callback_t cb, void *user) { s_analogCb = cb; s_analogUser = user; }
bool GP100_AnalogReadLatest(uint16_t samples[GP100_ADC_CHANNEL_COUNT], uint32_t *pairs)
{
    samples[0] = 0u; samples[1] = s_expression;
    if (pairs) *pairs = s_pairs;
    return true;
}
