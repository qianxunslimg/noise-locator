#include "gpio4.h"
#include <cassert>
#include <cstring>

using namespace gpio4;

int main() {
    Swing quiet, tap, extreme;
    for (unsigned i=0; i<BLOCK; ++i) {
        quiet.add(i==203 ? 245 : 19);
        tap.add(i>=200 && i<220 ? 54 : 19);
        extreme.add(i<20 ? 4095 : 0);
    }
    assert(quiet.range()==0 && tap.range()==35 && extreme.range()==4095);
    tap=Swing{};
    assert(tap.range()==0);
    Settings s={};
    char good[]="54657374,3132333435363738,192.168.0.100,8765";
    assert(parse(good,s));
    assert(strcmp(s.ssid,"Test")==0 && s.port==8765 && valid(s));
    char shortPass[]="0102,3132,192.168.0.1,80";
    char injection[]="540a,3132333435363738,192.168.0.1,80";
    char invalidIp[]="41,3132333435363738,172.32.0.1,80";
    char zeroPort[]="41,3132333435363738,,0";
    char invalidHex[]="GG,3132333435363738,,80";
    assert(!parse(shortPass,s) && !parse(injection,s) && !parse(invalidIp,s));
    assert(!parse(zeroPort,s) && !parse(invalidHex,s));
    assert(s.port==8765 && strcmp(s.ssid,"Test")==0);
    assert(privateAddress("10.0.0.1") && privateAddress("172.31.9.1"));
    assert(!privateAddress("192.168.2.256") && !privateAddress("127.0.0.1"));

    static Summary data[CAPACITY];
    History ring={data,0};
    Summary out;
    assert(!ring.get(0,out));
    for (unsigned i=0;i<CAPACITY+10;i++) ring.push({i,0,20,0});
    assert(ring.first()==10 && !ring.get(9,out));
    assert(ring.get(10,out) && out.uptime==10);
    assert(ring.get(CAPACITY+9,out) && out.uptime==CAPACITY+9);
    assert(!ring.get(CAPACITY+10,out));
}
