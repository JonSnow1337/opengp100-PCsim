/* Live mode: a miniaudio device (duplex or playback only) moves audio between the sound card and two lock-free rings;
 * the sim thread runs the firmware paced by the output ring (it waits while enough audio is queued), so the pedal clock
 * follows the sound card. Also: WAV loop as the guitar signal, input trim, meters, recording of the output.
 * miniaudio is public domain / MIT-0 (notice at the end of third_party/miniaudio.h). */
#define MA_NO_ENCODING
#define MA_NO_DECODING
#define MA_NO_GENERATION
#define MA_NO_RESOURCE_MANAGER
#define MA_NO_NODE_GRAPH
#define MA_NO_ENGINE
#define MINIAUDIO_IMPLEMENTATION
#include "third_party/miniaudio.h"
#include "sim.h"
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <time.h>
#endif

#define RING_FRAMES 8192u                    /* power of two */

typedef struct { float *data; _Atomic uint32_t head, tail; } ring_t;       /* stereo float frames; SPSC */
static ring_t s_inRing, s_outRing;
static ma_context s_ctx;
static ma_device s_dev;
static int s_ctxOk, s_devOk;
static ma_device_info *s_playInfo, *s_capInfo;
static ma_uint32 s_playCount, s_capCount;
static _Atomic int s_stop;
static _Atomic uint32_t s_underruns, s_overruns, s_starved;
static int s_source;                          /* 0 silence, 1 device, 2 loop */
static int s_inputMode;                       /* 0 left -> both, 1 right -> both, 2 stereo */
static _Atomic float s_trim = 1.0f, s_inPeak, s_outPeak;
static int s_targetBlocks = 8;                 /* blocks queued ahead of the sound card: sim thread wake-up jitter needs ~10 ms */
static float *s_loop; static size_t s_loopFrames, s_loopPos;
static float *s_rec; static size_t s_recFrames, s_recCap; static int s_recOn;
static int s_liveRunning;

static uint32_t ring_count(ring_t *r) { return atomic_load(&r->head) - atomic_load(&r->tail); }
static void ring_init(ring_t *r)
{
    if (!r->data) r->data = calloc(RING_FRAMES * 2u, sizeof(float));
    memset(r->data, 0, RING_FRAMES * 2u * sizeof(float));
    atomic_store(&r->head, 0); atomic_store(&r->tail, 0);
}
static void ring_push(ring_t *r, const float *frames, uint32_t n)
{
    uint32_t h = atomic_load(&r->head);
    for (uint32_t i = 0; i < n; ++i) { r->data[((h + i) & (RING_FRAMES - 1u)) * 2u] = frames[i * 2u]; r->data[((h + i) & (RING_FRAMES - 1u)) * 2u + 1u] = frames[i * 2u + 1u]; }
    atomic_store(&r->head, h + n);
}
static void ring_pop(ring_t *r, float *frames, uint32_t n)
{
    uint32_t t = atomic_load(&r->tail);
    for (uint32_t i = 0; i < n; ++i) { frames[i * 2u] = r->data[((t + i) & (RING_FRAMES - 1u)) * 2u]; frames[i * 2u + 1u] = r->data[((t + i) & (RING_FRAMES - 1u)) * 2u + 1u]; }
    atomic_store(&r->tail, t + n);
}
static void peak_update(_Atomic float *p, float v) { float old = atomic_load(p); while (v > old && !atomic_compare_exchange_weak(p, &old, v)) {} }

static void sleep_us(unsigned us)
{
#ifdef _WIN32
    Sleep(us >= 1000u ? us / 1000u : 1u);       /* Windows sleeps in ~1 ms steps at best; the ring has room for it */
#else
    struct timespec ts = {0, (long)us * 1000L};
    nanosleep(&ts, NULL);
#endif
}

/* ---- sound card thread ---- */
static void data_callback(ma_device *dev, void *out, const void *in, ma_uint32 frames)
{
    (void)dev;
    float *o = out;
    const float *i = in;
    if (i && s_source == 1)
    {
        float tmp[2 * 2048];
        for (ma_uint32 done = 0; done < frames;)
        {
            ma_uint32 n = frames - done > 2048u ? 2048u : frames - done;
            for (ma_uint32 k = 0; k < n; ++k)
            {
                float l = i[(done + k) * 2u], r = i[(done + k) * 2u + 1u];
                float m = s_inputMode == 0 ? l : s_inputMode == 1 ? r : 0.0f;
                tmp[k * 2u] = s_inputMode == 2 ? l : m;
                tmp[k * 2u + 1u] = s_inputMode == 2 ? r : m;
            }
            if (RING_FRAMES - ring_count(&s_inRing) >= n) ring_push(&s_inRing, tmp, n); else atomic_fetch_add(&s_overruns, 1);
            done += n;
        }
    }
    if (o)
    {
        if (ring_count(&s_outRing) >= frames) ring_pop(&s_outRing, o, frames);
        else { memset(o, 0, (size_t)frames * 2u * sizeof(float)); atomic_fetch_add(&s_underruns, 1); }
    }
}

SIM_API int sim_live_device_count(int playback)
{
    if (!s_ctxOk) return 0;
    return (int)(playback ? s_playCount : s_capCount);
}
SIM_API int sim_live_device_name(int playback, int index, char *buf, int cap)
{
    if (!s_ctxOk || index < 0 || (ma_uint32)index >= (playback ? s_playCount : s_capCount)) return -1;
    snprintf(buf, (size_t)cap, "%s", (playback ? s_playInfo : s_capInfo)[index].name);
    return 0;
}
SIM_API const char *sim_live_backend_name(void) { return s_ctxOk ? ma_get_backend_name(s_ctx.backend) : ""; }

/* backend: NULL/"" = automatic (WASAPI on Windows, Pulse/ALSA on Linux), "null" = no sound card (timer driven, for tests) */
SIM_API int sim_live_init(const char *backend)
{
    if (s_ctxOk) return 0;
    ma_backend list[1];
    ma_uint32 n = 0;
    if (backend && !strcmp(backend, "null")) list[n++] = ma_backend_null;
    if (ma_context_init(n ? list : NULL, n, NULL, &s_ctx) != MA_SUCCESS) return -1;
    s_ctxOk = 1;
    if (ma_context_get_devices(&s_ctx, &s_playInfo, &s_playCount, &s_capInfo, &s_capCount) != MA_SUCCESS) { s_playCount = s_capCount = 0; }
    return 0;
}

SIM_API int sim_live_open(int capture_index, int playback_index, int buffer_frames, int exclusive, int use_input)
{
    if (!s_ctxOk && sim_live_init(NULL)) return -1;
    if (s_devOk) { ma_device_uninit(&s_dev); s_devOk = 0; }
    ring_init(&s_inRing); ring_init(&s_outRing);
    atomic_store(&s_underruns, 0); atomic_store(&s_overruns, 0); atomic_store(&s_starved, 0);
    ma_device_config cfg = ma_device_config_init(use_input ? ma_device_type_duplex : ma_device_type_playback);
    cfg.sampleRate = SIM_SAMPLE_RATE;
    cfg.periodSizeInFrames = (ma_uint32)(buffer_frames > 0 ? buffer_frames : 128);
    cfg.playback.format = ma_format_f32; cfg.playback.channels = 2;
    cfg.capture.format = ma_format_f32; cfg.capture.channels = 2;
    cfg.dataCallback = data_callback;
    if (playback_index >= 0 && (ma_uint32)playback_index < s_playCount) cfg.playback.pDeviceID = &s_playInfo[playback_index].id;
    if (use_input && capture_index >= 0 && (ma_uint32)capture_index < s_capCount) cfg.capture.pDeviceID = &s_capInfo[capture_index].id;
    if (exclusive) { cfg.playback.shareMode = ma_share_mode_exclusive; cfg.capture.shareMode = ma_share_mode_exclusive; }
    if (ma_device_init(&s_ctx, &cfg, &s_dev) != MA_SUCCESS) return -2;
    s_devOk = 1;
    s_source = use_input ? 1 : s_source;
    /* the device takes a whole period at a time: queue at least that and two more blocks */
    {
        int need = (int)((s_dev.playback.internalPeriodSizeInFrames + SIM_BLOCK_FRAMES - 1u) / SIM_BLOCK_FRAMES) + 2;
        if (s_targetBlocks < need) s_targetBlocks = need;
    }
    return 0;
}
SIM_API int sim_live_start(void) { return s_devOk && ma_device_start(&s_dev) == MA_SUCCESS ? 0 : -1; }
SIM_API void sim_live_close(void)
{
    if (s_devOk) { ma_device_uninit(&s_dev); s_devOk = 0; }
}

SIM_API void sim_live_set_source(int source) { s_source = source; }               /* 0 silence, 1 device, 2 loop */
SIM_API void sim_live_set_input_mode(int mode) { s_inputMode = mode; }
SIM_API void sim_live_set_trim_db(float db) { atomic_store(&s_trim, powf(10.0f, db / 20.0f)); }
SIM_API void sim_live_set_target_blocks(int n) { s_targetBlocks = n < 1 ? 1 : n > 16 ? 16 : n; }
SIM_API void sim_live_set_loop(const float *stereo, size_t frames)
{
    float *copy = NULL;
    if (stereo && frames) { copy = malloc(frames * 2u * sizeof(float)); memcpy(copy, stereo, frames * 2u * sizeof(float)); }
    float *old = s_loop;
    s_loop = NULL; s_loopFrames = copy ? frames : 0u; s_loopPos = 0u; s_loop = copy;
    free(old);
}
SIM_API void sim_live_stats(uint32_t out[4], float peaks[2])
{
    out[0] = atomic_load(&s_underruns); out[1] = atomic_load(&s_overruns); out[2] = atomic_load(&s_starved); out[3] = ring_count(&s_outRing);
    peaks[0] = atomic_exchange(&s_inPeak, 0.0f); peaks[1] = atomic_exchange(&s_outPeak, 0.0f);
}

/* recording of the pedal's output */
SIM_API void sim_live_record_start(void) { free(s_rec); s_rec = NULL; s_recFrames = s_recCap = 0; s_recOn = 1; }
SIM_API int sim_live_record_stop(const char *path)
{
    s_recOn = 0;
    if (!path || !s_recFrames) return -1;
    FILE *f = fopen(path, "wb");
    if (!f) return -2;
    uint32_t bytes = (uint32_t)(s_recFrames * 6u);
    uint8_t h[44] = {'R','I','F','F',0,0,0,0,'W','A','V','E','f','m','t',' ',16,0,0,0,1,0,2,0,0x44,0xAC,0,0,0x88,0x58,0x02,0,6,0,24,0,'d','a','t','a'};
    uint32_t riff = 36u + bytes;
    memcpy(h + 4, &riff, 4); memcpy(h + 40, &bytes, 4);
    fwrite(h, 1, 44, f);
    for (size_t i = 0; i < s_recFrames * 2u; ++i)
    {
        float v = s_rec[i]; if (v > 1.0f) v = 1.0f; if (v < -1.0f) v = -1.0f;
        int32_t q = (int32_t)lrintf(v * 8388607.0f);
        uint8_t b[3] = {(uint8_t)q, (uint8_t)(q >> 8), (uint8_t)(q >> 16)};
        fwrite(b, 1, 3, f);
    }
    fclose(f);
    free(s_rec); s_rec = NULL; s_recFrames = s_recCap = 0;
    return 0;
}

/* ---- the sim thread's side: audio provider for sim_core ---- */
static void live_read(void *user, int32_t block[SIM_BLOCK_SAMPLES])
{
    (void)user;
    float f[SIM_BLOCK_SAMPLES];
    const float trim = atomic_load(&s_trim);
    if (s_source == 1)
    {
        if (ring_count(&s_inRing) >= SIM_BLOCK_FRAMES) ring_pop(&s_inRing, f, SIM_BLOCK_FRAMES);
        else { memset(f, 0, sizeof(f)); atomic_fetch_add(&s_starved, 1); }
    }
    else if (s_source == 2 && s_loop)
    {
        for (unsigned i = 0; i < SIM_BLOCK_FRAMES; ++i)
        {
            f[i * 2u] = s_loop[s_loopPos * 2u]; f[i * 2u + 1u] = s_loop[s_loopPos * 2u + 1u];
            if (++s_loopPos >= s_loopFrames) s_loopPos = 0u;
        }
    }
    else memset(f, 0, sizeof(f));
    float peak = 0.0f;
    for (unsigned i = 0; i < SIM_BLOCK_SAMPLES; ++i)
    {
        float v = f[i] * trim;
        peak = fmaxf(peak, fabsf(v));
        long q = lrintf(v * 8388607.0f);
        block[i] = (int32_t)(q > 8388607 ? 8388607 : q < -8388608 ? -8388608 : q);
    }
    peak_update(&s_inPeak, peak);
}

static void live_write(void *user, const int32_t block[SIM_BLOCK_SAMPLES])
{
    (void)user;
    float f[SIM_BLOCK_SAMPLES], peak = 0.0f;
    for (unsigned i = 0; i < SIM_BLOCK_SAMPLES; ++i) { f[i] = (float)block[i] / 8388608.0f; peak = fmaxf(peak, fabsf(f[i])); }
    peak_update(&s_outPeak, peak);
    if (s_recOn)
    {
        if (s_recFrames + SIM_BLOCK_FRAMES > s_recCap && s_recCap < 44100u * 60u * 10u)
        {
            s_recCap = s_recCap ? s_recCap * 2u : 44100u * 10u;
            s_rec = realloc(s_rec, s_recCap * 2u * sizeof(float));
        }
        if (s_rec && s_recFrames + SIM_BLOCK_FRAMES <= s_recCap) { memcpy(s_rec + s_recFrames * 2u, f, sizeof(f)); s_recFrames += SIM_BLOCK_FRAMES; }
    }
    /* pace: wait while the sound card has enough queued */
    while (!atomic_load(&s_stop) && ring_count(&s_outRing) >= (uint32_t)s_targetBlocks * SIM_BLOCK_FRAMES) sleep_us(200);
    if (RING_FRAMES - ring_count(&s_outRing) >= SIM_BLOCK_FRAMES) ring_push(&s_outRing, f, SIM_BLOCK_FRAMES);
}

/* Run the firmware until sim_live_stop_request(). Call from its own thread (ctypes releases the GIL). */
SIM_API void sim_live_run(void)
{
    sim_io_t io = {NULL, live_read, live_write};
    sim_set_io(&io);
    atomic_store(&s_stop, 0);
    s_liveRunning = 1;
    while (!atomic_load(&s_stop) && !sim_reset_requested())
        sim_run_cycles((uint64_t)(0.004 * sim_cpu_hz()));
    s_liveRunning = 0;
}
SIM_API void sim_live_stop_request(void) { atomic_store(&s_stop, 1); }
SIM_API int sim_live_is_running(void) { return s_liveRunning; }
