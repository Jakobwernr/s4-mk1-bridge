/*
 * s4_engine.h - audio path from the Mac (BlackHole) to the S4: ring buffer + drift-compensating resampler.
 *
 * The producer (CoreAudio, clocked by the Mac) pushes 4-channel float frames into a lock-free ring.
 * The consumer (the USB callback, clocked by the S4) pulls frames. The two clocks differ by some
 * hundred ppm, so the consumer resamples with a ratio that a slow controller derives from the average
 * ring fill level (libsamplerate, sinc interpolation). The ratio changes only a few ppm per second,
 * so there is no audible pitch wobble.
 */
#ifndef S4_ENGINE_H
#define S4_ENGINE_H
#include <math.h>
#include <samplerate.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define ENG_CH 4
#define ENG_CAP 16384            /* ring size in frames (power of two) */
#define ENG_MAX_PULL 128         /* largest request of engine_pull, in frames */
#define ENG_KP 7.6e-6            /* controller gain: ratio change per frame of fill error (time constant ~3 s) */
#define ENG_AVG 0.005            /* smoothing of the measured fill per pull (~200 ms at 1 pull/ms) */
#define ENG_WARM 512             /* extra frames needed when (re)starting */
#define ENG_SKIP 1500             /* fill above target by more than this (a long stall): drop the excess at once */
#define ENG_MAXC 3e-3            /* largest ratio correction (3000 ppm) */

typedef struct {
    float *ring;
    _Atomic uint64_t head, tail;     /* frames written / consumed since start */
    _Atomic unsigned long underruns, overruns, skips;
    SRC_STATE *src;
    int target;                      /* wanted average fill in frames */
    int primed;                      /* consumer: 0 = outputs silence until the ring holds `target` frames */
    double fill_avg, c;              /* smoothed fill, current correction (fraction) */
} Engine;

static int engine_init(Engine *e, int target_frames) {
    memset(e, 0, sizeof *e);
    e->ring = calloc((size_t)ENG_CAP * ENG_CH, sizeof(float));
    int err = 0;
    e->src = src_new(SRC_SINC_MEDIUM_QUALITY, ENG_CH, &err);
    if (!e->ring || !e->src) return -1;
    e->target = target_frames;
    return 0;
}

static void engine_free(Engine *e) {
    if (e->src) src_delete(e->src);
    free(e->ring);
    memset(e, 0, sizeof *e);
}

/* producer thread: interleaved ENG_CH floats per frame */
static void engine_push(Engine *e, const float *in, int n) {
    uint64_t h = atomic_load_explicit(&e->head, memory_order_relaxed);
    uint64_t t = atomic_load_explicit(&e->tail, memory_order_acquire);
    if (h - t + (uint64_t)n > ENG_CAP) { atomic_fetch_add(&e->overruns, 1); return; }
    for (int i = 0; i < n; i++)
        memcpy(&e->ring[((h + i) & (ENG_CAP - 1)) * ENG_CH], &in[i * ENG_CH], ENG_CH * sizeof(float));
    atomic_store_explicit(&e->head, h + n, memory_order_release);
}

/* consumer thread: forget buffered audio and wait until the ring is filled again */
static void engine_reset(Engine *e) {
    uint64_t h = atomic_load_explicit(&e->head, memory_order_acquire);
    atomic_store_explicit(&e->tail, h, memory_order_release);
    e->primed = 0; e->c = 0; e->fill_avg = 0;
    src_reset(e->src);
}

/* consumer thread: n frames (n <= ENG_MAX_PULL). Returns 1 if real audio, 0 if silence was produced. */
static int engine_pull(Engine *e, float *out, int n) {
    uint64_t h = atomic_load_explicit(&e->head, memory_order_acquire);
    uint64_t t = atomic_load_explicit(&e->tail, memory_order_relaxed);
    double avail = (double)(h - t);
    if (n > ENG_MAX_PULL) n = ENG_MAX_PULL;
    if (!e->primed) {
        if (avail < e->target + ENG_WARM) { memset(out, 0, (size_t)n * ENG_CH * sizeof(float)); return 0; }
        /* warm-up: the sinc filter takes a few hundred frames of look-ahead on its first call; let it
         * load them now so that the fill level is stable afterwards */
        src_reset(e->src);
        float tmp[ENG_WARM * ENG_CH], one[ENG_CH];
        for (int i = 0; i < ENG_WARM; i++)
            memcpy(&tmp[i * ENG_CH], &e->ring[((t + i) & (ENG_CAP - 1)) * ENG_CH], ENG_CH * sizeof(float));
        SRC_DATA w; memset(&w, 0, sizeof w);
        w.data_in = tmp; w.input_frames = ENG_WARM; w.data_out = one; w.output_frames = 1; w.src_ratio = 1.0;
        if (src_process(e->src, &w) != 0) w.input_frames_used = 0;
        t += (uint64_t)w.input_frames_used;
        atomic_store_explicit(&e->tail, t, memory_order_release);
        avail -= (double)w.input_frames_used;
        e->primed = 1; e->fill_avg = avail; e->c = 0;
    }
    if (avail > e->target + ENG_SKIP) {                   /* long stall of the consumer: jump back to the target fill */
        uint64_t drop = (uint64_t)(avail - e->target);
        t += drop; avail -= (double)drop;
        atomic_store_explicit(&e->tail, t, memory_order_release);
        src_reset(e->src);
        e->fill_avg = avail;
        atomic_fetch_add(&e->skips, 1);
    }
    e->fill_avg += (avail - e->fill_avg) * ENG_AVG;
    double c = ENG_KP * (e->fill_avg - e->target);        /* >0: ring too full, consume faster */
    if (c > ENG_MAXC) c = ENG_MAXC; else if (c < -ENG_MAXC) c = -ENG_MAXC;
    e->c = c;
    double ratio = 1.0 / (1.0 + c);                       /* output frames per input frame */

    int nin = 2 * n + 128;
    if ((double)nin > avail) nin = (int)avail;
    if (nin < n + 8) {                                    /* ring (nearly) empty: underrun, re-prime */
        memset(out, 0, (size_t)n * ENG_CH * sizeof(float));
        atomic_fetch_add(&e->underruns, 1);
        e->primed = 0;
        return 0;
    }
    float tmp[(2 * ENG_MAX_PULL + 128) * ENG_CH];
    for (int i = 0; i < nin; i++)
        memcpy(&tmp[i * ENG_CH], &e->ring[((t + i) & (ENG_CAP - 1)) * ENG_CH], ENG_CH * sizeof(float));
    SRC_DATA d; memset(&d, 0, sizeof d);
    d.data_in = tmp; d.input_frames = nin;
    d.data_out = out; d.output_frames = n;
    d.src_ratio = ratio; d.end_of_input = 0;
    if (src_process(e->src, &d) != 0) d.output_frames_gen = 0, d.input_frames_used = 0;
    atomic_store_explicit(&e->tail, t + (uint64_t)d.input_frames_used, memory_order_release);
    if (d.output_frames_gen < n) {
        memset(&out[d.output_frames_gen * ENG_CH], 0, (size_t)(n - d.output_frames_gen) * ENG_CH * sizeof(float));
        atomic_fetch_add(&e->underruns, 1);
        e->primed = 0;
        return 0;
    }
    return 1;
}

static double engine_fill(Engine *e) {
    return (double)(atomic_load(&e->head) - atomic_load(&e->tail));
}
#endif
