// ESP32-S3-N16R8 noise-locator firmware
//
// Hybrid Arduino / ESP-IDF implementation:
//   * Core 1 ("acq"): continuously samples I2S0 (2x INMP441) + ADC1 DMA
//     (2x piezo) into PSRAM ring buffers, tracks a dynamic noise floor,
//     detects threshold crossings and freezes a software-aligned 4-channel
//     pre/post-trigger snapshot.
//   * Core 0 ("upl"): Wi-Fi, NTP time sync, HTTP POST of the NL01 packet,
//     onboard RGB LED state and the serial command console.

#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>

#include <math.h>
#include <atomic>
#include <sys/time.h>
#include <esp_timer.h>
#include <driver/i2s.h>
#include <driver/adc.h>
#include <esp32-hal-psram.h>
#include <esp32-hal-rgb-led.h>

#include "config.h"
#include "protocol.h"
#include "capture.h"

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

// 两路均非阻塞轮询，互不限制吞吐量；块大小不用于证明同步。
static const uint32_t MIC_CHUNK_FRAMES = 256;   // 约 5.33ms
static const uint32_t ADC_CHUNK_BYTES  = 2048;   // 256 双通道帧；TYPE2 每次转换占 4B

// 环形区额外保留 500ms，容纳块边界和软件调度的尾部超出。
static const uint32_t MIC_RING_FRAMES = MIC_FRAMES_WINDOW + MIC_SAMPLE_RATE / 2;
static const uint32_t PIEZO_RING_FRAMES = PIEZO_FRAMES_WINDOW + PIEZO_SAMPLE_RATE / 2;
static noise::CaptureWindow g_micWindow, g_piezoWindow;
static noise::AdcPairDecoder g_adcDecoder;
static QueueHandle_t g_i2sEvents = nullptr;
static uint64_t g_micLastUs = 0, g_piezoLastUs = 0;
static uint32_t g_captureDropped = 0, g_dmaResets = 0;
static uint32_t g_eventSequence = 0, g_bootNonce = 0;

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
static uint64_t g_micIdx   = 0;   // ring write index, in frames
static uint64_t g_piezoIdx = 0;

static noise::NoiseFloor g_micFloor[MIC_CHANNELS];    // EMA of |sample|
static noise::NoiseFloor g_piezoFloor[PIEZO_CHANNELS];    // EMA of raw ADC (DC)

static volatile bool     g_capturing   = false;
static volatile uint8_t  g_trigSource  = TRIGGER_MANUAL;
static volatile uint64_t g_trigStartUs = 0;
static volatile uint64_t g_trigUptimeUs = 0;
static uint8_t           g_snapIdx     = 0;
static uint64_t          g_lastTriggerUs = 0;

// Cross-task signals.
static std::atomic<bool> g_manualTrigger{false};
static std::atomic<uint8_t> g_pendingSource{0};   // set by acq on trigger
static std::atomic<bool> g_calibRequested{false};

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
    uint32_t sequence;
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
    cfg.dma_buf_count        = 16;
    cfg.dma_buf_len          = 256;                          // 256 frames * 8 B = 2 KB
    cfg.use_apll             = false;                        // S3 使用 PLL 时钟；实测采样率见验收文档
    ESP_ERROR_CHECK(i2s_driver_install(I2S_NUM_0, &cfg, 64, &g_i2sEvents));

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
    initCfg.max_store_buf_size  = 16384;
    initCfg.conv_num_each_intr  = 256;    // bytes per interrupt
    initCfg.adc1_chan_mask      = (1u << PIEZO_CEILING_ADC_CH) |
                                  (1u << PIEZO_FLOOR_ADC_CH);
    initCfg.adc2_chan_mask      = 0;
    ESP_ERROR_CHECK(adc_digi_initialize(&initCfg));

    static adc_digi_pattern_config_t pattern[PIEZO_CHANNELS];
    pattern[0].atten     = ADC_ATTEN_DB_12;
    pattern[0].channel   = PIEZO_CEILING_ADC_CH;
    pattern[0].unit      = 0;  // pattern 使用零基编号：ADC1 = 0
    pattern[0].bit_width = SOC_ADC_DIGI_MAX_BITWIDTH;
    pattern[1].atten     = ADC_ATTEN_DB_12;
    pattern[1].channel   = PIEZO_FLOOR_ADC_CH;
    pattern[1].unit      = 0;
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
static void attemptTrigger(uint8_t source, uint64_t triggerUs) {
    if (g_capturing || g_micIdx <= MIC_PRE_FRAMES || g_piezoIdx <= PIEZO_PRE_FRAMES) return;
    if (triggerUs < g_lastTriggerUs ||
        triggerUs - g_lastTriggerUs < (uint64_t)TRIGGER_COOLDOWN_MS * 1000u) return;

    // 最近已读样本关联到同一个单调时钟；同一对通道共用样本下标。
    // DMA 读取延迟/外设时钟误差尚须实板标定，包头明确标记估计对齐。
    const uint64_t mi = noise::estimateIndex(g_micIdx, g_micLastUs, triggerUs, MIC_SAMPLE_RATE);
    const uint64_t pi = noise::estimateIndex(g_piezoIdx, g_piezoLastUs, triggerUs, PIEZO_SAMPLE_RATE);
    if (mi < MIC_PRE_FRAMES || pi < PIEZO_PRE_FRAMES) return;
    uint8_t buf = 0;
    if (xQueueReceive(g_freeBufQueue, &buf, 0) != pdTRUE) {
        ++g_captureDropped;
        g_lastTriggerUs = triggerUs;
        return;
    }
    g_micWindow.arm(mi, MIC_PRE_FRAMES, MIC_FRAMES_WINDOW - MIC_PRE_FRAMES);
    g_piezoWindow.arm(pi, PIEZO_PRE_FRAMES, PIEZO_FRAMES_WINDOW - PIEZO_PRE_FRAMES);
    g_lastTriggerUs = triggerUs;
    g_snapIdx = buf;
    g_trigSource = source;
    g_trigStartUs = esp_timer_get_time();
    g_trigUptimeUs = triggerUs;
    g_capturing = true;
    g_pendingSource = source;
}

static void discardCapture() {
    if (g_capturing) {
        xQueueSend(g_freeBufQueue, &g_snapIdx, 0);
        g_capturing = false;
        ++g_captureDropped;
        g_pendingSource = 0;
    }
}

static void finalizeSnapshot() {
    if (g_micWindow.overwritten(g_micIdx, MIC_RING_FRAMES) ||
        g_piezoWindow.overwritten(g_piezoIdx, PIEZO_RING_FRAMES)) {
        discardCapture();
        return;
    }
    noise::copyWindow(g_micSnap[g_snapIdx], g_micRing, MIC_RING_FRAMES,
                      g_micWindow.start, MIC_FRAMES_WINDOW);
    noise::copyWindow(g_piezoSnap[g_snapIdx], g_piezoRing, PIEZO_RING_FRAMES,
                      g_piezoWindow.start, PIEZO_FRAMES_WINDOW);
    TriggerEvent evt = {};
    evt.source = g_trigSource;
    evt.bufIndex = g_snapIdx;
    evt.micSamples = MIC_FRAMES_WINDOW;
    evt.piezoSamples = PIEZO_FRAMES_WINDOW;
    evt.trigUptimeUs = g_trigUptimeUs;
    evt.sequence = ++g_eventSequence;
    if (xQueueSend(g_evtQueue, &evt, 0) != pdTRUE) discardCapture();
    g_capturing = false;
}

static void restartAcquisition() {
    discardCapture();
    ESP_ERROR_CHECK(i2s_stop(I2S_NUM_0));
    ESP_ERROR_CHECK(adc_digi_stop());
    // 清掉溢出之前排队的数据，不能把缺口两侧拼为连续采样。
    uint8_t scratch[2048];
    size_t micBytes = 0;
    uint32_t adcBytes = 0;
    do { i2s_read(I2S_NUM_0, scratch, sizeof(scratch), &micBytes, 0); } while (micBytes);
    do { adc_digi_read_bytes(scratch, sizeof(scratch), &adcBytes, 0); } while (adcBytes);
    xQueueReset(g_i2sEvents);
    g_adcDecoder = {};
    g_micIdx = g_piezoIdx = 0;
    g_micLastUs = g_piezoLastUs = 0;
    for (auto &floor : g_micFloor) floor = {};
    for (auto &floor : g_piezoFloor) floor = {};
    ESP_ERROR_CHECK(i2s_start(I2S_NUM_0));
    ESP_ERROR_CHECK(adc_digi_start());
    ++g_dmaResets;
    Serial.printf("Acquisition reset=%u dropped=%u; warming up\n", g_dmaResets, g_captureDropped);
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
    static int32_t micChunk[MIC_CHUNK_FRAMES * MIC_CHANNELS];
    static uint32_t adcChunk[ADC_CHUNK_BYTES / sizeof(uint32_t)];
    uint64_t lastStatsUs = 0;
    for (;;) {
        bool received = false;
        bool fault = false;
        i2s_event_t i2sEvent;
        while (xQueueReceive(g_i2sEvents, &i2sEvent, 0) == pdTRUE) {
            if (i2sEvent.type == I2S_EVENT_RX_Q_OVF || i2sEvent.type == I2S_EVENT_DMA_ERROR) fault = true;
        }
        if (fault) { restartAcquisition(); continue; }

        size_t bytesRead = 0;
        const esp_err_t micResult = i2s_read(I2S_NUM_0, micChunk, sizeof(micChunk), &bytesRead, 0);
        if (micResult != ESP_OK && micResult != ESP_ERR_TIMEOUT) fault = true;
        if (bytesRead % (MIC_CHANNELS * sizeof(int32_t))) fault = true;
        if (!fault && bytesRead > 0) {
            received = true;
            const uint32_t frames = bytesRead / (MIC_CHANNELS * sizeof(int32_t));
            const uint64_t endUs = esp_timer_get_time();
            for (uint32_t i = 0; i < frames; i++) {
                const int16_t top = micChunk[2 * i + MIC_SWAP_CHANNELS] >> 16;
                const int16_t bottom = micChunk[2 * i + (1 - MIC_SWAP_CHANNELS)] >> 16;
                const uint32_t idx = (g_micIdx % MIC_RING_FRAMES) * 2;
                g_micRing[idx] = top;
                g_micRing[idx + 1] = bottom;
                ++g_micIdx;
                g_micLastUs = endUs - (uint64_t)(frames - i - 1) * 1000000 / MIC_SAMPLE_RATE;
                const uint32_t aTop = abs((int)top), aBot = abs((int)bottom);
                const uint32_t floorTop = g_micFloor[0].update(aTop);
                const uint32_t floorBottom = g_micFloor[1].update(aBot);
                if (g_calibrating) { calibAccum(0, top); calibAccum(1, bottom); }
                if (aTop > floorTop + MIC_TRIGGER_MARGIN && aTop >= MIC_MIN_AMPLITUDE)
                    attemptTrigger(TRIGGER_MIC_TOP, g_micLastUs);
                else if (aBot > floorBottom + MIC_TRIGGER_MARGIN && aBot >= MIC_MIN_AMPLITUDE)
                    attemptTrigger(TRIGGER_MIC_BOTTOM, g_micLastUs);
            }
        }

        uint32_t adcBytes = 0;
        const esp_err_t adcResult = adc_digi_read_bytes((uint8_t *)adcChunk, sizeof(adcChunk), &adcBytes, 0);
        if (adcResult != ESP_OK && adcResult != ESP_ERR_TIMEOUT) fault = true;
        if (adcBytes % sizeof(uint32_t)) fault = true;
        if (!fault && adcBytes > 0) {
            received = true;
            const uint32_t words = adcBytes / sizeof(uint32_t);
            const uint64_t endUs = esp_timer_get_time();
            for (uint32_t i = 0; i < words; i++) {
                int16_t ceiling, floor;
                const auto result = g_adcDecoder.push(adcChunk[i], ceiling, floor);
                if (result == noise::AdcPairDecoder::invalid) { fault = true; break; }
                if (result != noise::AdcPairDecoder::complete) continue;
                const uint32_t idx = (g_piezoIdx % PIEZO_RING_FRAMES) * 2;
                g_piezoRing[idx] = ceiling;
                g_piezoRing[idx + 1] = floor;
                ++g_piezoIdx;
                g_piezoLastUs = endUs - (uint64_t)(words - i - 1) * 1000000 / (PIEZO_SAMPLE_RATE * 2);
                const int32_t devC = ceiling - (int32_t)g_piezoFloor[0].update(ceiling);
                const int32_t devF = floor - (int32_t)g_piezoFloor[1].update(floor);
                const uint32_t aC = abs(devC), aF = abs(devF);
                if (g_calibrating) { calibAccum(2, devC); calibAccum(3, devF); }
                if (aC > PIEZO_TRIGGER_MARGIN && aC >= PIEZO_MIN_AMPLITUDE)
                    attemptTrigger(TRIGGER_PIEZO_CEILING, g_piezoLastUs);
                else if (aF > PIEZO_TRIGGER_MARGIN && aF >= PIEZO_MIN_AMPLITUDE)
                    attemptTrigger(TRIGGER_PIEZO_FLOOR, g_piezoLastUs);
            }
        }
        if (fault) { restartAcquisition(); continue; }

        if (g_manualTrigger.exchange(false)) attemptTrigger(TRIGGER_MANUAL, esp_timer_get_time());
        if (g_calibRequested.exchange(false) && !g_calibrating) {
            calibReset();
            g_calibrating = true;
            g_calibStartUs = esp_timer_get_time();
            Serial.println("Calibration started (10s)...");
        }
        if (g_calibrating && esp_timer_get_time() - g_calibStartUs >= 10000000ULL) {
            g_calibrating = false;
            calibPrint();
        }
        if (g_capturing) {
            if (g_micWindow.ready(g_micIdx) && g_piezoWindow.ready(g_piezoIdx)) finalizeSnapshot();
            else if (esp_timer_get_time() - g_trigStartUs > 4000000ULL) restartAcquisition();
        }
        if (esp_timer_get_time() - lastStatsUs >= 60000000ULL) {
            lastStatsUs = esp_timer_get_time();
            Serial.printf("Samples mic=%llu piezo=%llu dma_resets=%u dropped=%u\n",
                          (unsigned long long)g_micIdx, (unsigned long long)g_piezoIdx,
                          g_dmaResets, g_captureDropped);
        }
        if (!received) vTaskDelay(1);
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

static bool postEvent(const TriggerEvent &evt) {
    NL01Header hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic[0] = 'N';
    hdr.magic[1] = 'L';
    hdr.magic[2] = '0';
    hdr.magic[3] = '1';
    hdr.version  = 1;
    hdr.flags    = FLAG_MIC_VALID | FLAG_PIEZO_VALID | FLAG_ALIGNMENT_ESTIMATED;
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

    char key[80];
    snprintf(key, sizeof(key), "%llx-%08lx-%lu", (unsigned long long)ESP.getEfuseMac(),
             (unsigned long)g_bootNonce, (unsigned long)evt.sequence);
    for (unsigned attempt = 0; attempt < UPLOAD_MAX_ATTEMPTS; ++attempt) {
        if (ensureWiFi()) {
            WiFiClient client;
            HTTPClient http;
            http.setConnectTimeout(5000);
            http.setTimeout(10000);
            http.begin(client, SERVER_INGEST_URL);
            http.addHeader("Content-Type", "application/octet-stream");
            http.addHeader("Idempotency-Key", key);
            const int code = http.POST(g_packetBuf, total);
            http.end();
            Serial.printf("POST seq=%lu attempt=%u bytes=%u -> HTTP %d\n",
                          (unsigned long)evt.sequence, attempt + 1, (unsigned)total, code);
            if (code >= 200 && code < 300) return true;
            // 参数错误重试无效；超时、限流和服务端错误允许有限重试。
            if (code >= 400 && code < 500 && code != 408 && code != 429) return false;
        }
        if (attempt + 1 < UPLOAD_MAX_ATTEMPTS) delay(1000u << attempt);
    }
    return false;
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
            const bool uploaded = postEvent(evt);
            if (!uploaded) {
                Serial.printf("UPLOAD DROPPED seq=%lu after retries\n", (unsigned long)evt.sequence);
                setLed(255, 0, 255);
                delay(500);
            }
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

    g_micRing = (int16_t *)ps_malloc(MIC_RING_FRAMES * MIC_CHANNELS * sizeof(int16_t));
    g_piezoRing = (int16_t *)ps_malloc(PIEZO_RING_FRAMES * PIEZO_CHANNELS * sizeof(int16_t));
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

    g_bootNonce = esp_random();
    initI2S();
    initADC();

    g_evtQueue     = xQueueCreate(SNAPSHOT_BUFFERS, sizeof(TriggerEvent));
    g_freeBufQueue = xQueueCreate(SNAPSHOT_BUFFERS, sizeof(uint8_t));
    if (!g_evtQueue || !g_freeBufQueue) fatal("Queue allocation failed");
    for (uint8_t i = 0; i < SNAPSHOT_BUFFERS; i++) {
        xQueueSend(g_freeBufQueue, &i, 0);
    }

    // Core 1 = acquisition, Core 0 = uploader.
    if (xTaskCreatePinnedToCore(acquisitionTask, "acq", 8192, nullptr, 5, nullptr, 1) != pdPASS) fatal("acq task failed");
    if (xTaskCreatePinnedToCore(uploaderTask, "upl", 8192, nullptr, 4, nullptr, 0) != pdPASS) fatal("uploader task failed");

    Serial.println("Ready. Commands: t=manual trigger, c=10s calibration");
}

void loop() {
    delay(1000);
}
