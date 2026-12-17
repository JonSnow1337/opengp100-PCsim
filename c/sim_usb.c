/* USB (MIDI SysEx bytes + audio flag), MIDI input queue, tuner, stock-recovery and board stubs.
 * USB audio itself is only a load in the perf model: nothing is transferred. */
#include "sim.h"
#include "board/board.h"
#include "board/input/tuner_capture.h"
#include "board/stock_recovery.h"
#include "protocol/midi/midi_input.h"
#include "protocol/usb/usb_device_adapter.h"
#include <stdatomic.h>
#include <string.h>

/* ---- MIDI byte queue: what usb_device_adapter pushes after unpacking USB-MIDI ---- */
#define MIDI_Q 8192u
static uint8_t s_midiIn[MIDI_Q];
static _Atomic uint32_t s_midiHead, s_midiTail;
static uint32_t s_midiReceived, s_midiDropped;
static bool s_midiRunning;

bool GP100_MidiInputStart(void) { s_midiRunning = true; return true; }
void GP100_MidiInputStop(void) { s_midiRunning = false; }
bool GP100_MidiInputIsRunning(void) { return s_midiRunning; }
bool GP100_MidiInputPush(uint8_t byte)
{
    uint32_t next = (s_midiHead + 1u) % MIDI_Q;
    if (next == s_midiTail) { ++s_midiDropped; return false; }
    s_midiIn[s_midiHead] = byte; s_midiHead = next; ++s_midiReceived;
    return true;
}
bool GP100_MidiInputPop(uint8_t *byte)
{
    if (s_midiTail == s_midiHead) return false;
    *byte = s_midiIn[s_midiTail]; s_midiTail = (s_midiTail + 1u) % MIDI_Q;
    return true;
}
uint32_t GP100_MidiInputReceived(void) { return s_midiReceived; }
uint32_t GP100_MidiInputDropped(void) { return s_midiDropped; }
uint32_t GP100_MidiInputErrors(void) { return 0u; }

void sim_midi_in(const uint8_t *data, size_t length) { for (size_t i = 0; i < length; ++i) (void)GP100_MidiInputPush(data[i]); }

/* ---- SysEx out: one message per GP100_USB_MidiWrite ---- */
#define OUT_MAX 64u
#define MSG_MAX 4096u
static uint8_t s_out[OUT_MAX][MSG_MAX];
static size_t s_outLen[OUT_MAX];
static _Atomic uint32_t s_outHead, s_outTail;
static gp100_usb_device_status_t s_usb;
static int s_usbHostWants;       /* what the (simulated) host asks for; refused streams never start, like the real adapter */
static bool s_usbRefused;
static int s_usbHostStreaming;   /* the host streams USB audio (sim_usb_audio_set); the firmware's DSP limit follows it */

bool GP100_USB_DeviceInitialize(void) { s_usb.initialized = s_usb.attached = true; s_usb.configuration = 1u; s_usb.speed = 2u; return true; }
void GP100_USB_DeviceStop(void) { s_usb.initialized = false; }
void GP100_USB_DeviceGetStatus(gp100_usb_device_status_t *st) { if (st) { *st = s_usb; st->audio_refused = s_usbRefused; st->audio_streaming = s_usbHostStreaming != 0; } }
bool GP100_USB_SetAudioLevels(int16_t monitorLevelDb, int16_t recordLevelDb) { (void)monitorLevelDb; (void)recordLevelDb; return true; }
void GP100_USB_SetAudioActive(bool active) { s_usb.audio_active = active; }
bool GP100_USB_PlaybackRead(int32_t *interleavedStereo, size_t frameCount)
{
    (void)interleavedStereo; (void)frameCount;
    return false;                       /* no host audio is sent to the pedal in the sim */
}
bool GP100_USB_CaptureWrite(const int32_t *interleavedStereo, size_t frameCount) { (void)interleavedStereo; (void)frameCount; return true; }
bool GP100_USB_MidiCanWrite(void) { return ((s_outHead + 1u) % OUT_MAX) != s_outTail; }
bool GP100_USB_MidiWrite(const uint8_t *message, size_t length)
{
    if (!GP100_USB_MidiCanWrite() || length > MSG_MAX) return false;
    memcpy(s_out[s_outHead], message, length);
    s_outLen[s_outHead] = length;
    s_outHead = (s_outHead + 1u) % OUT_MAX;
    ++s_usb.midi_in_packets;
    return true;
}
size_t sim_midi_out(uint8_t *buffer, size_t capacity)
{
    if (s_outTail == s_outHead) return 0u;
    size_t n = s_outLen[s_outTail];
    if (n > capacity) return 0u;
    memcpy(buffer, s_out[s_outTail], n);
    s_outTail = (s_outTail + 1u) % OUT_MAX;
    return n;
}
void GP100_USB_SetAudioRefused(bool refused) { s_usbRefused = refused; }   /* a stream that runs keeps running; the host does not retry */
int sim_usb_refused(void) { return s_usbRefused; }
void sim_usb_audio_flag(int on)
{
    s_usb.audio_active = on != 0;
    s_usbHostWants = on != 0;
    if (!on) s_usbHostStreaming = 0;
    else if (!s_usbRefused) s_usbHostStreaming = 1;      /* a new stream is refused while the sound card is off */
}

/* ---- tuner capture: rising zero crossings of the guitar input (left channel), like the pedal's edge timer.
 * Crossing times are interpolated inside the sample; intervals are in 48 MHz ticks, newest first. ---- */
static bool s_tunerRunning;
static uint32_t s_tunerIv[GP100_TUNER_FACTORY_INTERVAL_COUNT];
static unsigned s_tunerCount;
static uint32_t s_tunerEdges;
static uint64_t s_tunerSample, s_tunerLastEdgeSample;
static double s_tunerLastEdge = -1.0, s_tunerPeak;
static int32_t s_tunerPrev;
static bool s_tunerArmed;
void sim_tuner_feed(const int32_t *block, unsigned frames, unsigned channels)
{
    const double ticks = 48000000.0 / SIM_SAMPLE_RATE;
    for (unsigned i = 0; i < frames; ++i, ++s_tunerSample) {
        int32_t x = block[i * channels];
        double a = x < 0 ? -(double)x : (double)x;
        s_tunerPeak = a > s_tunerPeak ? a : s_tunerPeak * 0.9995;
        double thr = s_tunerPeak * 0.3;
        if (s_tunerPeak < 20000.0) { s_tunerArmed = false; s_tunerLastEdge = -1.0; s_tunerPrev = x; continue; }  /* silence */
        if (x < -thr) s_tunerArmed = true;
        if (s_tunerArmed && s_tunerPrev < 0 && x >= 0) {
            double t = (double)s_tunerSample - 1.0 + (double)-s_tunerPrev / (double)(x - s_tunerPrev);
            if (s_tunerLastEdge >= 0.0) {
                memmove(&s_tunerIv[1], &s_tunerIv[0], sizeof(s_tunerIv) - sizeof(s_tunerIv[0]));
                s_tunerIv[0] = (uint32_t)((t - s_tunerLastEdge) * ticks + 0.5);
                if (s_tunerCount < GP100_TUNER_FACTORY_INTERVAL_COUNT) ++s_tunerCount;
            }
            s_tunerLastEdge = t;
            s_tunerLastEdgeSample = s_tunerSample;
            ++s_tunerEdges;
            s_tunerArmed = false;
        }
        s_tunerPrev = x;
    }
}
void GP100_TunerCaptureInit(void) {}
bool GP100_TunerCaptureStart(void) { s_tunerRunning = true; s_tunerCount = 0; s_tunerLastEdge = -1.0; return true; }
void GP100_TunerCaptureStop(void) { s_tunerRunning = false; }
bool GP100_TunerCaptureIsRunning(void) { return s_tunerRunning; }
bool GP100_TunerCaptureReadIntervals(uint32_t intervals[GP100_TUNER_FACTORY_INTERVAL_COUNT], uint32_t *sequence)
{
    *sequence = s_tunerEdges;
    if (!s_tunerRunning || s_tunerCount < GP100_TUNER_FACTORY_INTERVAL_COUNT ||
        s_tunerSample - s_tunerLastEdgeSample > SIM_SAMPLE_RATE / 10u) return false;
    memcpy(intervals, s_tunerIv, sizeof(s_tunerIv));
    return true;
}
uint32_t GP100_TunerCaptureClockHz(void) { return 468750u; }

/* ---- recovery: the bootloader is not simulated ---- */
bool GP100_StockRecoveryAvailable(void) { return false; }
bool GP100_StockRecoveryReadDeviceRecord(uint8_t record[GP100_DEVICE_RECORD_SIZE]) { (void)record; return false; }
void GP100_StockRecoveryEnter(void) { sim_system_reset(); }
void GP100_ResetAfterUserRestore(void) { sim_system_reset(); }
