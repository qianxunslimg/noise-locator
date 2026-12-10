// ESP32-S3-N16R8 noise-locator firmware
//
// Hybrid Arduino / ESP-IDF implementation:
//   * Core 1 ("acq"): continuously samples I2S0 (2x INMP441) + ADC1 DMA
//     (2x piezo) into PSRAM ring buffers, tracks a dynamic noise floor,
//     detects threshold crossings and freezes a synchronized 4-channel
//     pre/post-trigger snapshot.
//   * Core 0 ("upl"): Wi-Fi, NTP time sync, HTTP POST of the NL01 packet,
//     onboard RGB LED state and the serial command console.

#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>

#include <math.h>
#include <sys/time.h>
#include <esp_timer.h>
#include <driver/i2s.h>
#include <driver/adc.h>
#include <esp32-hal-psram.h>
#include <esp32-hal-rgb-led.h>

#include "config.h"
#include "protocol.h"

// -----------------------------------------------------------------------------
// Derived sizes (all counts are "frames"; one frame == one sample per channel)
// -----------------------------------------------------------------------------
static const uint32_t MIC_FRAMES_WINDOW =
    (uint32_t)MIC_SAMPLE_RATE * (PRE_TRIGGER_MS + POST_TRIGGER_MS) / 1000u;   // 144000
static const uint32_t PIEZO_FRAMES_WINDOW =
    (uint32_t)PIEZO_SAMPLE_RATE * (PRE_TRIGGER_MS + POST_TRIGGER_MS) / 1000u; // 60000
static const uint32_t MIC_PRE_FRAMES =
    (uint32_t)MIC_SAMPLE_RATE * PRE_TRIGGER_MS / 1000u;                       // 24000
static const uint32_t PIEZO_PRE_FRAMES =
    (uint32_t)PIEZO_SAMPLE_RATE * PRE_TRIGGER_MS / 1000u;                     // 10000

// Real-time chunk sizes (kept similar in duration so both streams stay in lock-step).
static const uint32_t MIC_CHUNK_FRAMES = 512;   // ~10.7 ms of audio
static const uint32_t ADC_CHUNK_BYTES  = 800;   // 200 frames * 4 B  -> ~10 ms

// Number of ping-pong snapshot buffers.
static const uint8_t SNAPSHOT_BUFFERS = 2;

// -----------------------------------------------------------------------------
// PSRAM buffers
// -----------------------------------------------------------------------------
static int16_t *g_micRing   = nullptr;   // [MIC_FRAMES_WINDOW  * 2]  [top, bottom]
static int16_t *g_piezoRing = nullptr;   // [PIEZO_FRAMES_WINDOW * 2] [ceiling, floor]
static int16_t *g_micSnap[SNAPSHOT_BUFFERS]   = {nullptr, nullptr};
static int16_t *g_piezoSnap[SNAPSHOT_BUFFERS] = {nullptr, nullptr};
static uint8_t *g_packetBuf = nullptr;   // header + mic payload + piezo payload

// -----------------------------------------------------------------------------
// Acquisition state (Core 1)
// -----------------------------------------------------------------------------
static volatile uint32_t g_micIdx   = 0;   // ring write index, in frames
static volatile uint32_t g_piezoIdx = 0;

static uint32_t g_micFloor[MIC_CHANNELS]     = {0, 0};    // EMA of |sample|
static uint32_t g_piezoFloor[PIEZO_CHANNELS] = {0, 0};    // EMA of raw ADC (DC)

static volatile bool     g_capturing   = false;
static volatile uint32_t g_trigMicIdx  = 0;
static volatile uint32_t g_trigPiezoIdx = 0;
static volatile uint8_t  g_trigSource  = TRIGGER_MANUAL;
static volatile uint64_t g_trigStartUs = 0;
static volatile uint64_t g_trigUptimeUs = 0;
static uint8_t           g_snapIdx     = 0;
static uint64_t          g_lastTriggerUs = 0;

// Cross-task signals.
static volatile bool g_manualTrigger      = false;
static volatile uint8_t g_pendingSource    = 0;   // set by acq on trigger
static volatile bool g_calibRequested     = false;

// Calibration accumulators (Core 1).
static uint32_t g_peak[4] = {0, 0, 0, 0};
static uint64_t g_sumSq[4] = {0, 0, 0, 0};
static uint64_t g_n[4]     = {0, 0, 0, 0};
static bool     g_calibrating = false;
static uint64_t g_calibStartUs = 0;

// -----------------------------------------------------------------------------
// FreeRTOS + time-sync state
// -----------------------------------------------------------------------------
static QueueHandle_t g_evtQueue     = nullptr;
static QueueHandle_t g_freeBufQueue = nullptr;

static volatile bool    g_timeSynced   = false;
static volatile int64_t g_syncEpochMs  = 0;
static volatile int64_t g_syncUptimeUs = 0;

typedef struct {
    uint8_t  source;
    uint8_t  bufIndex;
    uint32_t micSamples;
    uint32_t piezoSamples;
    uint64_t trigUptimeUs;
} TriggerEvent;

// -----------------------------------------------------------------------------
// Helpers
// -----------------------------------------------------------------------------
static void setLed(uint8_t r, uint8_t g, uint8_t b) {
    neopixelWrite(RGB_LED_PIN, r, g, b);
}

static void setLedForSource(uint8_t src) {
    switch (src) {
        case TRIGGER_PIEZO_CEILING: // red = ceiling / top
        case TRIGGER_MIC_TOP:
            setLed(255, 0, 0);
            break;
        case TRIGGER_PIEZO_FLOOR:   // blue = floor / bottom
        case TRIGGER_MIC_BOTTOM:
            setLed(0, 0, 255);
            break;
        default:                    // manual
            setLed(255, 255, 255);
            break;
    }
}

// Symmetric exponential moving average (integer, division factor 1024).
static inline uint32_t emaToward(uint32_t v, uint32_t target) {
    if (target > v) return v + (target - v) / 1024u;
    return v - (v - target) / 1024u;
}

static void fatal(const char *msg) {
    Serial.printf("FATAL: %s\n", msg);
    for (;;) {
        setLed(255, 0, 0);
        delay(200);
        setLed(0, 0, 0);
        delay(200);
    }
}

// -----------------------------------------------------------------------------
// Peripheral init
// -----------------------------------------------------------------------------
static void initI2S() {
    i2s_config_t cfg = {};
    cfg.mode                 = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
    cfg.sample_rate          = MIC_SAMPLE_RATE;
    cfg.bits_per_sample      = I2S_BITS_PER_SAMPLE_32BIT;
    cfg.channel_format       = I2S_CHANNEL_FMT_RIGHT_LEFT;   // stereo
    cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;    // Philips
    cfg.intr_alloc_flags     = ESP_INTR_FLAG_LEVEL1;
    cfg.dma_buf_count        = 8;
    cfg.dma_buf_len          = 256;                          // 256 frames * 8 B = 2 KB
    cfg.use_apll             = true;                         // exact 48 kHz
    ESP_ERROR_CHECK(i2s_driver_install(I2S_NUM_0, &cfg, 0, NULL));

    i2s_pin_config_t pins = {};
    pins.mck_io_num   = I2S_PIN_NO_CHANGE;   // INMP441 has no MCLK
    pins.bck_io_num   = I2S_SCK_PIN;
    pins.ws_io_num    = I2S_WS_PIN;
    pins.data_out_num = I2S_PIN_NO_CHANGE;
    pins.data_in_num  = I2S_SD_PIN;
    ESP_ERROR_CHECK(i2s_set_pin(I2S_NUM_0, &pins));

    ESP_ERROR_CHECK(i2s_set_clk(I2S_NUM_0, MIC_SAMPLE_RATE,
                                I2S_BITS_PER_SAMPLE_32BIT, I2S_CHANNEL_STEREO));
}

static void initADC() {
    adc_digi_init_config_t initCfg = {};
    initCfg.max_store_buf_size  = 4096;
    initCfg.conv_num_each_intr  = 256;    // bytes per interrupt
    initCfg.adc1_chan_mask      = (1u << PIEZO_CEILING_ADC_CH) |
                                  (1u << PIEZO_FLOOR_ADC_CH);
    initCfg.adc2_chan_mask      = 0;
    ESP_ERROR_CHECK(adc_digi_initialize(&initCfg));

    static adc_digi_pattern_config_t pattern[PIEZO_CHANNELS];
    pattern[0].atten     = ADC_ATTEN_DB_12;
    pattern[0].channel   = PIEZO_CEILING_ADC_CH;
    pattern[0].unit      = ADC_UNIT_1;
    pattern[0].bit_width = SOC_ADC_DIGI_MAX_BITWIDTH;
    pattern[1].atten     = ADC_ATTEN_DB_12;
    pattern[1].channel   = PIEZO_FLOOR_ADC_CH;
    pattern[1].unit      = ADC_UNIT_1;
    pattern[1].bit_width = SOC_ADC_DIGI_MAX_BITWIDTH;

    adc_digi_configuration_t digCfg = {};
    digCfg.conv_limit_en  = false;
    digCfg.conv_limit_num = 0;
    digCfg.pattern_num    = PIEZO_CHANNELS;
    digCfg.adc_pattern    = pattern;
    digCfg.sample_freq_hz = PIEZO_SAMPLE_RATE * PIEZO_CHANNELS; // total across channels
    digCfg.conv_mode      = ADC_CONV_SINGLE_UNIT_1;
    digCfg.format         = ADC_DIGI_OUTPUT_FORMAT_TYPE2;       // 12-bit + channel tag
    ESP_ERROR_CHECK(adc_digi_controller_configure(&digCfg));

    ESP_ERROR_CHECK(adc_digi_start());
}

// -----------------------------------------------------------------------------
// Trigger capture (runs on Core 1)
// -----------------------------------------------------------------------------
static void attemptTrigger(uint8_t source) {
    if (g_capturing) return;

    uint64_t nowUs = esp_timer_get_time();
    if (nowUs - g_lastTriggerUs < (uint64_t)TRIGGER_COOLDOWN_MS * 1000u) return;

    // Grab a free snapshot buffer (non-blocking; drop the event if both are busy).
    uint8_t buf = 0;
    if (xQueueReceive(g_freeBufQueue, &buf, 0) != pdTRUE) return;

    g_lastTriggerUs = nowUs;
    g_snapIdx       = buf;
    g_trigSource    = source;
    g_trigMicIdx    = g_micIdx;     // anchors: pre = [idx-PRE, idx), post = [idx, ...)
    g_trigPiezoIdx  = g_piezoIdx;
    g_trigStartUs   = nowUs;
    g_trigUptimeUs  = nowUs;
    g_capturing     = true;

    g_pendingSource = source;       // tell the uploader to light the LED
}

static void finalizeSnapshot() {
    const uint32_t mStart = (g_trigMicIdx - MIC_PRE_FRAMES) % MIC_FRAMES_WINDOW;
    for (uint32_t i = 0; i < MIC_FRAMES_WINDOW; i++) {
        uint32_t s = (mStart + i) % MIC_FRAMES_WINDOW;
        g_micSnap[g_snapIdx][2 * i]     = g_micRing[2 * s];
        g_micSnap[g_snapIdx][2 * i + 1] = g_micRing[2 * s + 1];
    }

    const uint32_t pStart = (g_trigPiezoIdx - PIEZO_PRE_FRAMES) % PIEZO_FRAMES_WINDOW;
    for (uint32_t i = 0; i < PIEZO_FRAMES_WINDOW; i++) {
        uint32_t s = (pStart + i) % PIEZO_FRAMES_WINDOW;
        g_piezoSnap[g_snapIdx][2 * i]     = g_piezoRing[2 * s];
        g_piezoSnap[g_snapIdx][2 * i + 1] = g_piezoRing[2 * s + 1];
    }

    TriggerEvent evt;
    evt.source       = g_trigSource;
    evt.bufIndex     = g_snapIdx;
    evt.micSamples   = MIC_FRAMES_WINDOW;
    evt.piezoSamples = PIEZO_FRAMES_WINDOW;
    evt.trigUptimeUs = g_trigUptimeUs;
    xQueueSend(g_evtQueue, &evt, portMAX_DELAY);
}

// -----------------------------------------------------------------------------
// Calibration statistics (Core 1)
// -----------------------------------------------------------------------------
static void calibReset() {
    for (int i = 0; i < 4; i++) {
        g_peak[i] = 0;
        g_sumSq[i] = 0;
        g_n[i] = 0;
    }
}

static inline void calibAccum(uint8_t ch, int32_t s) {
    uint32_t a = (uint32_t)(s < 0 ? -s : s);
    if (a > g_peak[ch]) g_peak[ch] = a;
    g_sumSq[ch] += (uint64_t)s * (uint64_t)s;
    g_n[ch]++;
}

static void calibPrint() {
    Serial.println("CALIBRATION (10s)   RMS | peak");
    for (uint8_t ch = 0; ch < 4; ch++) {
        double rms = (g_n[ch] > 0) ? sqrt((double)g_sumSq[ch] / (double)g_n[ch]) : 0.0;
        const char *name = (ch == 0) ? "MIC top    " :
                           (ch == 1) ? "MIC bottom " :
                           (ch == 2) ? "PIEZO ceil " :
                                       "PIEZO floor";
        Serial.printf("%s  %8.1f | %lu\n", name, rms, (unsigned long)g_peak[ch]);
    }
}

// -----------------------------------------------------------------------------
// Acquisition task (Core 1)
// -----------------------------------------------------------------------------
static void acquisitionTask(void *arg) {
    (void)arg;

    // Small chunk buffers in internal RAM (DMA-safe, no PSRAM cache concerns).
    static int32_t micChunk[MIC_CHUNK_FRAMES * MIC_CHANNELS];
    static uint32_t adcChunk[ADC_CHUNK_BYTES / sizeof(uint32_t)];

    for (;;) {
        // ---- MIC (I2S0) ----
        size_t bytesRead = 0;
        if (i2s_read(I2S_NUM_0, micChunk, sizeof(micChunk), &bytesRead,
                     pdMS_TO_TICKS(100)) == ESP_OK && bytesRead > 0) {
            uint32_t frames = bytesRead / (MIC_CHANNELS * sizeof(int32_t));
            for (uint32_t i = 0; i < frames; i++) {
                // I2S_CHANNEL_FMT_RIGHT_LEFT -> [RIGHT, LEFT] per frame.
                // INMP441 L/R: GND = LEFT (top), VDD = RIGHT (bottom).
                int32_t rawRight = micChunk[2 * i];        // bottom
                int32_t rawLeft  = micChunk[2 * i + 1];    // top
                int16_t top      = (int16_t)(rawLeft  >> 16); // 24-bit left-justified
                int16_t bottom   = (int16_t)(rawRight >> 16);

                uint32_t idx = (g_micIdx % MIC_FRAMES_WINDOW) * 2;
                g_micRing[idx]     = top;
                g_micRing[idx + 1] = bottom;
                g_micIdx++;

                uint32_t aTop = (uint32_t)(top < 0 ? -top : top);
                uint32_t aBot = (uint32_t)(bottom < 0 ? -bottom : bottom);
                g_micFloor[0] = emaToward(g_micFloor[0], aTop);
                g_micFloor[1] = emaToward(g_micFloor[1], aBot);

                if (g_calibrating) {
                    calibAccum(0, top);
                    calibAccum(1, bottom);
                }

                if (!g_capturing) {
                    if (aTop > g_micFloor[0] + MIC_TRIGGER_MARGIN && aTop >= MIC_MIN_AMPLITUDE)
                        attemptTrigger(TRIGGER_MIC_TOP);
                    else if (aBot > g_micFloor[1] + MIC_TRIGGER_MARGIN && aBot >= MIC_MIN_AMPLITUDE)
                        attemptTrigger(TRIGGER_MIC_BOTTOM);
                }
            }
        }

        // ---- PIEZO (ADC1 continuous DMA) ----
        uint32_t adcBytes = 0;
        if (adc_digi_read_bytes((uint8_t *)adcChunk, ADC_CHUNK_BYTES, &adcBytes,
                                50) == ESP_OK && adcBytes > 0) {
            uint32_t words = adcBytes / sizeof(uint32_t);
            for (uint32_t i = 0; i + 1 < words; i += 2) {
                // 12-bit format: data[11:0], channel[15:12]. Order matches the
                // configured pattern [ceiling, floor], but demux by tag for safety.
                uint16_t w0 = (uint16_t)adcChunk[i];
                uint16_t w1 = (uint16_t)adcChunk[i + 1];
                uint8_t  c0 = (w0 >> 12) & 0x0F;
                int16_t ceiling = (c0 == PIEZO_CEILING_ADC_CH) ? (int16_t)(w0 & 0x0FFF)
                                                               : (int16_t)(w1 & 0x0FFF);
                int16_t floor   = (c0 == PIEZO_FLOOR_ADC_CH)   ? (int16_t)(w0 & 0x0FFF)
                                                               : (int16_t)(w1 & 0x0FFF);

                uint32_t idx = (g_piezoIdx % PIEZO_FRAMES_WINDOW) * 2;
                g_piezoRing[idx]     = ceiling;
                g_piezoRing[idx + 1] = floor;
                g_piezoIdx++;

                g_piezoFloor[0] = emaToward(g_piezoFloor[0], (uint32_t)ceiling);
                g_piezoFloor[1] = emaToward(g_piezoFloor[1], (uint32_t)floor);

                int32_t devC = (int32_t)ceiling - (int32_t)g_piezoFloor[0];
                int32_t devF = (int32_t)floor   - (int32_t)g_piezoFloor[1];
                uint32_t aC = (uint32_t)(devC < 0 ? -devC : devC);
                uint32_t aF = (uint32_t)(devF < 0 ? -devF : devF);

                if (g_calibrating) {
                    calibAccum(2, devC);
                    calibAccum(3, devF);
                }

                if (!g_capturing) {
                    if (aC > PIEZO_TRIGGER_MARGIN && aC >= PIEZO_MIN_AMPLITUDE)
                        attemptTrigger(TRIGGER_PIEZO_CEILING);
                    else if (aF > PIEZO_TRIGGER_MARGIN && aF >= PIEZO_MIN_AMPLITUDE)
                        attemptTrigger(TRIGGER_PIEZO_FLOOR);
                }
            }
        }

        // ---- Manual trigger ----
        if (g_manualTrigger) {
            g_manualTrigger = false;
            attemptTrigger(TRIGGER_MANUAL);
        }

        // ---- Calibration window management ----
        if (g_calibRequested && !g_calibrating) {
            g_calibRequested = false;
            calibReset();
            g_calibrating = true;
            g_calibStartUs = esp_timer_get_time();
            Serial.println("Calibration started (10s)...");
        }
        if (g_calibrating && (esp_timer_get_time() - g_calibStartUs) >= 10000000ULL) {
            g_calibrating = false;
            calibPrint();
        }

        // ---- Finalize a completed snapshot window ----
        if (g_capturing && (esp_timer_get_time() - g_trigStartUs) >=
                               (uint64_t)POST_TRIGGER_MS * 1000u) {
            finalizeSnapshot();
            g_capturing = false;
        }
    }
}

// -----------------------------------------------------------------------------
// Networking (Core 0)
// -----------------------------------------------------------------------------
static bool ensureWiFi() {
    if (WiFi.status() == WL_CONNECTED) return true;
    WiFi.mode(WIFI_STA);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    unsigned long start = millis();
    while (WiFi.status() != WL_CONNECTED && (millis() - start) < 20000) {
        delay(200);
    }
    return WiFi.status() == WL_CONNECTED;
}

static bool syncTime() {
    configTime(0, 0, NTP_SERVER);
    struct timeval tv;
    unsigned long start = millis();
    while ((millis() - start) < 10000) {
        if (gettimeofday(&tv, NULL) == 0 && tv.tv_sec > 1600000000) {
            g_syncEpochMs  = (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;
            g_syncUptimeUs = (int64_t)esp_timer_get_time();
            g_timeSynced   = true;
            return true;
        }
        delay(500);
    }
    return false;
}

static void postEvent(const TriggerEvent &evt) {
    NL01Header hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic[0] = 'N';
    hdr.magic[1] = 'L';
    hdr.magic[2] = '0';
    hdr.magic[3] = '1';
    hdr.version  = 1;
    hdr.flags    = FLAG_MIC_VALID | FLAG_PIEZO_VALID;
    if (g_timeSynced) {
        hdr.timestamp_ms = (uint64_t)(g_syncEpochMs +
                            ((int64_t)evt.trigUptimeUs - g_syncUptimeUs) / 1000);
    } else {
        hdr.timestamp_ms = 0;
    }
    hdr.mic_sample_rate   = MIC_SAMPLE_RATE;
    hdr.mic_samples       = evt.micSamples;
    hdr.piezo_sample_rate = PIEZO_SAMPLE_RATE;
    hdr.piezo_samples     = evt.piezoSamples;
    hdr.pre_trigger_ms    = PRE_TRIGGER_MS;
    hdr.mic_spacing_mm    = MIC_SPACING_MM;
    hdr.piezo_spacing_mm  = PIEZO_SPACING_MM;
    hdr.trigger_source    = evt.source;

    const size_t micBytes   = evt.micSamples * MIC_CHANNELS * sizeof(int16_t);
    const size_t piezoBytes = evt.piezoSamples * PIEZO_CHANNELS * sizeof(int16_t);
    const size_t total      = sizeof(hdr) + micBytes + piezoBytes;

    memcpy(g_packetBuf, &hdr, sizeof(hdr));
    memcpy(g_packetBuf + sizeof(hdr), g_micSnap[evt.bufIndex], micBytes);
    memcpy(g_packetBuf + sizeof(hdr) + micBytes, g_piezoSnap[evt.bufIndex], piezoBytes);

    WiFiClient client;
    HTTPClient http;
    http.setTimeout(10000);
    http.begin(client, SERVER_INGEST_URL);
    http.addHeader("Content-Type", "application/octet-stream");
    int code = http.POST(g_packetBuf, total);
    http.end();

    Serial.printf("POST src=%u bytes=%u -> HTTP %d\n",
                  (unsigned)evt.source, (unsigned)total, code);
}

// -----------------------------------------------------------------------------
// Serial console (Core 0)
// -----------------------------------------------------------------------------
static void handleSerial() {
    while (Serial.available() > 0) {
        char c = Serial.read();
        if (c == 't' || c == 'T') {
            Serial.println("Manual trigger");
            g_manualTrigger = true;
        } else if (c == 'c' || c == 'C') {
            Serial.println("Requesting 10s calibration");
            g_calibRequested = true;
        }
    }
}

// -----------------------------------------------------------------------------
// Uploader task (Core 0)
// -----------------------------------------------------------------------------
static void uploaderTask(void *arg) {
    (void)arg;

    setLed(0, 255, 0);   // green = idle

    Serial.println("Connecting Wi-Fi...");
    if (ensureWiFi()) {
        Serial.printf("Wi-Fi connected: %s\n", WiFi.localIP().toString().c_str());
    } else {
        Serial.println("Wi-Fi unavailable (continuing without network)");
    }
    if (syncTime()) {
        Serial.println("NTP time synced");
    } else {
        Serial.println("NTP sync failed (timestamps will be 0)");
    }

    uint8_t  ledSource = 0;
    uint64_t lastSyncAttemptUs = esp_timer_get_time();

    for (;;) {
        TriggerEvent evt;
        if (xQueueReceive(g_evtQueue, &evt, pdMS_TO_TICKS(20)) == pdTRUE) {
            setLed(255, 255, 0);               // yellow = uploading
            ensureWiFi();
            postEvent(evt);
            xQueueSend(g_freeBufQueue, &evt.bufIndex, portMAX_DELAY);
            g_pendingSource = 0;
            ledSource = 0;
            setLed(0, 255, 0);                 // green = idle
        } else {
            uint8_t ps = g_pendingSource;
            if (ps != 0 && ps != ledSource) {
                ledSource = ps;
                setLedForSource(ps);
            }
        }

        // Periodic NTP re-sync while unsynced.
        if (!g_timeSynced && (esp_timer_get_time() - lastSyncAttemptUs) >= 30000000ULL) {
            lastSyncAttemptUs = esp_timer_get_time();
            if (ensureWiFi()) syncTime();
        }

        handleSerial();
    }
}

// -----------------------------------------------------------------------------
// Arduino entry points
// -----------------------------------------------------------------------------
void setup() {
    Serial.begin(115200);
    delay(200);
    Serial.println();
    Serial.println("NL01 ESP32-S3-N16R8 firmware");

    if (!psramFound()) {
        fatal("PSRAM not found (expected 8 MB Octal PSRAM)");
    }
    Serial.printf("PSRAM size: %u bytes\n", (unsigned)ESP.getPsramSize());

    g_micRing = (int16_t *)ps_malloc(MIC_FRAMES_WINDOW * MIC_CHANNELS * sizeof(int16_t));
    g_piezoRing = (int16_t *)ps_malloc(PIEZO_FRAMES_WINDOW * PIEZO_CHANNELS * sizeof(int16_t));
    for (uint8_t i = 0; i < SNAPSHOT_BUFFERS; i++) {
        g_micSnap[i] = (int16_t *)ps_malloc(MIC_FRAMES_WINDOW * MIC_CHANNELS * sizeof(int16_t));
        g_piezoSnap[i] = (int16_t *)ps_malloc(PIEZO_FRAMES_WINDOW * PIEZO_CHANNELS * sizeof(int16_t));
    }
    g_packetBuf = (uint8_t *)ps_malloc(sizeof(NL01Header) +
                                       MIC_FRAMES_WINDOW * MIC_CHANNELS * sizeof(int16_t) +
                                       PIEZO_FRAMES_WINDOW * PIEZO_CHANNELS * sizeof(int16_t));

    if (!g_micRing || !g_piezoRing || !g_packetBuf ||
        !g_micSnap[0] || !g_micSnap[1] || !g_piezoSnap[0] || !g_piezoSnap[1]) {
        fatal("PSRAM allocation failed");
    }
    Serial.printf("Buffers allocated in PSRAM (window %u/%u frames)\n",
                  (unsigned)MIC_FRAMES_WINDOW, (unsigned)PIEZO_FRAMES_WINDOW);

    initI2S();
    initADC();

    g_evtQueue     = xQueueCreate(SNAPSHOT_BUFFERS, sizeof(TriggerEvent));
    g_freeBufQueue = xQueueCreate(SNAPSHOT_BUFFERS, sizeof(uint8_t));
    for (uint8_t i = 0; i < SNAPSHOT_BUFFERS; i++) {
        xQueueSend(g_freeBufQueue, &i, 0);
    }

    // Core 1 = acquisition, Core 0 = uploader.
    xTaskCreatePinnedToCore(acquisitionTask, "acq", 8192, nullptr, 5, nullptr, 1);
    xTaskCreatePinnedToCore(uploaderTask,    "upl", 8192, nullptr, 4, nullptr, 0);

    Serial.println("Ready. Commands: t=manual trigger, c=10s calibration");
}

void loop() {
    delay(1000);
}
