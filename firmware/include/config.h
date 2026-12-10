#pragma once

// =============================================================================
// ESP32-S3-N16R8 noise-locator firmware configuration
// =============================================================================

// ---------------------------------------------------------------------------
// Pinout (safe for ESP32-S3-N16R8)
//
// NOTE: GPIO33..GPIO37 are wired to the Octal PSRAM (SPIIO4..SPIIO7) on the
// N16R8 module and MUST NOT be used as general-purpose I/O.
// ---------------------------------------------------------------------------
#define PIEZO_CEILING_PIN    4      // Piezo "ceiling" sensor -> ADC1_CH3
#define PIEZO_FLOOR_PIN      5      // Piezo "floor" sensor   -> ADC1_CH4
#define I2S_SCK_PIN          15     // INMP441 SCK (bit clock)
#define I2S_WS_PIN           16     // INMP441 WS  (word select / LRCK)
#define I2S_SD_PIN           17     // INMP441 SD  (serial data, shared bus)
#define RGB_LED_PIN          48     // Onboard WS2812 RGB LED

// ADC1 channel indices for the two piezo sensors (NOT the GPIO numbers).
#define PIEZO_CEILING_ADC_CH 3
#define PIEZO_FLOOR_ADC_CH   4

// ---------------------------------------------------------------------------
// Networking
// ---------------------------------------------------------------------------
#if __has_include("config.local.h")
#include "config.local.h"
#endif
#ifndef WIFI_SSID
#define WIFI_SSID            "YOUR_WIFI_SSID"
#endif
#ifndef WIFI_PASSWORD
#define WIFI_PASSWORD        "YOUR_WIFI_PASSWORD"
#endif

#ifndef SERVER_INGEST_URL
#define SERVER_INGEST_URL    "http://192.168.1.100:8765/api/events/ingest"
#endif
#define NTP_SERVER           "pool.ntp.org"

// ---------------------------------------------------------------------------
// Sampling
// ---------------------------------------------------------------------------
#define MIC_SAMPLE_RATE      48000   // INMP441 (I2S0, stereo, 32-bit)
#define PIEZO_SAMPLE_RATE    20000   // ADC1 continuous DMA, per channel
#define MIC_CHANNELS         2       // [top, bottom]
#define PIEZO_CHANNELS       2       // [ceiling, floor]

// ---------------------------------------------------------------------------
// Snapshot window (pre-trigger history + post-trigger tail)
// ---------------------------------------------------------------------------
#define PRE_TRIGGER_MS       500
#define POST_TRIGGER_MS      2500

// ---------------------------------------------------------------------------
// Sensor geometry (used for time-difference-of-arrival localisation)
// ---------------------------------------------------------------------------
#define MIC_SPACING_MM       800
#define PIEZO_SPACING_MM     2800

// ---------------------------------------------------------------------------
// Trigger detection
//
// Mic channels are AC-coupled (signed int16 around 0): the running noise floor
// is the EMA of |sample| and a trigger fires when |sample| exceeds
// floor + MIC_TRIGGER_MARGIN (and MIC_MIN_AMPLITUDE).
//
// Piezo channels carry a DC offset: the running floor is the EMA of the raw
// ADC value and a trigger fires when |sample - floor| exceeds
// PIEZO_TRIGGER_MARGIN (and PIEZO_MIN_AMPLITUDE).
// ---------------------------------------------------------------------------
#define MIC_TRIGGER_MARGIN   5000    // int16 counts above mic noise floor
#define MIC_MIN_AMPLITUDE    8000    // absolute int16 threshold
#define PIEZO_TRIGGER_MARGIN 800     // ADC counts of deviation above DC floor
#define PIEZO_MIN_AMPLITUDE  1200    // absolute deviation threshold (ADC counts)
#define TRIGGER_COOLDOWN_MS  5000    // minimum time between events

// 默认标准 I2S 双声道内存顺序为 Left、Right；实板分别敲击两麦确认。
#ifndef MIC_SWAP_CHANNELS
#define MIC_SWAP_CHANNELS    0
#endif
#define UPLOAD_MAX_ATTEMPTS  5
