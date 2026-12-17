/* GP-100 simulator: shared declarations. Everything here is sim-only; it never goes into the ARM build. */
#ifndef GP100_SIM_H
#define GP100_SIM_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define SIM_CPU_HZ_DEFAULT 600000000u
#define SIM_SAMPLE_RATE 44100u
#define SIM_BLOCK_FRAMES 64u
#define SIM_BLOCK_SAMPLES 128u

/* Tuner capture (sim_usb.c): fed with every captured input block. */
void sim_tuner_feed(const int32_t *block, unsigned frames, unsigned channels);
#define SIM_DISPLAY_W 128u
#define SIM_DISPLAY_H 160u

#ifdef _WIN32
#define SIM_API __declspec(dllexport)
#else
#define SIM_API __attribute__((visibility("default")))
#endif

/* ---- audio I/O provider (headless: WAV files; live: ring buffers) ---- */
typedef struct sim_io
{
    void *user;
    /* Fill one block of 64 stereo frames (interleaved), signed 24 bit values in int32. */
    void (*read_block)(void *user, int32_t block[SIM_BLOCK_SAMPLES]);
    /* The block the DAC plays now. */
    void (*write_block)(void *user, const int32_t block[SIM_BLOCK_SAMPLES]);
} sim_io_t;

/* ---- performance model (sim_perf.c) ---- */
typedef struct sim_perf_state
{
    double cpu_hz;
    bool usb_audio_on;       /* Windows has the pedal open as an audio device */
} sim_perf_state_t;

/* ---- core (sim_core.c) ---- */
SIM_API int sim_init(const char *flash_path, int fresh_from_dump_or_zero);
SIM_API void sim_set_io(const sim_io_t *io);
SIM_API int sim_boot(void);                      /* firmware startup, like app/main.c; 0 = ok */
SIM_API void sim_run_seconds(double seconds);    /* run firmware for this much virtual pedal time */
SIM_API void sim_run_cycles(uint64_t cycles);
SIM_API uint64_t sim_now_cycles(void);
SIM_API double sim_now_seconds(void);
SIM_API int sim_reset_requested(void);
SIM_API uint32_t sim_main_passes(void);
SIM_API uint32_t sim_blocks_done(void);

/* internal to the sim */
void sim_advance(uint64_t cycles);
void sim_advance_isr(uint64_t cycles);
extern uint64_t sim_cycles;
uint32_t sim_budget_cycles(void);
void sim_audio_boundary(void);       /* one 64-frame block boundary (called by the core) */
double sim_next_block_cycle(void);
void sim_audio_isr_done_hook(void);
void sim_rhythm_100us(void);
void sim_tick_100us(void);           /* input scan + ADC (sim_input.c / sim_misc.c) */

/* ---- audio (sim_audio.c) ---- */
typedef void (*sim_block_hook_t)(uint32_t index, uint32_t cycles, int late, uint32_t mainPasses);
extern sim_block_hook_t sim_block_hook;
SIM_API void sim_audio_get_stats(uint32_t out[8]);
SIM_API void sim_audio_peak_reset(void);

/* ---- display (sim_display.c) ---- */
SIM_API const uint16_t *sim_display_pixels(void);   /* 128x160 RGB565 as the panel holds it */
SIM_API void sim_display_logical(uint16_t out[SIM_DISPLAY_W * SIM_DISPLAY_H]);  /* upright, 160 wide x 128 high */
SIM_API uint32_t sim_display_frames(void);
SIM_API int sim_display_on(void);

/* ---- input (sim_input.c) ---- */
SIM_API void sim_button(int button, int down);       /* gp100_button_id_t */
SIM_API void sim_encoder_step(int encoder, int steps); /* +-: quadrature steps through the real scanner */
SIM_API void sim_encoder_step_ex(int encoder, int steps, int interval_ticks);
SIM_API void sim_expression(int value12);            /* ADC counts 0..4095 */
SIM_API void sim_footswitch_pair(int a, int b);

/* ---- flash (sim_flash.c) ---- */
int sim_flash_open(const char *path);
SIM_API const uint8_t *sim_flash_base(void);
SIM_API uint32_t sim_flash_erase_count(void);
SIM_API uint32_t sim_flash_program_count(void);

/* ---- performance model (sim_perf.c) ---- */
SIM_API int sim_perf_set(const char *name, double value);
SIM_API double sim_perf_get(const char *name);
SIM_API const char *sim_perf_param_name(int index);
SIM_API void sim_perf_reset_defaults(void);
SIM_API void sim_perf_set_cost(int family, int algo, double units);
SIM_API int sim_perf_last_chain(int *family, int *algo, double *cycles, int max);
SIM_API double sim_perf_last_usb_share(void);
SIM_API uint32_t sim_effect_state_bytes(int family, int algo);

/* ---- usb / midi (sim_usb.c) ---- */
SIM_API void sim_midi_in(const uint8_t *data, size_t length);              /* bytes into the USB MIDI path */
SIM_API size_t sim_midi_out(uint8_t *buffer, size_t capacity);             /* next SysEx message the pedal sent */
SIM_API void sim_usb_audio_set(int on);
void sim_usb_audio_flag(int on);

#endif
double sim_cpu_hz(void);
SIM_API void sim_set_cpu_hz(double hz);
