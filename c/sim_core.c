/* Sim core: the virtual pedal clock, the event loop, and the equivalent of app/main.c.
 *
 * Time only moves through sim_advance(). Hardware events (audio block boundary, 100 us input/ADC tick) fire inside it;
 * their interrupt handlers run when interrupts are not masked, in time order, and take their cost out of the main loop
 * (the ISR time is added to the clock). The firmware's __WFI() jumps to the next event. */
#include "sim.h"
#include "application.h"
#include "user_data_transfer.h"
#include "board/board.h"
#include "board/flash_storage.h"
#include "board/peripherals.h"
#include "board/stock_recovery.h"
#include "protocol/usb/usb_device_adapter.h"
#include "protocol/midi/sysex/vendor_sysex.h"
#include <stdio.h>
#include <string.h>
#include <math.h>

volatile gp100_board_state_t g_gp100_board_state;
uint32_t sim_irq_disabled;
sim_dwt_t sim_dwt;
sim_mpu_t sim_mpu = {.TYPE = 16u << 8};
sim_gpio_t sim_gpio1 = {0xFFFFFFFFu}, sim_gpio3 = {0xFFFFFFFFu};

uint64_t sim_cycles;
static double s_cpuHz = SIM_CPU_HZ_DEFAULT;
static double s_blockPeriod;
static uint64_t s_blockIndex;           /* boundaries done */
static uint64_t s_nextBlock;
static uint64_t s_nextTick;
static uint32_t s_tickPeriod;
static bool s_audioPending, s_tickPending, s_inIsr;
static bool s_resetRequested, s_booted;
static uint32_t s_mainPasses, s_ticksMissed;
static bool s_factoryResetActive, s_factoryResetRebootPending;
static uint32_t s_factoryResetRebootStartedMs;
static uint8_t s_usbMidiResponse[GP100_SYSEX_FACTORY_MAX_MESSAGE_BYTES];
static size_t s_usbMidiResponseSize;

/* cost of one main-loop pass that did work / found nothing (replaced by calibrated values in the perf model) */
extern uint32_t sim_perf_pass_cycles(bool didWork);
extern void sim_audio_isr(void);
extern void sim_audio_hw_boundary(void);
extern bool sim_audio_running(void);

uint32_t sim_budget_cycles(void) { return (uint32_t)((s_cpuHz * SIM_BLOCK_FRAMES) / SIM_SAMPLE_RATE); }
uint64_t sim_now_cycles(void) { return sim_cycles; }
double sim_now_seconds(void) { return (double)sim_cycles / s_cpuHz; }
int sim_reset_requested(void) { return s_resetRequested; }
uint32_t sim_main_passes(void) { return s_mainPasses; }
uint32_t sim_blocks_done(void) { return (uint32_t)s_blockIndex; }
double sim_cpu_hz(void) { return s_cpuHz; }

void sim_system_reset(void) { s_resetRequested = true; }

uint32_t DisableGlobalIRQ(void)
{
    uint32_t old = sim_irq_disabled;
    sim_irq_disabled = 1u;
    return old;
}

static void run_pending(void);

void EnableGlobalIRQ(uint32_t mask)
{
    sim_irq_disabled = mask;
    if (mask == 0u && !s_inIsr) run_pending();
}

static void update_clock_regs(void)
{
    sim_dwt.CYCCNT = (uint32_t)sim_cycles;
    g_gp100_board_state.milliseconds = (uint32_t)(sim_cycles / (uint64_t)(s_cpuHz / 1000.0));
}

/* Run the interrupt handlers that are due and not masked. They add their own cost to the clock. */
static void run_pending(void)
{
    if (s_inIsr) return;
    for (;;)
    {
        if (sim_irq_disabled) return;
        if (s_audioPending)
        {
            s_audioPending = false;
            s_inIsr = true;
            update_clock_regs();
            sim_audio_isr();               /* advances sim_cycles by the modelled block cost */
            s_inIsr = false;
            /* A pending half interrupt is one flag: boundaries that passed meanwhile merge into one. */
            update_clock_regs();
            continue;
        }
        if (s_tickPending)
        {
            s_tickPending = false;
            s_inIsr = true;
            sim_tick_100us();
            s_inIsr = false;
            continue;
        }
        return;
    }
}

/* Hardware events up to the current time, then ISRs. */
static void fire_events(void)
{
    for (;;)
    {
        bool did = false;
        if (s_nextBlock <= sim_cycles)
        {
            sim_audio_hw_boundary();
            if (sim_audio_running())
            {
                if (s_audioPending) { /* previous ISR never ran: its work is lost, the flag is already set */ }
                s_audioPending = true;
            }
            ++s_blockIndex;
            s_nextBlock = (uint64_t)((double)(s_blockIndex + 1u) * s_blockPeriod);
            did = true;
        }
        if (s_nextTick <= sim_cycles)
        {
            sim_rhythm_100us();
            if (s_tickPending) ++s_ticksMissed;
            s_tickPending = true;
            s_nextTick += s_tickPeriod;
            did = true;
        }
        update_clock_regs();
        if (!did) break;
    }
    run_pending();
}

/* Move the clock forward by c cycles (main-loop work or a stall), firing everything on the way. */
void sim_advance(uint64_t c)
{
    uint64_t target = sim_cycles + c;
    while (sim_cycles < target)
    {
        uint64_t next = s_nextBlock < s_nextTick ? s_nextBlock : s_nextTick;
        if (next > target) next = target;
        if (next > sim_cycles) sim_cycles = next;
        fire_events();
    }
    fire_events();
}

void sim_wfi(void)
{
    uint64_t next = s_nextBlock < s_nextTick ? s_nextBlock : s_nextTick;
    sim_advance(next > sim_cycles ? next - sim_cycles : 1u);
}

/* Time spent inside an interrupt handler: the clock moves, no other handler starts. */
void sim_advance_isr(uint64_t c)
{
    sim_cycles += c;
    update_clock_regs();
}

double sim_next_block_cycle(void) { return (double)s_nextBlock; }

/* ---- startup, like app/main.c without the peripherals ---- */
int sim_boot(void)
{
    s_blockPeriod = s_cpuHz * SIM_BLOCK_FRAMES / SIM_SAMPLE_RATE;
    s_tickPeriod = (uint32_t)(s_cpuHz / 10000.0);        /* 100 us */
    s_blockIndex = 0u;
    s_nextBlock = (uint64_t)s_blockPeriod;
    s_nextTick = s_tickPeriod;
    memset((void *)&g_gp100_board_state, 0, sizeof(g_gp100_board_state));
    g_gp100_board_state.magic = 0x47503130u;
    g_gp100_board_state.abi_version = 1u;
    g_gp100_board_state.core_clock_hz = (uint32_t)s_cpuHz;
    g_gp100_board_state.ahb_clock_hz = (uint32_t)s_cpuHz;
    g_gp100_board_state.ipg_clock_hz = (uint32_t)s_cpuHz / 4u;
    update_clock_regs();

    if (!GP100_ApplicationInitialize() || !GP100_ApplicationSelectStartupMode(GPIO1->DR))
    {
        g_gp100_board_state.fault = 4u;
        return 4;
    }
    gp100_flash_update_hooks_t flashHooks;
    if (GP100_FlashStorageInitialize(&flashHooks))
    {
        GP100_ApplicationSetFlashHooks(&flashHooks);
        g_gp100_board_state.initialized |= kGP100_InitFlashStorage;
    }
    else
    {
        g_gp100_board_state.peripheral_errors |= kGP100_ErrorFlashStorage;
    }
    if (!GP100_ApplicationStartAnalog()) g_gp100_board_state.peripheral_errors |= kGP100_ErrorAnalogStart;
    if (!GP100_ApplicationStartTunerCapture()) g_gp100_board_state.peripheral_errors |= kGP100_ErrorTunerStart;
    if (!GP100_ApplicationInitializeDisplay()) g_gp100_board_state.peripheral_errors |= kGP100_ErrorDisplayInit;
    else if (!GP100_ApplicationStartAudio()) g_gp100_board_state.peripheral_errors |= kGP100_ErrorAudioStart;
    if (!GP100_ApplicationStartControls()) g_gp100_board_state.fault = 5u;
    if (!GP100_ApplicationStartMidi()) g_gp100_board_state.peripheral_errors |= kGP100_ErrorMidiStart;
    if (!GP100_USB_DeviceInitialize()) g_gp100_board_state.peripheral_errors |= kGP100_ErrorUsbStart;
    s_booted = true;
    return (int)g_gp100_board_state.fault;
}

static bool begin_factory_reset(bool full)
{
    const size_t steps = full ? GP100_FULL_USER_RESET_SECTOR_STEPS : GP100_FLASH_FACTORY_RESET_STEPS;
    if (!GP100_ApplicationFactoryResetBegin(steps) || !GP100_FlashStorageFactoryResetBegin(full))
    {
        g_gp100_board_state.peripheral_errors |= kGP100_ErrorFactoryReset;
        return false;
    }
    s_factoryResetActive = true;
    return true;
}

static bool service_factory_reset(void)
{
    gp100_flash_factory_reset_result_t result;
    size_t done;
    if (s_factoryResetRebootPending)
    {
        if ((uint32_t)(g_gp100_board_state.milliseconds - s_factoryResetRebootStartedMs) >= 250u) sim_system_reset();
        return false;
    }
    if (!s_factoryResetActive && GP100_ApplicationTakeFactoryResetRequest() && !begin_factory_reset(false)) return true;
    if (!s_factoryResetActive) return false;
    result = GP100_FlashStorageFactoryResetService(&done);
    if (result == kGP100_FlashFactoryResetProgress || result == kGP100_FlashFactoryResetComplete)
    {
        if (!GP100_ApplicationFactoryResetUpdate(done)) g_gp100_board_state.peripheral_errors |= kGP100_ErrorFactoryReset;
    }
    if (result == kGP100_FlashFactoryResetComplete)
    {
        s_factoryResetActive = false;
        s_factoryResetRebootPending = true;
        s_factoryResetRebootStartedMs = g_gp100_board_state.milliseconds;
    }
    else if (result == kGP100_FlashFactoryResetError || result == kGP100_FlashFactoryResetIdle)
    {
        s_factoryResetActive = false;
        g_gp100_board_state.peripheral_errors |= kGP100_ErrorFactoryReset;
    }
    return true;
}

static bool service_usb_midi_response(void)
{
    size_t size;
    if (s_usbMidiResponseSize == 0u && GP100_USB_MidiCanWrite() &&
        GP100_ApplicationTakeMidiResponse(s_usbMidiResponse, sizeof(s_usbMidiResponse), &size))
        s_usbMidiResponseSize = size;
    if (s_usbMidiResponseSize != 0u && GP100_USB_MidiCanWrite() &&
        GP100_USB_MidiWrite(s_usbMidiResponse, s_usbMidiResponseSize))
    {
        s_usbMidiResponseSize = 0u;
        return true;
    }
    return false;
}

/* One turn of main()'s for(;;). Returns true when it did work (the real loop then continues without sleeping). */
static bool main_iteration(void)
{
    bool serviced = service_factory_reset();
    if (!s_factoryResetActive && !s_factoryResetRebootPending) serviced = GP100_ApplicationService() || serviced;
    serviced = service_usb_midi_response() || serviced;
    if (GP100_UserDataTransferTakeReboot(s_usbMidiResponseSize == 0u && GP100_USB_MidiCanWrite()))
    {
        GP100_USB_DeviceStop();
        sim_system_reset();                      /* user data restore ends with a restart */
    }
    if (!s_factoryResetActive && !s_factoryResetRebootPending)
    {
        gp100_maintenance_request_t m = GP100_ApplicationTakeMaintenanceRequest(s_usbMidiResponseSize == 0u && GP100_USB_MidiCanWrite());
        if (m == kGP100_MaintenanceRecovery)
        {
            fprintf(stderr, "sim: 'enter recovery' requested; the bootloader is not simulated, treating as reset\n");
            sim_system_reset();
        }
        else if (m == kGP100_MaintenanceEraseUserData)
        {
            serviced = begin_factory_reset(true) || serviced;
        }
    }
    return serviced;
}

void sim_run_cycles(uint64_t cycles)
{
    uint64_t target = sim_cycles + cycles;
    while (sim_cycles < target && !s_resetRequested)
    {
        bool worked = main_iteration();
        ++s_mainPasses;
        sim_advance(sim_perf_pass_cycles(worked));
        if (!worked)
        {
            if (sim_cycles >= target) break;
            sim_wfi();
        }
    }
}

void sim_run_seconds(double s) { sim_run_cycles((uint64_t)(s * s_cpuHz)); }

void sim_set_cpu_hz(double hz) { s_cpuHz = hz; }

int sim_init(const char *flash_path, int fresh)
{
    (void)fresh;
    return sim_flash_open(flash_path);
}
