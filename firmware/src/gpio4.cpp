// 单路使用独立的 PlatformIO 目标。GPIO4 常采，USB 实时输出，网络默认关闭。
#include <Arduino.h>
#include <Preferences.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <driver/adc.h>
#include <atomic>
#include "config.h"
#include "gpio4.h"

using namespace gpio4;
static Settings cfg = {};
static Preferences prefs;
static History history = {};
static SemaphoreHandle_t guard;
static uint32_t bootId, dumpSeq, dumpEnd;
static bool dumping = false;
static std::atomic<uint32_t> sent(0), failed(0);
static constexpr uint32_t GROUPS = PIEZO_SAMPLE_RATE / BLOCK;
static_assert(GROUPS*BLOCK==PIEZO_SAMPLE_RATE, "需要整数个采样组");
static_assert(PIEZO_CEILING_ADC_CH==3 && PIEZO_CEILING_PIN==4, "单路模式只支持 GPIO4");

static uint32_t count() {
    xSemaphoreTake(guard,portMAX_DELAY);
    uint32_t n=history.count;
    xSemaphoreGive(guard);
    return n;
}
static bool fetchRow(uint32_t seq,Summary &r) {
    xSemaphoreTake(guard,portMAX_DELAY);
    bool ok=history.get(seq,r);
    xSemaphoreGive(guard);
    return ok;
}

static void capture(void *) {
    static uint32_t data[256];
    uint32_t seq=0, n=0, sum=0, low=4095, high=0, zero=0, clip=0;
    static_assert(PIEZO_SAMPLE_RATE==Swing::WINDOW*1000, "振幅窗口必须为 1 ms");
    Swing swing;
    unsigned groups=0, peak=0, total=0, full=0;
    for (;;) {
        uint32_t bytes=0;
        esp_err_t rc=adc_digi_read_bytes((uint8_t*)data,sizeof(data),&bytes,100);
        if (rc!=ESP_OK || bytes%4!=0 || !bytes) {
            // 数据缺口不能拼起来。跳过一组编号告知客户端。
            ++seq;
            swing=Swing{};
            low=4095;
            n=sum=high=zero=clip=groups=peak=total=full=0;
            if (rc!=ESP_ERR_TIMEOUT) {
                adc_digi_stop();
                adc_digi_start();
            }
            vTaskDelay(1);
            continue;
        }
        for (uint32_t i=0;i<bytes/4;i++) {
            if (((data[i]>>13)&31)!=PIEZO_CEILING_ADC_CH) continue;
            unsigned v=data[i]&4095;
            if (v<low) low=v;
            if (v>high) high=v;
            zero+=v==0;
            clip+=v==4095;
            sum+=v;
            swing.add(v);
            if (++n<BLOCK) continue;
            // 独立扩展行。旧客户端仍可直接读取原 A4 行。
            Serial.printf("V4,%lu,%lu\nA4,%lu,%lu,%lu,%lu,%lu,%lu\n",
                (unsigned long)seq,(unsigned long)swing.range(),(unsigned long)seq,
                (unsigned long)low,(unsigned long)(sum/BLOCK),(unsigned long)high,
                (unsigned long)zero,(unsigned long)clip);
            ++seq;
            swing=Swing{};
            total+=sum;
            full+=clip;
            if (high>peak) peak=high;
            if (++groups==GROUPS) {
                Summary r={millis(),uint16_t(total/PIEZO_SAMPLE_RATE),uint16_t(peak),uint16_t(full)};
                xSemaphoreTake(guard,portMAX_DELAY);
                history.push(r);
                xSemaphoreGive(guard);
                groups=total=peak=full=0;
            }
            low=4095;
            n=sum=high=zero=clip=0;
        }
    }
}

// 网络线程不占用采集线程。按启动标识与序号去重，积压时每批最多发 30 行。
static void upload(void *) {
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.begin(cfg.ssid,cfg.password);
    uint32_t next=0, retry=millis();
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(250));
        if (WiFi.status()!=WL_CONNECTED) {
            if (millis()-retry>=30000) {
                retry=millis();
                WiFi.reconnect();
            }
            continue;
        }
        if (!cfg.host[0]) continue;
        const uint32_t end=count();
        if (end-next>CAPACITY) next=end-CAPACITY;
        if (next>=end) continue;
        char buf[1890];
        int used=snprintf(buf,sizeof(buf),"{\"boot\":\"%08lx\",\"rows\":[",(unsigned long)bootId);
        uint32_t first=next;
        const uint32_t now=millis();
        while (next<end && next-first<30) {
            Summary r;
            if (!fetchRow(next,r)) break;
            int len=snprintf(buf+used,sizeof(buf)-used,"%s[%lu,%lu,%u,%u,%u]",
                next==first?"":",",(unsigned long)next,(unsigned long)(now-r.uptime),
                r.mean,r.peak,r.clipped);
            if (len<=0 || used+len+3>sizeof(buf)) break;
            used+=len;
            ++next;
        }
        if (first==next) continue;
        strcpy(buf+used,"]}");
        WiFiClient client;
        HTTPClient http;
        String url=String("http://")+cfg.host+":"+String(cfg.port)+"/api/gpio4/ingest";
        http.setConnectTimeout(2000);
        http.setTimeout(3000);
        int code=-1;
        if (http.begin(client,url)) {
            http.addHeader("Content-Type","application/json");
            code=http.POST((uint8_t*)buf,used+2);
            if (code==200 && http.getString()!="{\"ok\":true}") code=-1;
        }
        http.end();
        if (code==200) sent.store(next);
        else {
            next=first;
            failed.fetch_add(1);
            vTaskDelay(pdMS_TO_TICKS(4000));
        }
    }
}

static void info() {
    char hex[65]={};
    for (unsigned i=0;cfg.ssid[i];++i) snprintf(hex+i*2,3,"%02x",(unsigned char)cfg.ssid[i]);
    bool connected=cfg.ssid[0] && WiFi.status()==WL_CONNECTED;
    String ip=connected ? WiFi.localIP().toString() : String("");
    Serial.printf("NL4,INFO,%08lx,%s,%s,%u,%s,%lu,%lu,%lu,%u\n",(unsigned long)bootId,
        hex,cfg.host,cfg.port,ip.c_str(),(unsigned long)count(),(unsigned long)sent.load(),
        (unsigned long)failed.load(),(unsigned)ESP.getPsramSize());
}

static void command(char *line) {
    if (!strcmp(line,"!NL4?")) { info(); return; }
    if (!strcmp(line,"!NL4H")) {
        dumpEnd=count();
        dumpSeq=dumpEnd>CAPACITY?dumpEnd-CAPACITY:0;
        dumping=true;
        Serial.printf("NL4,BEGIN,%08lx,%lu\n",(unsigned long)bootId,(unsigned long)(dumpEnd-dumpSeq));
        return;
    }
    bool clear=!strcmp(line,"!NL4-");
    Settings next={};
    if (!clear && (strncmp(line,"!NL4=",5) || !parse(line+5,next))) {
        Serial.println("NL4,ERROR,FORMAT");
        return;
    }
    bool ok;
    if (clear) ok=!prefs.isKey("net") || prefs.remove("net");
    else ok=prefs.putBytes("net",&next,sizeof(next))==sizeof(next);
    if (!ok) {Serial.println("NL4,ERROR,NVS"); return;}
    // 绝不在串口回显口令。网络参数在重新启动后生效。
    Serial.println("NL4,SAVED");
    Serial.flush();
    delay(80);
    ESP.restart();
}

void setup() {
    Serial.setRxBufferSize(512);
    Serial.begin(115200);
    bootId=esp_random();
    if (!psramFound()) {
        Serial.println("NL4,ERROR,PSRAM");
        for (;;) delay(1000);
    }
    history.items=(Summary*)ps_calloc(CAPACITY,sizeof(Summary));
    guard=xSemaphoreCreateMutex();
    if (!guard || !history.items || !prefs.begin("nl4usb",false)) {
        Serial.println("NL4,ERROR,INIT");
        for (;;) delay(1000);
    }
    if (prefs.getBytesLength("net")==sizeof(cfg)) prefs.getBytes("net",&cfg,sizeof(cfg));
    if (!valid(cfg)) cfg=Settings{};
    adc_digi_init_config_t init={};
    init.max_store_buf_size=32768;
    init.conv_num_each_intr=256;
    init.adc1_chan_mask=1u<<PIEZO_CEILING_ADC_CH;
    ESP_ERROR_CHECK(adc_digi_initialize(&init));
    static adc_digi_pattern_config_t pattern={};
    pattern.atten=ADC_ATTEN_DB_12;
    pattern.channel=PIEZO_CEILING_ADC_CH;
    pattern.unit=0;
    pattern.bit_width=SOC_ADC_DIGI_MAX_BITWIDTH;
    adc_digi_configuration_t conf={};
    conf.pattern_num=1;
    conf.adc_pattern=&pattern;
    conf.sample_freq_hz=PIEZO_SAMPLE_RATE;
    conf.conv_mode=ADC_CONV_SINGLE_UNIT_1;
    conf.format=ADC_DIGI_OUTPUT_FORMAT_TYPE2;
    ESP_ERROR_CHECK(adc_digi_controller_configure(&conf));
    ESP_ERROR_CHECK(adc_digi_start());
    if (xTaskCreatePinnedToCore(capture,"adc4",4096,nullptr,5,nullptr,1)!=pdPASS) ESP.restart();
    if (cfg.ssid[0]) {
        if (xTaskCreatePinnedToCore(upload,"net4",10240,nullptr,2,nullptr,0)!=pdPASS)
            Serial.println("NL4,ERROR,NET");
    }
    info();
}

void loop() {
    static char line[240];
    static size_t used=0;
    static bool bad=false;
    while (Serial.available()) {
        int c=Serial.read();
        if (c=='\n') {
            line[used]=0;
            if (!bad && used) command(line);
            else if (bad) Serial.println("NL4,ERROR,FORMAT");
            memset(line,0,sizeof(line));
            used=0;
            bad=false;
        } else if (c!='\r') {
            if (used>=sizeof(line)-1 || c<32 || c>126) bad=true;
            else line[used++]=(char)c;
        }
    }
    // 分批导出，实时采集优先，不阻塞 ADC。
    if (dumping && Serial.availableForWrite()>=76) {
        Summary r;
        if (dumpSeq>=dumpEnd) {
            Serial.println("NL4,END");
            dumping=false;
        } else if (!fetchRow(dumpSeq,r)) {
            Serial.println("NL4,ERROR,OVERWRITTEN");
            dumping=false;
        } else {
            Serial.printf("H4,%lu,%lu,%u,%u,%u\n",(unsigned long)dumpSeq++,
                          (unsigned long)(millis()-r.uptime),r.mean,r.peak,r.clipped);
        }
    }
    delay(dumping?4:10);
}
