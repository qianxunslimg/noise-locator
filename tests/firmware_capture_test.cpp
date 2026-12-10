// 使用生产采集状态类验证 DMA 分块、长时间计数与窗口覆盖边界。
#include "capture.h"
#include "protocol.h"
#include <cassert>
#include <cstdint>

int main() {
    noise::AdcPairDecoder decoder;
    int16_t top = 0, bottom = 0;
    assert(decoder.push((3u << 13) | 1234, top, bottom) == decoder.waiting);
    // 下一块 DMA 从 floor 开始，仍需与上一块末尾的 ceiling 配对。
    assert(decoder.push((4u << 13) | 2345, top, bottom) == decoder.complete);
    assert(top == 1234 && bottom == 2345);
    assert(decoder.push((4u << 13) | 100, top, bottom) == decoder.invalid);
    assert(decoder.push((1u << 17) | (3u << 13), top, bottom) == decoder.invalid);
    assert(decoder.push((9u << 13), top, bottom) == decoder.invalid);
    assert(decoder.push((3u << 13), top, bottom) == decoder.waiting);
    assert(decoder.push((3u << 13), top, bottom) == decoder.invalid);

    noise::CaptureWindow window;
    assert(!window.arm(100, 24000, 120000));
    const uint64_t trigger = (1ULL << 32) + 48000;  // 超过 24h，不能回绕 uint32。
    assert(window.arm(trigger, 24000, 120000));
    assert(!window.ready(trigger + 119999));
    assert(window.ready(trigger + 120000));
    assert(!window.overwritten(window.start + 168000, 168000));
    assert(window.overwritten(window.start + 168001, 168000));

    const int16_t ring[] = {10, 11, 20, 21, 30, 31, 40, 41, 50, 51, 60, 61};
    int16_t snapshot[6] = {};
    noise::copyWindow(snapshot, ring, 6, 17, 3);
    const int16_t expected[] = {60, 61, 10, 11, 20, 21};
    for (unsigned i = 0; i < 6; ++i) assert(snapshot[i] == expected[i]);

    // 首次读数直接建立 DC 基线，后续小幅漂移仍可收敛。
    noise::NoiseFloor floor;
    assert(floor.update(2048) == 2048);
    for (int i = 0; i < 20000; ++i) floor.update(2100);
    assert(floor.update(2100) >= 2099);
    assert(noise::estimateIndex(48001, 1000000, 1000500, 48000) == 48024);
    assert(noise::estimateIndex(48001, 1000000, 999500, 48000) == 47976);
    assert(sizeof(NL01Header) == 48);
}
