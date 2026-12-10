#pragma once
#include <stdint.h>
#include <string.h>

namespace noise {

// ESP32-S3 TYPE2: data[11:0], reserved[12], channel[16:13], unit[17]。
// 保留跨 DMA 块的半帧；异常标签不能静默拼成另一通道。
struct AdcPairDecoder {
    int16_t ceiling = 0;
    bool pending = false;
    enum Result { waiting, complete, invalid };

    Result push(uint32_t word, int16_t &top, int16_t &bottom) {
        const unsigned unit = (word >> 17) & 1;
        const unsigned channel = (word >> 13) & 15;
        const int16_t value = word & 0xfff;
        if (unit != 0 || (channel != 3 && channel != 4)) {
            pending = false;
            return invalid;
        }
        if (channel == 3) {
            const bool duplicate = pending;
            ceiling = value;
            pending = true;
            return duplicate ? invalid : waiting;
        }
        if (!pending) return invalid;
        pending = false;
        top = ceiling;
        bottom = value;
        return complete;
    }
};

struct NoiseFloor {
    int64_t fixed = 0;
    bool initialized = false;
    uint32_t update(uint32_t sample) {
        const int64_t target = static_cast<int64_t>(sample) << 16;
        if (!initialized) { fixed = target; initialized = true; }
        else fixed += (target - fixed) / 1024;
        return static_cast<uint32_t>(fixed >> 16);
    }
};

// 写入位置为下一帧；只有整个窗口已到齐且历史尚未覆盖，才允许复制。
struct CaptureWindow {
    uint64_t start = 0;
    uint64_t end = 0;
    bool armed = false;
    bool arm(uint64_t trigger, uint32_t pre, uint32_t post) {
        if (trigger < pre) return false;
        start = trigger - pre;
        end = trigger + post;
        armed = true;
        return true;
    }
    bool ready(uint64_t written) const { return armed && written >= end; }
    bool overwritten(uint64_t written, uint32_t capacity) const {
        return armed && written > start + capacity;
    }
};

// 将最近一次读取的样本与单调时钟关联。跨外设对齐仍是软件估计。
inline uint64_t estimateIndex(uint64_t written, uint64_t lastSampleUs,
                              uint64_t triggerUs, uint32_t rate) {
    const int64_t delta = static_cast<int64_t>(triggerUs) - static_cast<int64_t>(lastSampleUs);
    const int64_t index = static_cast<int64_t>(written) - 1 + delta * rate / 1000000;
    return index < 0 ? 0 : static_cast<uint64_t>(index);
}

// 最多两次连续拷贝，避免在采集任务中逐帧做 64 位取模。
inline void copyWindow(int16_t *destination, const int16_t *ring, uint32_t capacity,
                       uint64_t start, uint32_t frames) {
    const uint32_t offset = start % capacity;
    const uint32_t available = capacity - offset;
    const uint32_t first = frames < available ? frames : available;
    memcpy(destination, ring + 2 * offset, first * 2 * sizeof(int16_t));
    if (frames > first)
        memcpy(destination + 2 * first, ring, (frames - first) * 2 * sizeof(int16_t));
}
}  // namespace noise
