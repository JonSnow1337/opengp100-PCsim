/* gp100sim-cli: headless run. WAV in -> firmware -> WAV out, scripted input, screenshots, per-block CSV.
 *   gp100sim-cli --flash F [--in di.wav] [--out out.wav] [--script steps.txt] [--screens DIR] [--perf perf.csv]
 *                [--seconds N] [--scale N] [--gain-db N] [--usb-audio] [--set param=value]...
 * Script lines:  t=2.0 click PARA | press X | release X | hold X 1.5 | turn QUICK_1 +5 [interval] | sysex HEX
 *                | expression N | screenshot [name] | usb on|off | stats | midi-out [name]      (# comments) */
#include "sim.h"
#include <ctype.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---------- WAV ---------- */
typedef struct { float *data; size_t frames; } wav_t;       /* stereo float */
static uint32_t rd32(const uint8_t *p) { return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24); }
static uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }

static int wav_read(const char *path, wav_t *w)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    uint8_t *b = malloc((size_t)n);
    if (fread(b, 1, (size_t)n, f) != (size_t)n) { fclose(f); free(b); return -1; }
    fclose(f);
    if (n < 44 || memcmp(b, "RIFF", 4) || memcmp(b + 8, "WAVE", 4)) { free(b); return -2; }
    int fmt = 0, ch = 0, bits = 0; uint32_t rate = 0; const uint8_t *dat = NULL; uint32_t dlen = 0;
    for (long o = 12; o + 8 <= n;)
    {
        uint32_t len = rd32(b + o + 4);
        if (!memcmp(b + o, "fmt ", 4)) { fmt = rd16(b + o + 8); ch = rd16(b + o + 10); rate = rd32(b + o + 12); bits = rd16(b + o + 22);
            if (fmt == 0xFFFE) fmt = rd16(b + o + 8 + 24); }
        if (!memcmp(b + o, "data", 4)) { dat = b + o + 8; dlen = len; if (o + 8 + dlen > (uint32_t)n) dlen = (uint32_t)(n - o - 8); break; }
        o += 8 + len + (len & 1);
    }
    if (!dat || ch < 1 || ch > 2 || !(fmt == 1 || fmt == 3)) { free(b); return -3; }
    size_t bytes = (size_t)bits / 8u, srcFrames = dlen / (bytes * (size_t)ch);
    double ratio = (double)rate / 44100.0;
    size_t frames = (size_t)((double)srcFrames / ratio);
    w->data = calloc(frames * 2u + 2u, sizeof(float));
    w->frames = frames;
    for (size_t i = 0; i < frames; ++i)
    {
        double pos = (double)i * ratio; size_t i0 = (size_t)pos; double fr = pos - (double)i0;
        for (int c = 0; c < 2; ++c)
        {
            float v[2] = {0, 0};
            for (int k = 0; k < 2; ++k)
            {
                size_t idx = i0 + (size_t)k; if (idx >= srcFrames) idx = srcFrames - 1u;
                const uint8_t *p = dat + (idx * (size_t)ch + (size_t)(c < ch ? c : 0)) * bytes;
                float s;
                if (fmt == 3 && bits == 32) { float x; memcpy(&x, p, 4); s = x; }
                else if (bits == 16) s = (int16_t)rd16(p) / 32768.0f;
                else if (bits == 24) s = ((int32_t)((uint32_t)p[0] << 8 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 24)) / 2147483648.0f;
                else if (bits == 32) s = (int32_t)rd32(p) / 2147483648.0f;
                else s = (p[0] - 128) / 128.0f;
                v[k] = s;
            }
            w->data[i * 2u + (size_t)c] = (float)(v[0] * (1.0 - fr) + v[1] * fr);
        }
    }
    free(b);
    return 0;
}

static void wput32(FILE *f, uint32_t v) { fputc(v & 255, f); fputc((v >> 8) & 255, f); fputc((v >> 16) & 255, f); fputc((int)(v >> 24), f); }
static void wput16(FILE *f, uint16_t v) { fputc(v & 255, f); fputc(v >> 8, f); }
static int wav_write24(const char *path, const int32_t *pcm24, size_t samples)
{
    FILE *f = fopen(path, "wb");
    if (!f) return -1;
    uint32_t bytes = (uint32_t)(samples * 3u);
    fwrite("RIFF", 1, 4, f); wput32(f, 36u + bytes); fwrite("WAVEfmt ", 1, 8, f); wput32(f, 16u); wput16(f, 1u); wput16(f, 2u);
    wput32(f, 44100u); wput32(f, 44100u * 6u); wput16(f, 6u); wput16(f, 24u); fwrite("data", 1, 4, f); wput32(f, bytes);
    for (size_t i = 0; i < samples; ++i) { int32_t v = pcm24[i]; fputc(v & 255, f); fputc((v >> 8) & 255, f); fputc((v >> 16) & 255, f); }
    fclose(f);
    return 0;
}

/* ---------- PNG (stored deflate blocks, no compression library) ---------- */
static uint32_t crc_table[256];
static void crc_init(void) { for (uint32_t n = 0; n < 256; ++n) { uint32_t c = n; for (int k = 0; k < 8; ++k) c = c & 1 ? 0xEDB88320u ^ (c >> 1) : c >> 1; crc_table[n] = c; } }
static uint32_t crc_upd(uint32_t crc, const uint8_t *p, size_t n) { for (size_t i = 0; i < n; ++i) crc = crc_table[(crc ^ p[i]) & 255] ^ (crc >> 8); return crc; }
static void be32(uint8_t *p, uint32_t v) { p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
static void chunk(FILE *f, const char *type, const uint8_t *data, size_t n)
{
    uint8_t h[8]; be32(h, (uint32_t)n); memcpy(h + 4, type, 4); fwrite(h, 1, 8, f);
    if (n) fwrite(data, 1, n, f);
    uint32_t c = crc_upd(0xFFFFFFFFu, (const uint8_t *)type, 4);
    if (n) c = crc_upd(c, data, n);
    c ^= 0xFFFFFFFFu; uint8_t t[4]; be32(t, c); fwrite(t, 1, 4, f);
}
int png_write_rgb(const char *path, const uint8_t *rgb, unsigned w, unsigned h)
{
    crc_init();
    size_t rowBytes = (size_t)w * 3u + 1u, raw = rowBytes * h;
    uint8_t *img = malloc(raw);
    for (unsigned y = 0; y < h; ++y) { img[y * rowBytes] = 0; memcpy(img + y * rowBytes + 1, rgb + (size_t)y * w * 3u, (size_t)w * 3u); }
    size_t nblocks = (raw + 65534u) / 65535u, zlen = 2u + raw + nblocks * 5u + 4u;
    uint8_t *z = malloc(zlen); size_t o = 0; z[o++] = 0x78; z[o++] = 0x01;
    uint32_t a = 1, b = 0;
    for (size_t i = 0; i < raw; ++i) { a = (a + img[i]) % 65521u; b = (b + a) % 65521u; }
    for (size_t pos = 0; pos < raw;)
    {
        size_t n = raw - pos > 65535u ? 65535u : raw - pos;
        z[o++] = (pos + n == raw); z[o++] = (uint8_t)n; z[o++] = (uint8_t)(n >> 8); z[o++] = (uint8_t)~n; z[o++] = (uint8_t)(~n >> 8);
        memcpy(z + o, img + pos, n); o += n; pos += n;
    }
    be32(z + o, (b << 16) | a); o += 4;
    FILE *f = fopen(path, "wb");
    if (!f) { free(img); free(z); return -1; }
    static const uint8_t sig[8] = {137, 80, 78, 71, 13, 10, 26, 10};
    fwrite(sig, 1, 8, f);
    uint8_t ihdr[13]; be32(ihdr, w); be32(ihdr + 4, h); ihdr[8] = 8; ihdr[9] = 2; ihdr[10] = ihdr[11] = ihdr[12] = 0;
    chunk(f, "IHDR", ihdr, 13); chunk(f, "IDAT", z, o); chunk(f, "IEND", NULL, 0);
    fclose(f); free(img); free(z);
    return 0;
}

static int screenshot(const char *path, int scale)
{
    /* The panel is mounted rotated: the firmware draws counter-clockwise into 128x160 memory, so rotate it back to the
     * upright 160x128 picture the pedal shows. */
    uint16_t up[SIM_DISPLAY_W * SIM_DISPLAY_H];
    sim_display_logical(up);
    const uint16_t *px = up;
    unsigned w = SIM_DISPLAY_H * (unsigned)scale, h = SIM_DISPLAY_W * (unsigned)scale;
    uint8_t *rgb = malloc((size_t)w * h * 3u);
    for (unsigned y = 0; y < h; ++y)
        for (unsigned x = 0; x < w; ++x)
        {
            uint16_t p = px[(y / (unsigned)scale) * SIM_DISPLAY_H + x / (unsigned)scale];
            uint8_t *d = rgb + ((size_t)y * w + x) * 3u;
            d[0] = (uint8_t)(((p >> 11) & 31u) * 255u / 31u); d[1] = (uint8_t)(((p >> 5) & 63u) * 255u / 63u); d[2] = (uint8_t)((p & 31u) * 255u / 31u);
        }
    int r = png_write_rgb(path, rgb, w, h);
    free(rgb);
    return r;
}

/* ---------- audio I/O ---------- */
static wav_t s_in;
static float s_gain = 1.0f;
static size_t s_inPos;
static int32_t *s_out; static size_t s_outLen, s_outCap;
static void read_block(void *u, int32_t b[SIM_BLOCK_SAMPLES])
{
    (void)u;
    for (unsigned i = 0; i < SIM_BLOCK_FRAMES; ++i)
    {
        for (unsigned c = 0; c < 2; ++c)
        {
            float v = s_in.data && s_inPos < s_in.frames ? s_in.data[s_inPos * 2u + c] * s_gain : 0.0f;
            long q = lrintf(v * 8388607.0f); if (q > 8388607) q = 8388607; if (q < -8388608) q = -8388608;
            b[i * 2u + c] = (int32_t)q;
        }
        ++s_inPos;
    }
}
static void write_block(void *u, const int32_t b[SIM_BLOCK_SAMPLES])
{
    (void)u;
    if (s_outLen + SIM_BLOCK_SAMPLES > s_outCap) { s_outCap = s_outCap ? s_outCap * 2u : 1u << 20; s_out = realloc(s_out, s_outCap * sizeof(int32_t)); }
    memcpy(s_out + s_outLen, b, SIM_BLOCK_SAMPLES * sizeof(int32_t));
    s_outLen += SIM_BLOCK_SAMPLES;
}

/* ---------- per-block CSV ---------- */
static FILE *s_perf;
static void block_hook(uint32_t idx, uint32_t cycles, int late, uint32_t passes)
{
    fprintf(s_perf, "%u,%.6f,%u,%d,%u\n", idx, sim_now_seconds(), cycles, late, passes);
}

/* ---------- script ---------- */
typedef struct { double t; char line[1024]; } step_t;
static int cmp_step(const void *a, const void *b) { double d = ((const step_t *)a)->t - ((const step_t *)b)->t; return d < 0 ? -1 : d > 0; }
static int button_id(const char *n)
{
    static const char *names[] = {"FOOTSWITCH_MINUS", "FOOTSWITCH_PLUS", "GLOBAL", "DRUM", "EXIT", "EDIT", "SAVE", "PARA"};
    static const char *alias[] = {"FS1", "FS2"};
    for (int i = 0; i < 8; ++i) if (!strcmp(n, names[i])) return i;
    for (int i = 0; i < 2; ++i) if (!strcmp(n, alias[i])) return i;
    return -1;
}
static int encoder_id(const char *n)
{
    static const char *names[] = {"QUICK_1", "QUICK_2", "QUICK_3", "PARA"};
    for (int i = 0; i < 4; ++i) if (!strcmp(n, names[i])) return i;
    return -1;
}

typedef struct { double t; int button; int down; } release_t;
static release_t s_rel[256]; static int s_relN;
static const char *s_screens = "."; static int s_scale = 2; static double s_t0;

static void print_stats(void)
{
    uint32_t s[8]; sim_audio_get_stats(s);
    printf("t=%.3fs budget=%u last=%u peak=%u (%.1f%%) over=%u late=%u blocks=%u main_passes=%u flash_erase=%u prog=%u\n",
           sim_now_seconds(), s[0], s[1], s[2], s[0] ? 100.0 * s[2] / s[0] : 0.0, s[3], s[4], s[5], sim_main_passes(),
           sim_flash_erase_count(), sim_flash_program_count());
}

static void do_step(const char *line)
{
    char cmd[64] = "", a1[256] = "", a2[64] = "", a3[64] = "";
    sscanf(line, "%63s %255s %63s %63s", cmd, a1, a2, a3);
    if (!strcmp(cmd, "press") || !strcmp(cmd, "click") || !strcmp(cmd, "release") || !strcmp(cmd, "hold"))
    {
        int b = button_id(a1);
        if (b < 0) { fprintf(stderr, "script: unknown button %s\n", a1); return; }
        if (!strcmp(cmd, "release")) { sim_button(b, 0); return; }
        sim_button(b, 1);
        double dur = !strcmp(cmd, "click") ? 0.12 : !strcmp(cmd, "hold") ? atof(a2) : -1.0;
        if (dur > 0 && s_relN < 256) s_rel[s_relN++] = (release_t){sim_now_seconds() + dur, b, 0};
    }
    else if (!strcmp(cmd, "turn"))
    {
        int e = encoder_id(a1);
        if (e < 0) { fprintf(stderr, "script: unknown encoder %s\n", a1); return; }
        sim_encoder_step_ex(e, atoi(a2), a3[0] ? atoi(a3) : 1100);
    }
    else if (!strcmp(cmd, "expression")) sim_expression(atoi(a1));
    else if (!strcmp(cmd, "usb")) sim_usb_audio_set(!strcmp(a1, "on"));
    else if (!strcmp(cmd, "stats")) print_stats();
    else if (!strcmp(cmd, "screenshot"))
    {
        char path[1024]; static int n;
        if (a1[0]) snprintf(path, sizeof(path), "%s/%s.png", s_screens, a1); else snprintf(path, sizeof(path), "%s/shot_%02d.png", s_screens, n++);
        if (screenshot(path, s_scale) == 0) printf("screenshot %s (t=%.2f)\n", path, sim_now_seconds());
    }
    else if (!strcmp(cmd, "sysex"))
    {
        const char *p = line + (strstr(line, "sysex") - line) + 5; uint8_t buf[4096]; size_t n = 0; unsigned v;
        while (*p) { while (*p == ' ') ++p; if (!*p) break; if (sscanf(p, "%2x", &v) != 1) break; buf[n++] = (uint8_t)v; p += 2; }
        sim_midi_in(buf, n);
    }
    else if (!strcmp(cmd, "midi-out"))
    {
        uint8_t buf[4096]; size_t n;
        while ((n = sim_midi_out(buf, sizeof(buf))) != 0u) { printf("midi-out %zu:", n); for (size_t i = 0; i < n && i < 64; ++i) printf(" %02x", buf[i]); printf("\n"); }
    }
    else if (cmd[0]) fprintf(stderr, "script: unknown command '%s'\n", cmd);
}

static void run_to(double t)       /* t counts from the end of the firmware's startup */
{
    t += s_t0;
    for (;;)
    {
        int next = -1; double nt = t;
        for (int i = 0; i < s_relN; ++i) if (s_rel[i].t < nt) { nt = s_rel[i].t; next = i; }
        double now = sim_now_seconds();
        if (nt > now) sim_run_seconds(nt - now);
        if (next < 0) return;
        sim_button(s_rel[next].button, 0);
        s_rel[next] = s_rel[--s_relN];
    }
}

int main(int argc, char **argv)
{
    const char *flash = NULL, *inWav = NULL, *outWav = NULL, *script = NULL, *perf = NULL;
    double seconds = 0.0; int usbAudio = 0;
    for (int i = 1; i < argc; ++i)
    {
        const char *a = argv[i];
        if (!strcmp(a, "--flash") && i + 1 < argc) flash = argv[++i];
        else if (!strcmp(a, "--in") && i + 1 < argc) inWav = argv[++i];
        else if (!strcmp(a, "--out") && i + 1 < argc) outWav = argv[++i];
        else if (!strcmp(a, "--script") && i + 1 < argc) script = argv[++i];
        else if (!strcmp(a, "--screens") && i + 1 < argc) s_screens = argv[++i];
        else if (!strcmp(a, "--perf") && i + 1 < argc) perf = argv[++i];
        else if (!strcmp(a, "--seconds") && i + 1 < argc) seconds = atof(argv[++i]);
        else if (!strcmp(a, "--scale") && i + 1 < argc) s_scale = atoi(argv[++i]);
        else if (!strcmp(a, "--gain-db") && i + 1 < argc) s_gain = powf(10.0f, (float)atof(argv[++i]) / 20.0f);
        else if (!strcmp(a, "--usb-audio")) usbAudio = 1;
        else if (!strcmp(a, "--set") && i + 1 < argc)
        {
            char *eq = strchr(argv[++i], '=');
            if (!eq) { fprintf(stderr, "--set name=value\n"); return 2; }
            *eq = 0;
            if (sim_perf_set(argv[i], atof(eq + 1)) != 0) { fprintf(stderr, "unknown model parameter %s\n", argv[i]); return 2; }
        }
        else { fprintf(stderr, "usage: gp100sim-cli --flash F [--in wav] [--out wav] [--script f] [--screens dir] [--perf csv] [--seconds N] [--scale N] [--gain-db N] [--usb-audio] [--set param=value]\n"); return 2; }
    }
    if (!flash) { fprintf(stderr, "--flash is required\n"); return 2; }
    int r = sim_init(flash, 0);
    if (r) { fprintf(stderr, "cannot open flash image %s (%d); it must be an 8 MB file\n", flash, r); return 1; }
    if (inWav && wav_read(inWav, &s_in) != 0) { fprintf(stderr, "cannot read WAV %s\n", inWav); return 1; }
    sim_io_t io = {NULL, read_block, write_block};
    sim_set_io(&io);
    if (perf) { s_perf = fopen(perf, "w"); if (!s_perf) return 1; fprintf(s_perf, "block,time_s,cycles,late,main_passes\n"); sim_block_hook = block_hook; }
    step_t *steps = NULL; size_t nsteps = 0;
    if (script)
    {
        FILE *f = fopen(script, "r"); char ln[1024];
        if (!f) { fprintf(stderr, "cannot read script %s\n", script); return 1; }
        while (fgets(ln, sizeof(ln), f))
        {
            char *p = ln; while (isspace((unsigned char)*p)) ++p;
            if (*p == '#' || !*p) continue;
            if (strncmp(p, "t=", 2)) { fprintf(stderr, "script: line must start with t=: %s", ln); continue; }
            steps = realloc(steps, (nsteps + 1u) * sizeof(step_t));
            steps[nsteps].t = atof(p + 2);
            while (*p && !isspace((unsigned char)*p)) ++p;
            while (isspace((unsigned char)*p)) ++p;
            size_t l = strlen(p); while (l && (p[l - 1] == '\n' || p[l - 1] == '\r')) p[--l] = 0;
            snprintf(steps[nsteps].line, sizeof(steps[nsteps].line), "%s", p);
            ++nsteps;
        }
        fclose(f);
        qsort(steps, nsteps, sizeof(step_t), cmp_step);
    }
    if (usbAudio) sim_usb_audio_set(1);
    int fault = sim_boot();
    if (fault) { fprintf(stderr, "firmware startup fault %d\n", fault); }
    s_t0 = sim_now_seconds();
    double end = seconds;
    if (end <= 0.0) end = nsteps ? steps[nsteps - 1].t + 1.0 : (s_in.data ? (double)s_in.frames / 44100.0 : 3.0);
    for (size_t i = 0; i < nsteps && !sim_reset_requested(); ++i) { run_to(steps[i].t); do_step(steps[i].line); }
    run_to(end);
    if (sim_reset_requested()) printf("firmware requested a reset at t=%.2fs (not simulated)\n", sim_now_seconds());
    print_stats();
    if (outWav && wav_write24(outWav, s_out, s_outLen) != 0) { fprintf(stderr, "cannot write %s\n", outWav); return 1; }
    if (s_perf) fclose(s_perf);
    return fault ? 3 : 0;
}
