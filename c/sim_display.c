/* Panel: replaces display/display_transport.c and gp100_display.c. The firmware renders into its framebuffer pair and
 * sends RGB565 through the transfer hook; here the pixels go into a 128x160 "panel memory" that the front end reads.
 * A full-frame transfer takes 33 ms on the pedal (10 MHz SPI), charged to virtual time. */
#include "sim.h"
#include "board/board.h"
#include "display/display_transport.h"
#include "display/gp100_display.h"
#include <string.h>

static uint16_t s_render[SIM_DISPLAY_W * SIM_DISPLAY_H];
static uint16_t s_transfer[SIM_DISPLAY_W * SIM_DISPLAY_H];
static uint16_t s_panel[SIM_DISPLAY_W * SIM_DISPLAY_H];
static uint16_t s_x0, s_x1, s_y0, s_y1, s_cx, s_cy;
static uint32_t s_frames;
static bool s_enabled;

const uint16_t *sim_display_pixels(void) { return s_panel; }
/* upright 160x128 picture (row-major, width 160): memory is the picture rotated clockwise by 90 degrees */
void sim_display_logical(uint16_t out[SIM_DISPLAY_W * SIM_DISPLAY_H])
{
    for (unsigned my = 0; my < SIM_DISPLAY_H; ++my)
        for (unsigned mx = 0; mx < SIM_DISPLAY_W; ++mx)
            out[(SIM_DISPLAY_W - 1u - mx) * SIM_DISPLAY_H + my] = s_panel[my * SIM_DISPLAY_W + mx];
}
uint32_t sim_display_frames(void) { return s_frames; }
int sim_display_on(void) { return s_enabled; }

void GP100_DisplaySetEnabled(bool enabled) { s_enabled = enabled; }
status_t GP100_DisplayInitialize(void) { memset(s_panel, 0, sizeof(s_panel)); return kStatus_Success; }

static void hook_clean(void *c, const void *a, size_t n) { (void)c; (void)a; (void)n; }
static bool hook_window(void *c, uint16_t x0, uint16_t x1, uint16_t y0, uint16_t y1)
{
    (void)c;
    if (x1 >= SIM_DISPLAY_W || y1 >= SIM_DISPLAY_H || x0 > x1 || y0 > y1) return false;
    s_x0 = x0; s_x1 = x1; s_y0 = y0; s_y1 = y1; s_cx = x0; s_cy = y0;
    return true;
}
static bool hook_transfer(void *c, const uint16_t *pixels, size_t count)
{
    (void)c;
    for (size_t i = 0; i < count; ++i)
    {
        s_panel[(size_t)s_cy * SIM_DISPLAY_W + s_cx] = pixels[i];
        if (++s_cx > s_x1) { s_cx = s_x0; if (++s_cy > s_y1) s_cy = s_y0; }
    }
    ++s_frames;
    /* 16 bits per pixel at 10 MHz; the CPU waits, interrupts keep running */
    sim_advance((uint64_t)((double)count * 16.0 / 10e6 * sim_cpu_hz()));
    return true;
}

void GP100_DisplayTransportGetHooks(gp100_display_hooks_t *h)
{
    if (!h) return;
    h->context = NULL; h->clean_data_cache = hook_clean; h->set_window = hook_window; h->transfer_rgb565_blocking = hook_transfer;
}
void GP100_DisplayTransportGetFramebuffer(gp100_display_framebuffer_t *fb)
{
    if (!fb) return;
    fb->render_pixels = s_render; fb->transfer_pixels = s_transfer; fb->dirty = false;
}
