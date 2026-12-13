#pragma once
#include <stdint.h>
#include <stdio.h>
#include <string.h>

// 单路模式有独立的串口协议，不生成虚构的双麦或地板数据。
namespace gpio4 {
constexpr uint32_t CAPACITY = 3600;
constexpr uint32_t BLOCK = 1000;
// 每毫秒去掉各一个最大/最小值，再测量 50 毫秒内均值的峰峰差。
// 保留原始峰值供强振动触发，另一路统计减少单个 ADC 毛刺的影响。
struct Swing {
    static constexpr uint32_t WINDOW = 20;
    uint32_t n=0, sum=0, lo=4095, hi=0;
    uint32_t minSum=4095*(WINDOW-2), maxSum=0;
    void add(uint32_t v) {
        sum+=v;
        if (v<lo) lo=v;
        if (v>hi) hi=v;
        if (++n<WINDOW) return;
        uint32_t middle=sum-lo-hi;
        if (middle<minSum) minSum=middle;
        if (middle>maxSum) maxSum=middle;
        sum=n=hi=0;
        lo=4095;
    }
    uint32_t range() const {
        return maxSum>minSum ? (maxSum-minSum+(WINDOW-2)/2)/(WINDOW-2) : 0;
    }
};
static_assert(BLOCK%Swing::WINDOW==0, "每组应包含整数个小窗");

struct Settings {
    uint32_t tag;
    char ssid[33], password[64], host[16];
    uint16_t port;
};
constexpr uint32_t SETTINGS_TAG = 0x4e4c4101;

inline bool decimal(const char *s, unsigned limit, unsigned &v) {
    v = 0;
    if (!*s || (s[0]=='0' && s[1])) return false;
    for (; *s; ++s) {
        if (*s<'0' || *s>'9') return false;
        v = v*10 + (*s-'0');
        if (v > limit) return false;
    }
    return true;
}
inline bool privateAddress(const char *s) {
    char copy[16];
    if (strlen(s)>=sizeof(copy)) return false;
    strcpy(copy,s);
    char *p=copy;
    unsigned octets[4];
    for (int i=0;i<4;i++) {
        char *end=strchr(p,'.');
        if ((end!=nullptr)!=(i!=3)) return false;
        if (end) *end=0;
        if (!decimal(p,255,octets[i])) return false;
        if (end) p=end+1;
    }
    return octets[0]==10 || (octets[0]==192 && octets[1]==168) ||
           (octets[0]==172 && octets[1]>=16 && octets[1]<=31);
}
inline int digit(char c) {
    if (c>='0' && c<='9') return c-'0';
    if (c>='a' && c<='f') return c-'a'+10;
    if (c>='A' && c<='F') return c-'A'+10;
    return -1;
}
inline bool unpack(const char *hex,char *out,size_t size) {
    size_t n=strlen(hex);
    if ((n&1) || n/2>=size) return false;
    for (size_t i=0;i<n;i+=2) {
        int a=digit(hex[i]), b=digit(hex[i+1]);
        if (a<0 || b<0 || a*16+b<32 || a*16+b==127) return false;
        out[i/2]=(char)(a*16+b);
    }
    out[n/2]=0;
    return true;
}
inline bool valid(const Settings &s) {
    return s.tag==SETTINGS_TAG && !s.ssid[32] && !s.password[63] && !s.host[15] &&
           s.ssid[0] && strlen(s.password)>=8 && s.port && (!s.host[0] || privateAddress(s.host));
}
inline bool parse(char *raw,Settings &out) {
    char *a=strchr(raw,',');
    if (!a) return false;
    *a++=0;
    char *b=strchr(a,',');
    if (!b) return false;
    *b++=0;
    char *c=strchr(b,',');
    if (!c) return false;
    *c++=0;
    unsigned port=0;
    Settings next={};
    if (!unpack(raw,next.ssid,sizeof(next.ssid)) ||
        !unpack(a,next.password,sizeof(next.password)) ||
        strlen(b)>=sizeof(next.host) || !decimal(c,65535,port)) return false;
    next.tag=SETTINGS_TAG;
    next.port=(uint16_t)port;
    strcpy(next.host,b);
    if (!valid(next)) return false;
    out=next;
    return true;
}
struct Summary {
    uint32_t uptime;
    uint16_t mean, peak, clipped;
};
struct History {
    Summary *items;
    uint32_t count;
    void push(Summary s) {
        items[count%CAPACITY]=s;
        ++count;
    }
    uint32_t first() const {
        return count>CAPACITY ? count-CAPACITY : 0;
    }
    bool get(uint32_t seq,Summary &r) const {
        if (seq<first() || seq>=count) return false;
        r=items[seq%CAPACITY];
        return true;
    }
};
}  // namespace gpio4
