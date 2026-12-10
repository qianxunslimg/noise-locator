#pragma once

#include <stdint.h>
#include <stddef.h>

// -----------------------------------------------------------------------------
// NL01 event wire protocol
//
// The header below is packed and little-endian and matches the Python side
// `struct.Struct('<4sHHQIIIIIHHB7s')` exactly (48 bytes).
//
// Immediately following the header, the binary payload is laid out as:
//   [0 .. mic_samples*2*2)        : mic_samples*2 x int16_t, interleaved
//                                   [top, bottom]
//   [mic_samples*4 .. end)        : piezo_samples*2 x int16_t, interleaved
//                                   [ceiling, floor]
// -----------------------------------------------------------------------------

enum TriggerSource : uint8_t {
    TRIGGER_PIEZO_CEILING = 1,
    TRIGGER_PIEZO_FLOOR   = 2,
    TRIGGER_MIC_TOP       = 3,
    TRIGGER_MIC_BOTTOM    = 4,
    TRIGGER_MANUAL        = 5,
};

enum NL01Flags : uint16_t {
    FLAG_MIC_VALID   = (1u << 0),  // mic payload present
    FLAG_PIEZO_VALID = (1u << 1),  // piezo payload present
    FLAG_SIMULATED   = (1u << 2),  // data was synthesised, not captured
    FLAG_ALIGNMENT_ESTIMATED = (1u << 3), // I2S/ADC 跨外设对齐为软件估计
};

struct NL01Header {
    char     magic[4];          // {'N','L','0','1'}
    uint16_t version;           // 1
    uint16_t flags;             // bit0 mic_valid, bit1 piezo_valid, bit2 simulated, bit3 alignment_estimated
    uint64_t timestamp_ms;      // UTC epoch milliseconds (0 if unsynced)
    uint32_t mic_sample_rate;   // 48000
    uint32_t mic_samples;       // number of stereo frames
    uint32_t piezo_sample_rate; // 20000
    uint32_t piezo_samples;     // number of dual-channel frames
    uint32_t pre_trigger_ms;    // 500
    uint16_t mic_spacing_mm;    // 800
    uint16_t piezo_spacing_mm;  // 2800
    uint8_t  trigger_source;    // 1=piezo_ceiling, 2=piezo_floor, 3=mic_top,
                                // 4=mic_bottom, 5=manual
    uint8_t  reserved[7];
} __attribute__((packed));

static_assert(sizeof(NL01Header) == 48, "NL01Header must be 48 bytes");
