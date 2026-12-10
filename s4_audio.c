/*
 * s4_audio.c - the only program that talks to the Traktor Kontrol S4 MK1 over USB (no NI driver):
 * audio from Traktor to the S4 (headphones and master out) and, with --control-socket, the S4's controls
 * and LEDs for the MIDI bridge (s4_bridge.py). s4_service.py starts it; with --no-audio it does controls only.
 *
 *   Traktor --(BlackHole 16ch, channels 1-4)--> this program --(USB isochronous)--> S4
 *   S4 controls --(USB bulk)--> this program --(Unix socket)--> s4_bridge.py --(MIDI)--> Traktor (and back for LEDs)
 *
 * In Traktor (Preferences > Audio Setup / Output Routing): audio device "BlackHole 16ch", Internal mixing,
 * Output Master = channels 1/2, Output Monitor (headphone cue) = channels 3/4. Sample rate in Traktor and in
 * Audio MIDI Setup (BlackHole format) must equal --rate. S4 output: channels 1/2 = master, 3/4 = headphones.
 *
 * The S4 clock and the Mac clock differ slightly, so the audio goes through a ring buffer and a
 * drift-compensating resampler (s4_engine.h). The USB protocol is the one of the Linux snd-usb-caiaq driver.
 * This program claims the S4's USB interface; with --control-socket it also serves the S4's controls and
 * LEDs to the MIDI bridge (normally started together: python s4_service.py --audio). Needs macOS microphone
 * permission for the app that starts it, because BlackHole is an input device for CoreAudio.
 *
 * Build: ./build_audio.sh        Run: ./s4_audio [options]      Stop: Ctrl-C
 *   --rate 44100|48000   sample rate (default 44100)
 *   --device NAME        part of the CoreAudio device name (default "BlackHole")
 *   --offset N           first BlackHole channel used (0 = channel 1; default 0)
 *   --gain DB            gain applied before the S4 (default 0)
 *   --buffer-ms N        average ring buffer fill, trades latency for safety (default 8)
 *   --lead N             ms of output queued ahead on USB (default 12)
 *   --status N           print a status line every N seconds (default 5)
 *   --seconds N          run time (default 0 = until Ctrl-C)
 *   --test-source        no Traktor needed: 440 Hz on master, 660 Hz on headphones, -24 dBFS
 *   --no-restart         do not restart the USB audio when the S4 flags a fault
 *   --no-reset           do not re-enumerate the S4 at start (default: reset it, it keeps stale state
 *                        from earlier runs and a crashed run can leave it unresponsive)
 *   --control-socket P   also serve the S4's controls: the MIDI bridge (s4_service.py) connects to the
 *                        Unix socket P, receives the S4's input stream and sends LED writes. The S4's USB
 *                        interface can only be opened by one program, so this program owns it and the
 *                        bridge talks to it instead of to USB. This program then also exits when the
 *                        program that started it (the service) is gone.
 *   --no-audio           controls and LEDs only (needs --control-socket): no BlackHole, no microphone permission
 *   --wait               if the S4 is not plugged in, wait for it (checked every 2 s) instead of exiting with code 3
 * Exit codes: 0 stopped, 1 USB/device error (the service restarts it with a device reset), 2 bad option,
 *             3 S4 not found.
 */
#include <errno.h>
#include <fcntl.h>
#include <libusb.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include "s4_engine.h"
#ifdef __APPLE__
#include <CoreAudio/CoreAudio.h>
#include <CoreFoundation/CoreFoundation.h>
#include <pthread/qos.h>
#ifndef kAudioObjectPropertyElementMain
#define kAudioObjectPropertyElementMain kAudioObjectPropertyElementMaster
#endif
#endif

#define VID 0x17cc
#define PID 0xbaff
#define EP_CMD_OUT 0x01
#define EP_CMD_IN 0x81
#define EP_AUD_IN 0x82
#define EP_AUD_OUT 0x06
#define EP_CTRL_IN 0x84    /* the S4's control stream (buttons, knobs, jog) */
#define NCTRL 2
#define NURB 64            /* transfers per direction (= 64 ms of queue: survives host stalls up to ~60 ms) */
#define PKTS 8             /* iso packets per transfer (= 1 ms) */
#define BPS 4              /* bytes per sample on the wire: 3 data + 1 check */

static volatile sig_atomic_t g_stop = 0;
static int no_audio = 0, wait_dev = 0;
static pid_t parent_pid = 0;            /* with --control-socket: leave when the starting program is gone */
static int parent_gone(void) { return parent_pid > 1 && getppid() != parent_pid; }
static void on_sigint(int s) { (void)s; g_stop = 1; }

static libusb_device_handle *h;
static int n_streams, n_ch, rate = 44100, pktlen = 512, bpp;
static int lead = 12, auto_restart = 1, buffer_ms = 8, ca_offset = 0, status_s = 5, test_source = 0;
static double gain_db = 0.0, gain_lin = 1.0;
static const char *dev_match = "BlackHole";
static unsigned char prm[5];
static Engine eng;
static int base_target;

static struct libusb_transfer *in_x[NURB], *out_x[NURB];
static unsigned char *in_buf[NURB], *out_buf[NURB];
static int out_free[NURB], in_active, out_active, restarting;

static long long total_frames, in_packets, bad_len, check_err, out_err, in_err, in_pkt_err, out_pkt_err, clips;
static int first_packets = 16, err_logged, out_err_logged, restarts;
static volatile int g_dev_flag, g_lost, g_fail;      /* g_fail: hard USB error -> exit code 1 */
static const char *sock_path = NULL;
static int srv_fd = -1, cli_fd = -1, ctl_active;
static struct libusb_transfer *ctl_x[NCTRL];
static unsigned char ctl_buf[NCTRL][512], s4_info[16];
static unsigned char cli_in[4096]; static int cli_len;
#define NLED 48            /* LED write transfers in flight */
#define LEDQ 2048          /* queued LED writes */
static struct libusb_transfer *led_x[NLED];
static unsigned char led_buf[NLED][32];
static int led_free[NLED], led_active, led_qh, led_qt;
static struct { unsigned char ep, len, data[32]; } led_q[LEDQ];
static long long led_ok, led_fail, led_dropped, ctl_msgs, led_sub, rate_led, rate_ctl, snap_led, snap_ctl;
static double gap_cur, gap_recent, snap_t;
static double g_t0, g_last_cb, g_max_gap;
static volatile int g_max_chunk;
static volatile float g_peak[ENG_CH];

static double now(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

/* ------------------------------------------------------------------ audio source: CoreAudio ----- */
#ifdef __APPLE__
static AudioDeviceID ca_dev;
static AudioDeviceIOProcID ca_proc;

static AudioObjectPropertyAddress addr(AudioObjectPropertySelector sel, AudioObjectPropertyScope scope) {
    AudioObjectPropertyAddress a = { sel, scope, kAudioObjectPropertyElementMain };
    return a;
}

static int ca_input_channels(AudioDeviceID d) {
    AudioObjectPropertyAddress a = addr(kAudioDevicePropertyStreamConfiguration, kAudioObjectPropertyScopeInput);
    UInt32 size = 0;
    if (AudioObjectGetPropertyDataSize(d, &a, 0, NULL, &size) != 0 || size == 0) return 0;
    AudioBufferList *bl = malloc(size);
    int n = 0;
    if (AudioObjectGetPropertyData(d, &a, 0, NULL, &size, bl) == 0)
        for (UInt32 i = 0; i < bl->mNumberBuffers; i++) n += (int)bl->mBuffers[i].mNumberChannels;
    free(bl);
    return n;
}

static AudioDeviceID ca_find(const char *match) {
    AudioObjectPropertyAddress a = addr(kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal);
    UInt32 size = 0;
    if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &a, 0, NULL, &size) != 0) return 0;
    AudioDeviceID *ids = malloc(size);
    if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &a, 0, NULL, &size, ids) != 0) { free(ids); return 0; }
    int n = (int)(size / sizeof(AudioDeviceID));
    AudioDeviceID found = 0;
    for (int i = 0; i < n && !found; i++) {
        AudioObjectPropertyAddress na = addr(kAudioObjectPropertyName, kAudioObjectPropertyScopeGlobal);
        CFStringRef cf = NULL; UInt32 sz = sizeof cf; char name[256] = "";
        if (AudioObjectGetPropertyData(ids[i], &na, 0, NULL, &sz, &cf) == 0 && cf) {
            CFStringGetCString(cf, name, sizeof name, kCFStringEncodingUTF8);
            CFRelease(cf);
        }
        if (strstr(name, match) && ca_input_channels(ids[i]) > 0) { found = ids[i]; printf("audio source: \"%s\"\n", name); }
    }
    free(ids);
    return found;
}

static OSStatus ca_ioproc(AudioObjectID dev, const AudioTimeStamp *now_, const AudioBufferList *in,
                          const AudioTimeStamp *in_t, AudioBufferList *out, const AudioTimeStamp *out_t, void *ctx) {
    (void)dev; (void)now_; (void)in_t; (void)out; (void)out_t; (void)ctx;
    if (!in || in->mNumberBuffers == 0) return 0;
    const float *base[ENG_CH] = { 0 }; int stride[ENG_CH] = { 0 }; UInt32 frames = 0; int cum = 0;
    for (UInt32 b = 0; b < in->mNumberBuffers; b++) {
        const AudioBuffer *ab = &in->mBuffers[b];
        int nch = (int)ab->mNumberChannels;
        if (nch < 1) continue;
        for (int k = 0; k < nch; k++) {
            int g = cum + k - ca_offset;
            if (g >= 0 && g < ENG_CH) {
                base[g] = (const float *)ab->mData + k; stride[g] = nch;
                frames = ab->mDataByteSize / (UInt32)(sizeof(float) * nch);
            }
        }
        cum += nch;
    }
    for (int c = 0; c < ENG_CH; c++) if (!base[c]) return 0;
    if ((int)frames > g_max_chunk) g_max_chunk = (int)frames;
    float tmp[256 * ENG_CH];
    for (UInt32 done = 0; done < frames;) {
        int n = (int)(frames - done < 256 ? frames - done : 256);
        for (int i = 0; i < n; i++)
            for (int c = 0; c < ENG_CH; c++) {
                float v = base[c][(size_t)(done + i) * stride[c]];
                tmp[i * ENG_CH + c] = v;
                float a = fabsf(v); if (a > g_peak[c]) g_peak[c] = a;
            }
        engine_push(&eng, tmp, n);
        done += (UInt32)n;
    }
    return 0;
}

static int ca_start(void) {
    ca_dev = ca_find(dev_match);
    if (!ca_dev) { fprintf(stderr, "no input device with \"%s\" in its name (is BlackHole installed? try --device)\n", dev_match); return -1; }
    int nch = ca_input_channels(ca_dev);
    AudioObjectPropertyAddress ra = addr(kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal);
    Float64 r = 0; UInt32 sz = sizeof r;
    AudioObjectGetPropertyData(ca_dev, &ra, 0, NULL, &sz, &r);
    AudioObjectPropertyAddress ba = addr(kAudioDevicePropertyBufferFrameSize, kAudioObjectPropertyScopeGlobal);
    UInt32 bf = 0; sz = sizeof bf;
    AudioObjectGetPropertyData(ca_dev, &ba, 0, NULL, &sz, &bf);
    printf("source: %d input channels, %.0f Hz, io buffer %u frames\n", nch, r, (unsigned)bf);
    if (nch < ca_offset + ENG_CH) { fprintf(stderr, "device has too few channels for --offset %d\n", ca_offset); return -1; }
    if ((int)(r + 0.5) != rate) {
        fprintf(stderr, "the device runs at %.0f Hz but --rate is %d: set the format in Audio MIDI Setup and in Traktor\n", r, rate);
        return -1;
    }
    int need = (int)bf * 3 / 2 + 200;
    if (need > eng.target) eng.target = need;
    OSStatus s = AudioDeviceCreateIOProcID(ca_dev, ca_ioproc, NULL, &ca_proc);
    if (s == 0) s = AudioDeviceStart(ca_dev, ca_proc);
    if (s != 0) { fprintf(stderr, "could not start audio capture (CoreAudio error %d)\n", (int)s); return -1; }
    return 0;
}

static void ca_stop(void) {
    if (!ca_proc) return;
    AudioDeviceStop(ca_dev, ca_proc);
    AudioDeviceDestroyIOProcID(ca_dev, ca_proc);
    ca_proc = NULL;
}
#else
static int ca_start(void) { fprintf(stderr, "CoreAudio capture is only available on macOS; use --test-source\n"); return -1; }
static void ca_stop(void) {}
#endif

/* ------------------------------------------------------------- audio source: test tones ----- */
static pthread_t src_th;
static void *src_thread(void *arg) {
    (void)arg;
    double p1 = 0, p2 = 0, next = now();
    float buf[128 * ENG_CH], amp = 0.063f;
    while (!g_stop) {
        for (int i = 0; i < 128; i++) {
            float a = amp * sinf((float)p1), b = amp * sinf((float)p2);
            p1 += 2 * M_PI * 440.0 / rate; if (p1 > 2 * M_PI) p1 -= 2 * M_PI;
            p2 += 2 * M_PI * 660.0 / rate; if (p2 > 2 * M_PI) p2 -= 2 * M_PI;
            buf[i * ENG_CH + 0] = a; buf[i * ENG_CH + 1] = a; buf[i * ENG_CH + 2] = b; buf[i * ENG_CH + 3] = b;
            float v = amp; if (v > g_peak[0]) g_peak[0] = v;
        }
        g_peak[1] = g_peak[2] = g_peak[3] = g_peak[0];
        if (g_max_chunk < 128) g_max_chunk = 128;
        engine_push(&eng, buf, 128);
        next += 128.0 / rate;
        double d = next - now();
        if (d > 0) { struct timespec ts = { (time_t)d, (long)((d - (time_t)d) * 1e9) }; nanosleep(&ts, NULL); }
    }
    return NULL;
}

/* ---------------------------------------------------------------------------------- USB ----- */
static int cmd(unsigned char c, const unsigned char *payload, int n) {
    unsigned char b[64]; int got;
    b[0] = c; if (n) memcpy(b + 1, payload, n);
    return libusb_bulk_transfer(h, EP_CMD_OUT, b, n + 1, &got, 1000);
}

static int reply(unsigned char c, unsigned char *buf, int *len) {
    for (int i = 0; i < 20; i++) {
        int got = 0, r = libusb_bulk_transfer(h, EP_CMD_IN, buf, 64, &got, 1000);
        if (r) return r;
        if (got > 0 && buf[0] == c) { *len = got; return 0; }
    }
    return LIBUSB_ERROR_TIMEOUT;
}

/* float frames -> S4 wire format: 24 bit big endian + check byte ((stream << 1) | channel) */
static void pack_frames(unsigned char *p, const float *in, int frames) {
    for (int f = 0; f < frames; f++)
        for (int st = 0; st < n_streams; st++)
            for (int c = 0; c < 2; c++) {
                float x = in[f * ENG_CH + st * 2 + c] * (float)gain_lin;
                if (x > 1.0f) { x = 1.0f; clips++; } else if (x < -1.0f) { x = -1.0f; clips++; }
                int v = (int)lrintf(x * 8388607.0f);
                p[0] = (v >> 16) & 0xff; p[1] = (v >> 8) & 0xff; p[2] = v & 0xff;
                p[3] = (st << 1) | c;
                p += 4;
            }
}

static void check_in(const unsigned char *p, int len) {
    const unsigned char *base = p;
    int frame_bytes = BPS * n_ch;
    if (len % frame_bytes) { bad_len++; return; }
    for (int i = 0; i < len / frame_bytes; i++)
        for (int st = 0; st < n_streams; st++)
            for (int c = 0; c < 2; c++) {
                int want = (st << 1) | c;
                if (!first_packets && p[3] != want) {
                    check_err++;
                    if ((p[3] & 0x7f) == want && (p[3] & 0x80)) g_dev_flag = 1;   /* S4 reports a stream fault */
                    if (!err_logged) {
                        err_logged = 1;
                        printf("FIRST CHECK-BYTE MISMATCH at t=%.2fs, frame %d: expected %02x got %02x\n  packet bytes:",
                               now() - g_t0, i, want, p[3]);
                        for (int k = 0; k < len && k < 48; k++) printf(" %02x", base[k]);
                        printf("\n");
                    }
                }
                p += 4;
            }
}

static int submit_out(int oi) {
    out_free[oi] = 0;
    int r = libusb_submit_transfer(out_x[oi]);
    if (r) out_free[oi] = 1; else out_active++;
    return r;
}

static void LIBUSB_CALL out_cb(struct libusb_transfer *x) {
    int i = (int)(long)x->user_data;
    out_active--;
    if (x->status != LIBUSB_TRANSFER_COMPLETED && x->status != LIBUSB_TRANSFER_CANCELLED && !restarting) {
        out_err++;
        if (!out_err_logged) { out_err_logged = 1; printf("OUT transfer ended with status %d at t=%.2fs\n", x->status, now() - g_t0); }
    }
    if (x->status == LIBUSB_TRANSFER_COMPLETED)
        for (int p = 0; p < x->num_iso_packets; p++) {
            struct libusb_iso_packet_descriptor *d = &x->iso_packet_desc[p];
            if (d->status != LIBUSB_TRANSFER_COMPLETED || d->actual_length != d->length) out_pkt_err++;
        }
    out_free[i] = 1;
}

/* Output transfer for the frames of IN transfer x: same total number of frames (the S4 clock paces us),
 * spread evenly over all packets (macOS refuses empty ones). `silence` = send zeros (prefill). */
static int build_out(struct libusb_transfer *x, int oi, int silence, int frames_override) {
    struct libusb_transfer *o = out_x[oi];
    int fb = BPS * n_ch, off = 0, F = frames_override;
    if (!silence) {
        F = 0;
        for (int p = 0; p < PKTS; p++) {
            struct libusb_iso_packet_descriptor *d = &x->iso_packet_desc[p];
            if (x->status == LIBUSB_TRANSFER_COMPLETED && d->status == LIBUSB_TRANSFER_COMPLETED) F += d->actual_length / fb;
        }
    }
    if (F < PKTS || F > ENG_MAX_PULL) return 0;
    float audio[ENG_MAX_PULL * ENG_CH];
    if (silence) memset(audio, 0, (size_t)F * ENG_CH * sizeof(float));
    else engine_pull(&eng, audio, F);
    int done = 0;
    for (int p = 0; p < PKTS; p++) {
        int n = (F * (p + 1)) / PKTS - (F * p) / PKTS;
        o->iso_packet_desc[p].length = n * fb;
        pack_frames(out_buf[oi] + off, audio + done * ENG_CH, n);
        off += n * fb; done += n;
    }
    o->length = off;
    total_frames += F;
    return 1;
}

static void LIBUSB_CALL in_cb(struct libusb_transfer *x) {
    in_active--;
    if (x->status == LIBUSB_TRANSFER_NO_DEVICE) { g_lost = 1; return; }
    if (g_stop || restarting || x->status == LIBUSB_TRANSFER_CANCELLED) return;
    if (x->status != LIBUSB_TRANSFER_COMPLETED) in_err++;
    double tn = now();
    if (g_last_cb > 0 && tn - g_last_cb > g_max_gap) g_max_gap = tn - g_last_cb;
    if (g_last_cb > 0 && tn - g_last_cb > gap_cur) gap_cur = tn - g_last_cb;
    g_last_cb = tn;

    for (int p = 0; p < PKTS; p++) {
        struct libusb_iso_packet_descriptor *d = &x->iso_packet_desc[p];
        if (d->status != LIBUSB_TRANSFER_COMPLETED) in_pkt_err++;
        if (x->status == LIBUSB_TRANSFER_COMPLETED && d->status == LIBUSB_TRANSFER_COMPLETED && d->actual_length > 0) {
            in_packets++;
            check_in(libusb_get_iso_packet_buffer_simple(x, p), d->actual_length);
            if (first_packets) first_packets--;
        }
    }
    if (g_dev_flag && auto_restart) return;            /* the main loop restarts the stream */

    int oi = -1;
    for (int k = 0; k < NURB; k++) if (out_free[k]) { oi = k; break; }
    if (oi < 0) out_err++;                              /* no free output transfer */
    else if (build_out(x, oi, 0, 0)) {
        int r = submit_out(oi);
        if (r) { if (!g_stop) fprintf(stderr, "submit OUT failed at t=%.1fs: %s\n", now() - g_t0, libusb_error_name(r)); g_fail = 1; g_stop = 1; }
    }
    for (int p = 0; p < PKTS; p++) { x->iso_packet_desc[p].length = pktlen; x->iso_packet_desc[p].actual_length = 0; }
    int r = libusb_submit_transfer(x);
    if (r) { if (!g_stop) fprintf(stderr, "resubmit IN failed at t=%.1fs: %s\n", now() - g_t0, libusb_error_name(r)); g_fail = 1; g_stop = 1; } else in_active++;
}

static void prefill(void) {
    for (int j = 0; j < lead; j++) {
        int oi = -1;
        for (int k = 0; k < NURB; k++) if (out_free[k]) { oi = k; break; }
        if (oi < 0 || !build_out(NULL, oi, 1, rate / 1000) || submit_out(oi)) break;
    }
}

static int start_stream(void) {
    unsigned char buf[64]; int len = 0, r, got;
    while (libusb_bulk_transfer(h, EP_CMD_IN, buf, 64, &got, 50) == 0) ;       /* drain stale replies */
    if ((r = cmd(0x09, prm, 5)) || (r = reply(0x09, buf, &len))) {
        fprintf(stderr, "audio params command failed: %s\n", libusb_error_name(r)); return -1;
    }
    if (buf[1] != 1) { fprintf(stderr, "S4 refused the audio parameters (answer %d)\n", buf[1]); return -1; }
    first_packets = 16; err_logged = 0; g_dev_flag = 0; restarting = 0; g_last_cb = 0;
    for (int k = 0; k < NURB; k++) out_free[k] = 1;
    engine_reset(&eng);
    prefill();
    for (int k = 0; k < NURB; k++) {
        libusb_set_iso_packet_lengths(in_x[k], pktlen);
        r = libusb_submit_transfer(in_x[k]);
        if (r) { fprintf(stderr, "submit IN failed: %s\n", libusb_error_name(r)); return -1; }
        in_active++;
    }
    return 0;
}

static void stop_stream(void) {
    restarting = 1;
    for (int k = 0; k < NURB; k++) { libusb_cancel_transfer(in_x[k]); libusb_cancel_transfer(out_x[k]); }
    struct timeval tv = { 0, 50000 };
    for (int i = 0; i < 100 && (in_active > 0 || out_active > 0); i++) libusb_handle_events_timeout_completed(NULL, &tv, NULL);
    for (int k = 0; k < NURB; k++) out_free[k] = 1;
}

static void close_client(const char *why);
static void ctl_stop(void);
static void led_flush(void);
static void stop_control(void) {
    struct timeval tv = { 0, 50000 };
    for (int i = 0; i < 20 && (led_qh != led_qt || led_active > 0); i++) { led_flush(); libusb_handle_events_timeout_completed(NULL, &tv, NULL); }
    for (int i = 0; i < NLED; i++) if (led_x[i]) libusb_cancel_transfer(led_x[i]);
    for (int i = 0; i < 20 && led_active > 0; i++) libusb_handle_events_timeout_completed(NULL, &tv, NULL);
    ctl_stop();
    close_client("shutting down");
    if (srv_fd >= 0) { close(srv_fd); srv_fd = -1; unlink(sock_path); }
}


/* ------------------------------------------------------------- control stream <-> bridge ----- */
/* messages S4 program -> bridge: [type][len hi][len lo][payload]   type 1 = bulk IN data of EP 0x84,
 *                                                                  type 2 = hello (15-byte device info)
 * messages bridge -> S4 program: [endpoint][len][data]             bulk OUT write (LEDs: endpoint 0x08) */
static void close_client(const char *why) {
    if (cli_fd >= 0) { close(cli_fd); cli_fd = -1; printf("bridge disconnected (%s)\n", why); }
    cli_len = 0;
}

static void send_client(int type, const unsigned char *data, int len) {
    if (cli_fd < 0) return;
    unsigned char msg[3 + 512];
    if (len > 512) len = 512;
    msg[0] = type; msg[1] = len >> 8; msg[2] = len & 0xff;
    memcpy(msg + 3, data, len);
    ssize_t r = send(cli_fd, msg, 3 + len, 0);
    if (r != 3 + len) close_client(r < 0 && errno != EAGAIN ? "send error" : "too slow");
}

static void LIBUSB_CALL ctl_cb(struct libusb_transfer *x) {
    ctl_active--;
    if (g_stop || x->status == LIBUSB_TRANSFER_CANCELLED) return;
    if (x->status == LIBUSB_TRANSFER_NO_DEVICE) { g_lost = 1; return; }
    if (x->status == LIBUSB_TRANSFER_COMPLETED && x->actual_length > 0) { ctl_msgs++; send_client(1, x->buffer, x->actual_length); }
    int r = libusb_submit_transfer(x);
    if (r == LIBUSB_ERROR_NO_DEVICE) g_lost = 1; else if (!r) ctl_active++;
}

static int ctl_start(void) {
    for (int k = 0; k < NCTRL; k++) {
        if (!ctl_x[k]) ctl_x[k] = libusb_alloc_transfer(0);
        libusb_fill_bulk_transfer(ctl_x[k], h, EP_CTRL_IN, ctl_buf[k], sizeof ctl_buf[k], ctl_cb, NULL, 0);
        int r = libusb_submit_transfer(ctl_x[k]);
        if (r) { fprintf(stderr, "cannot read the control stream: %s\n", libusb_error_name(r)); return -1; }
        ctl_active++;
    }
    return 0;
}

static void ctl_stop(void) {
    for (int k = 0; k < NCTRL; k++) if (ctl_x[k]) libusb_cancel_transfer(ctl_x[k]);
    struct timeval tv = { 0, 50000 };
    for (int i = 0; i < 40 && ctl_active > 0; i++) libusb_handle_events_timeout_completed(NULL, &tv, NULL);
}

/* LED writes: queued and sent as asynchronous bulk transfers, so the audio never waits for them */
static void LIBUSB_CALL led_cb(struct libusb_transfer *x) {
    int i = (int)(long)x->user_data;
    led_active--; led_free[i] = 1;
    if (x->status == LIBUSB_TRANSFER_COMPLETED) led_ok++;
    else if (x->status != LIBUSB_TRANSFER_CANCELLED) {
        led_fail++;
        if (led_fail == 1) printf("first LED write failed: transfer status %d (ep 0x%02x)\n", x->status, x->endpoint);
        if (x->status == LIBUSB_TRANSFER_NO_DEVICE) g_lost = 1;
    }
}

static void led_flush(void) {
    while (led_qh != led_qt) {
        int k = -1;
        for (int i = 0; i < NLED; i++) if (led_free[i]) { k = i; break; }
        if (k < 0) return;
        memcpy(led_buf[k], led_q[led_qt].data, led_q[led_qt].len);
        libusb_fill_bulk_transfer(led_x[k], h, led_q[led_qt].ep, led_buf[k], led_q[led_qt].len, led_cb, (void *)(long)k, 500);
        led_free[k] = 0;
        int r = libusb_submit_transfer(led_x[k]);
        if (r) { led_free[k] = 1; led_fail++; if (r == LIBUSB_ERROR_NO_DEVICE) g_lost = 1;
                 if (led_fail == 1) printf("first LED write could not be submitted: %s\n", libusb_error_name(r)); }
        else { led_active++; led_sub++; }
        led_qt = (led_qt + 1) % LEDQ;
    }
}

static void led_enqueue(unsigned char ep, const unsigned char *data, int len) {
    int next = (led_qh + 1) % LEDQ;
    if (next == led_qt || len > 32) { led_dropped++; return; }
    led_q[led_qh].ep = ep; led_q[led_qh].len = len; memcpy(led_q[led_qh].data, data, len);
    led_qh = next;
}

static int server_start(void) {
    srv_fd = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un a; memset(&a, 0, sizeof a);
    a.sun_family = AF_UNIX;
    if (strlen(sock_path) >= sizeof a.sun_path) { fprintf(stderr, "socket path too long\n"); return -1; }
    strcpy(a.sun_path, sock_path);
    unlink(sock_path);
    if (srv_fd < 0 || bind(srv_fd, (struct sockaddr *)&a, sizeof a) || listen(srv_fd, 1)) {
        fprintf(stderr, "cannot create control socket %s: %s\n", sock_path, strerror(errno)); return -1;
    }
    fcntl(srv_fd, F_SETFL, fcntl(srv_fd, F_GETFL) | O_NONBLOCK);
    signal(SIGPIPE, SIG_IGN);
    for (int i = 0; i < NLED; i++) { led_x[i] = libusb_alloc_transfer(0); led_free[i] = 1; }
    if (ctl_start()) return -1;
    printf("control socket %s ready\n", sock_path);
    return 0;
}

/* called often from the main loop: accept the bridge, queue its LED writes */
static void server_poll(void) {
    if (srv_fd < 0) return;
    if (cli_fd < 0) {
        int fd = accept(srv_fd, NULL, NULL);
        if (fd < 0) return;
        fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
#ifdef SO_NOSIGPIPE
        int one = 1; setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
#endif
        int sb = 1 << 20; setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &sb, sizeof sb);   /* survive short stalls of the bridge */
        cli_fd = fd; cli_len = 0;
        printf("bridge connected\n");
        send_client(2, s4_info, 15);
        return;
    }
    ssize_t n = recv(cli_fd, cli_in + cli_len, sizeof cli_in - cli_len, 0);
    if (n == 0) { close_client("closed"); return; }
    if (n < 0) { if (errno != EAGAIN && errno != EWOULDBLOCK) close_client("receive error"); return; }
    cli_len += (int)n;
    int pos = 0;
    while (cli_len - pos >= 2 && cli_len - pos >= 2 + cli_in[pos + 1]) {
        unsigned char ep = cli_in[pos], len = cli_in[pos + 1];
        if (len > 0) led_enqueue(ep, cli_in + pos + 2, len);
        pos += 2 + len;
    }
    if (pos) { memmove(cli_in, cli_in + pos, cli_len - pos); cli_len -= pos; }
}

static int s4_present(void) {
    libusb_device_handle *d = libusb_open_device_with_vid_pid(NULL, VID, PID);
    if (d) libusb_close(d);
    return d != NULL;
}

static libusb_device_handle *open_s4(int reset) {
    libusb_device_handle *d = libusb_open_device_with_vid_pid(NULL, VID, PID);
    if (d && reset) {
        libusb_reset_device(d); libusb_close(d); sleep(2);
        d = libusb_open_device_with_vid_pid(NULL, VID, PID);
    }
    return d;
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOLBF, 0);                   /* line-buffered also when stdout is a log file */
    int seconds = 0, reset = 1, status_set = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--rate") && i + 1 < argc) rate = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--device") && i + 1 < argc) dev_match = argv[++i];
        else if (!strcmp(argv[i], "--offset") && i + 1 < argc) ca_offset = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--gain") && i + 1 < argc) gain_db = atof(argv[++i]);
        else if (!strcmp(argv[i], "--buffer-ms") && i + 1 < argc) buffer_ms = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--lead") && i + 1 < argc) lead = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--status") && i + 1 < argc) status_s = atoi(argv[++i]), status_set = 1;
        else if (!strcmp(argv[i], "--seconds") && i + 1 < argc) seconds = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--control-socket") && i + 1 < argc) sock_path = argv[++i];
        else if (!strcmp(argv[i], "--test-source")) test_source = 1;
        else if (!strcmp(argv[i], "--no-restart")) auto_restart = 0;
        else if (!strcmp(argv[i], "--no-audio")) no_audio = 1;
        else if (!strcmp(argv[i], "--wait")) wait_dev = 1;
        else if (!strcmp(argv[i], "--no-reset")) reset = 0;
        else { fprintf(stderr, "unknown option %s (see the top of s4_audio.c)\n", argv[i]); return 2; }
    }
    if (rate != 44100 && rate != 48000) { fprintf(stderr, "rate must be 44100 or 48000\n"); return 2; }
    if (lead < 0 || lead > 24 || buffer_ms < 2 || buffer_ms > 100 || status_s < 1) { fprintf(stderr, "option out of range\n"); return 2; }
    if (gain_db > 6) { fprintf(stderr, "gain above +6 dB refused\n"); return 2; }
    if (no_audio && !sock_path) { fprintf(stderr, "--no-audio needs --control-socket\n"); return 2; }
    if (no_audio && !status_set) status_s = 60;         /* nothing audio-related to watch: fewer status lines */
    gain_lin = pow(10.0, gain_db / 20.0);
    if (sock_path) parent_pid = getppid();
    signal(SIGINT, on_sigint);
    signal(SIGTERM, on_sigint);
#ifdef __APPLE__
    pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
#endif

    int r = libusb_init(NULL);
    if (r) { fprintf(stderr, "libusb_init: %s\n", libusb_error_name(r)); return 1; }
    unsigned char buf[64]; int len = 0, got;
    int waiting = 0;
    for (int attempt = 0; ; attempt++) {
        h = open_s4(reset || attempt > 0);
        if (!h && wait_dev) {                           /* not plugged in: wait quietly */
            if (!waiting) { printf("S4 not found: waiting for it to be plugged in ...\n"); waiting = 1; }
            while (!g_stop && !parent_gone() && !s4_present()) sleep(2);
            if (g_stop || parent_gone()) { libusb_exit(NULL); return 0; }
            attempt = -1; continue;
        }
        if (!h) { fprintf(stderr, "S4 not found (or in use: stop the bridge / autostart first)\n"); return 3; }
        r = libusb_set_configuration(h, 1);
        if (r) fprintf(stderr, "set_configuration: %s (ignored)\n", libusb_error_name(r));
        r = libusb_claim_interface(h, 0);
        if (r) { fprintf(stderr, "claim_interface: %s\n", libusb_error_name(r)); return 1; }
        r = libusb_set_interface_alt_setting(h, 0, 1);
        if (r) { fprintf(stderr, "alt setting 1: %s\n", libusb_error_name(r)); return 1; }
        while (libusb_bulk_transfer(h, EP_CMD_IN, buf, 64, &got, 100) == 0) ;
        if (!(r = cmd(0x01, NULL, 0)) && !(r = reply(0x01, buf, &len))) break;
        fprintf(stderr, "device info command failed: %s\n", libusb_error_name(r));
        if (attempt > 0) return 1;
        fprintf(stderr, "the S4 does not answer (left in an unclean state?): resetting it and trying again\n");
        libusb_release_interface(h, 0);
        libusb_close(h);
        h = NULL;
    }
    memcpy(s4_info, buf, 15);
    int aud_out = buf[8], aud_in = buf[9], align = buf[14];
    printf("S4: firmware %d, audio %d in / %d out, data alignment %d\n", buf[1] | (buf[2] << 8), aud_in, aud_out, align);
    if (align != 3 || aud_out != 4) { fprintf(stderr, "unexpected S4 audio layout\n"); return 1; }
    n_streams = (aud_in > aud_out ? aud_in : aud_out) / 2;
    n_ch = n_streams * 2;
    if (n_ch != ENG_CH) { fprintf(stderr, "this program expects 4 audio channels\n"); return 1; }

    if (!no_audio) {
    bpp = ((rate / 8000) + 5) * BPS * 2 * n_streams;
    if (bpp > 512) bpp = 512;
    prm[0] = rate == 44100 ? 0 : 1; prm[1] = 2; prm[2] = bpp & 0xff; prm[3] = bpp >> 8; prm[4] = 1;
    int mp = libusb_get_max_iso_packet_size(libusb_get_device(h), EP_AUD_IN);
    if (mp > 0 && mp < pktlen) pktlen = mp;
    for (int k = 0; k < NURB; k++) {
        in_buf[k] = calloc(PKTS, pktlen);
        out_buf[k] = calloc(PKTS, pktlen);
        in_x[k] = libusb_alloc_transfer(PKTS);
        out_x[k] = libusb_alloc_transfer(PKTS);
        libusb_fill_iso_transfer(in_x[k], h, EP_AUD_IN, in_buf[k], PKTS * pktlen, PKTS, in_cb, (void *)(long)k, 1000);
        libusb_set_iso_packet_lengths(in_x[k], pktlen);
        libusb_fill_iso_transfer(out_x[k], h, EP_AUD_OUT, out_buf[k], PKTS * pktlen, PKTS, out_cb, (void *)(long)k, 1000);
        libusb_set_iso_packet_lengths(out_x[k], pktlen);
    }

    if (engine_init(&eng, rate * buffer_ms / 1000 > 352 ? rate * buffer_ms / 1000 : 352)) { fprintf(stderr, "engine init failed\n"); return 1; }
    base_target = eng.target;
    if (test_source) {
        printf("audio source: built-in test tones (440 Hz master, 660 Hz headphones)\n");
        if (eng.target < 392) eng.target = 392;
        pthread_create(&src_th, NULL, src_thread, NULL);
    } else if (ca_start()) return 1;
    printf("ring buffer target %d frames (%.1f ms), USB lead %d ms, gain %.1f dB\n",
           eng.target, 1000.0 * eng.target / rate, lead, gain_db);
    } else printf("controls only (--no-audio)\n");
    printf("running. Ctrl-C to stop.\n");

    double t0 = g_t0 = now(), tlast = t0; int signal_seen = 0;
    int code = 0;
    if (!no_audio && start_stream()) g_stop = 1, code = 1;
    if (!g_stop && sock_path && server_start()) g_stop = 1, code = 1;
    while (!g_stop && (seconds == 0 || now() - t0 < seconds)) {
        struct timeval tv = { 0, sock_path ? 2000 : 100000 };
        libusb_handle_events_timeout_completed(NULL, &tv, NULL);
        server_poll();
        led_flush();
        if (g_lost) { printf("S4 connection lost\n"); code = 1; break; }
        if (g_dev_flag && auto_restart) {
            printf("S4 flagged a stream fault at t=%.1fs -> restarting the USB audio\n", now() - g_t0);
            printf("  context, last full second: LED writes %lld, control msgs %lld, longest gap between USB callbacks %.1f ms (now %.1f ms); LED queue %d\n",
                   rate_led, rate_ctl, gap_recent * 1000, gap_cur * 1000, (led_qh - led_qt + LEDQ) % LEDQ);
            stop_stream();
            if (sock_path) ctl_stop();
            libusb_set_interface_alt_setting(h, 0, 0);
            usleep(200000);
            libusb_set_interface_alt_setting(h, 0, 1);
            restarts++;
            if (sock_path && ctl_start()) { g_stop = 1; code = 1; }
            if (start_stream()) { printf("restart failed: leaving; the service starts a fresh s4_audio with a device reset\n"); g_stop = 1; code = 1; }
        }
        double t = now();
        if (t - snap_t >= 1.0) {                            /* per-second rates for the fault context line */
            rate_led = led_sub - snap_led; rate_ctl = ctl_msgs - snap_ctl;
            snap_led = led_sub; snap_ctl = ctl_msgs; gap_recent = gap_cur; gap_cur = 0; snap_t = t;
            if (parent_gone()) { printf("the program that started s4_audio is gone: stopping\n"); break; }
        }
        if (no_audio && t - tlast >= status_s) {
            printf("t=%5.0fs ctl msgs %lld, led ok/fail/drop %lld/%lld/%lld\n", t - t0, ctl_msgs, led_ok, led_fail, led_dropped);
            tlast = t;
        } else if (t - tlast >= status_s) {
            if (g_max_chunk > 0) {                          /* follow the CoreAudio buffer size (Traktor may change it) */
                int need = g_max_chunk * 3 / 2 + 200, tgt = need > base_target ? need : base_target;
                if (abs(tgt - eng.target) > 64) {
                    printf("CoreAudio delivers %d frames per callback: ring target %d -> %d frames\n", g_max_chunk, eng.target, tgt);
                    eng.target = tgt;
                }
            }
            g_max_chunk = 0;
            double pk[ENG_CH], any = 0;
            for (int c = 0; c < ENG_CH; c++) { pk[c] = g_peak[c]; g_peak[c] = 0; if (pk[c] > any) any = pk[c]; }
            if (any > 0) signal_seen = 1;
            printf("t=%5.0fs fill %.1f ms (%+.0f ppm) underruns %lu overruns %lu skips %lu clips %lld | USB chk-err %lld err in/out %lld/%lld restarts %d max-gap %.1fms | ctl msgs %lld, led ok/fail/drop %lld/%lld/%lld | in dBFS [",
                   t - t0, 1000.0 * engine_fill(&eng) / rate, eng.c * 1e6, atomic_load(&eng.underruns), atomic_load(&eng.overruns), atomic_load(&eng.skips), clips,
                   check_err, in_err + in_pkt_err, out_err + out_pkt_err, restarts, g_max_gap * 1000, ctl_msgs, led_ok, led_fail, led_dropped);
            g_max_gap = 0;
            for (int c = 0; c < ENG_CH; c++) printf("%s%.0f", c ? " " : "", pk[c] > 0 ? 20 * log10(pk[c]) : -120.0);
            printf("]\n");
            if (!signal_seen && t - t0 > 10 && !test_source)
                printf("  (no signal from the source yet: is Traktor playing to channels 1-4 of the device? Microphone permission for Terminal: System Settings > Privacy & Security > Microphone)\n");
            tlast = t;
        }
    }
    if (g_fail) code = 1;                                 /* hard USB error: the service starts a fresh instance (with device reset) */
    g_stop = 1;
    ca_stop();
    if (test_source) pthread_join(src_th, NULL);
    if (!no_audio) stop_stream();
    if (sock_path) stop_control();
    libusb_set_interface_alt_setting(h, 0, 0);          /* leave the S4 idle for the next start */
    libusb_release_interface(h, 0);
    libusb_close(h);
    libusb_exit(NULL);
    engine_free(&eng);
    printf("stopped. restarts: %d\n", restarts);
    return code;
}
