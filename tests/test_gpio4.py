"""单路模式使用独立的串口协议、触发片段和按秒汇总。"""

import csv
import shutil
import subprocess
from pathlib import Path

import pytest
from desktop.recorder import (
    Reading,
    Writer,
    decode,
    decode_swing,
    encode_config,
    export_history,
    parse_info,
    read_event,
    recent_files,
)
from fastapi.testclient import TestClient
from server import storage
from server.app import app

ROOT = Path(__file__).resolve().parents[1]


def sample(i, peak=100):
    return Reading(1750000000 + i / 20, i / 20, i, 0, 19, peak, 15, int(peak == 4095))


def test_live_parse_and_invalid_blocks():
    assert decode(b"A4,8,0,20,4095,7,4\r\n", 1, 2).peak == 4095
    for row in (
        b"A4,0,0,20,4096,7,4",
        b"RGB Demo",
        b"A4,1,0,20,19,0,0",
        b"A4,1,0,20,400,998,3",
        b"NL4,END",
        b"A4,123,0,20,123",
    ):
        assert decode(row, 1, 2) is None


def test_peak_capture_replay_and_daily_rollup(tmp_path):
    sink = Writer(tmp_path, lambda msg: None)
    for i in range(89):
        sink.add(sample(i, 4095 if i in (14, 32) else 100), 350)
    sink.close()
    paths = recent_files(tmp_path)
    assert len(paths) == 1
    _, pts, threshold, clipped = read_event(paths[0])
    assert pts[0][0] == -0.5 and pts[-1][0] == 3.4 and threshold == 350
    assert clipped == 2 and max(p[1] for p in pts) == 4095
    rows = list(
        csv.reader(next((tmp_path / "每秒汇总").glob("*.csv")).read_text("utf-8-sig").splitlines())
    )
    assert len(rows) == 6 and sum(int(r[2]) for r in rows[1:]) == 89
    assert rows[1][5] == "4095"


def test_swing_pairs_only_with_matching_group():
    raw = b"A4,36,0,24,78,176,0"
    assert decode(raw, 1, 2, decode_swing(b"V4,36,34")).swing == 34
    assert decode(raw, 1, 2, decode_swing(b"V4,35,34")).swing is None
    assert decode(raw, 1, 2, decode_swing(b"V4,36,83")).swing is None
    assert decode(raw, 1, 2).swing is None
    for s in (b"V4,2,4096", b"V4,3,-1", b"V4,2,3,4", b"V4,4294967296,1"):
        assert decode_swing(s) is None


def test_subthreshold_vibration_visible_and_saved(tmp_path):
    # 原始峰值很低，连续三组短窗振幅越过背景，应该合为同一次触发。
    events = []
    writer = Writer(tmp_path, events.append)
    for i in range(82):
        swing = {15: 21, 16: 34, 17: 27}.get(i, 7)
        writer.add(sample(i, 78 if i == 16 else 100)._replace(swing=swing), 350)
    writer.close()
    paths = recent_files(tmp_path)
    assert len(paths) == 1 and "振幅触发" in paths[0].name
    _, pts, lim, _, amps, amp_limit = read_event(paths[0], with_swing=True)
    assert len(amps) == len(pts)
    assert max(r[1] for r in amps) == 34 and amp_limit == 18
    assert max(r[1] for r in pts) < lim
    assert [r[0] for r in events if r[0] in ("trigger", "event")] == ["trigger", "event"]
    daily = next((tmp_path / "每秒汇总").glob("*_含振幅.csv"))
    rows = list(csv.DictReader(daily.open(encoding="utf-8-sig")))
    assert rows[0]["最大振幅"] == "34" and sum(int(r["振幅组数"]) for r in rows) == 82


def test_swing_disabled_and_legacy_readback(tmp_path):
    writer = Writer(tmp_path, lambda msg: None)
    for i in range(75):
        writer.add(sample(i, 190)._replace(swing=45), 350, swing_limit=0)
    writer.close()
    assert not recent_files(tmp_path)
    path = tmp_path / "early.csv"
    path.write_text("旧标题\n2026-01-01,0,12,0,21,450,0,0,350\n", encoding="utf-8")
    assert read_event(path, with_swing=True)[4:] == ([], 0)


def test_serial_gap_does_not_join_captures(tmp_path):
    sink = Writer(tmp_path, lambda msg: None)
    for i in (0, 1, 2, 20, 21, 22):
        sink.add(sample(i), 350, manual=i in (1, 21))
    sink.close()
    paths = recent_files(tmp_path)
    assert len(paths) == 2 and all("中断" in p.name for p in paths)
    assert all(len(read_event(p)[1]) == 3 for p in paths)


def test_usb_network_configuration():
    data = encode_config("家中 WiFi,2", "ab c,d12", "192.168.1.2", "8765")
    assert b"ab c,d12" not in data and data.count(b",") == 3 and len(data) < 240
    status = parse_info(b"NL4,INFO,abcdef00,54657374,,8765,,7,0,0,8386199")
    assert status["ssid"] == "Test" and "password" not in status
    for host in ("https://host", "8.8.8.8", "127.0.0.1", "172.32.0.1"):
        with pytest.raises(ValueError):
            encode_config("name", "password", host, "80")
    for bad in ("", "000", "65536", "hello"):
        with pytest.raises(ValueError):
            encode_config("name", "password", "", bad)
    with pytest.raises(ValueError):
        encode_config("123", "x", "", "8765")


def test_history_export_is_separate(tmp_path):
    f = export_history(tmp_path, "b00ba123", [("now", 1, 10, 54, 0)])
    assert f.read_text(encoding="utf-8-sig").splitlines()[1] == "now,1,10,54,0"
    assert not recent_files(tmp_path)


def test_wifi_summaries_distinct_idempotent_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIR", str(tmp_path))
    with TestClient(app) as api:
        url = "/api/gpio4/ingest"
        packet = {"boot": "ab123456", "rows": [[0, 1000, 19, 289, 0], [1, 2, 20, 4095, 4]]}
        assert api.post(url, json=packet).content == b'{"ok":true}'
        initial = api.get("/api/gpio4").json()["rows"]
        assert len(initial) == 2 and initial[0]["peak"] == 4095
        packet["rows"][0][1] += 2000
        assert api.post(url, json=packet).status_code == 200
        assert api.get("/api/gpio4").json()["rows"] == initial
        packet["rows"][0][3] = 999
        assert api.post(url, json=packet).status_code == 409
        assert api.post(url, content=b"x" * 4097).status_code == 413
        for rows in ([], [[2, 0, 25, 4096, 1]], [[2, 0, 5, 3, 0]], [[2, 0, 2, 22, 0]] * 31):
            assert api.post(url, json={"boot": "ab123456", "rows": rows}).status_code == 422
        assert api.get("/gpio4").status_code == 200
        assert api.get("/api/gpio4?limit=3601").status_code == 422


def test_gpio4_on_host(tmp_path):
    if not shutil.which("g++"):
        pytest.skip("需要 g++")
    target = tmp_path / "gpio4"
    subprocess.run(
        [
            "g++",
            "-std=c++11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(ROOT / "firmware/include"),
            str(ROOT / "tests/gpio4_test.cpp"),
            "-o",
            str(target),
        ],
        check=True,
    )
    subprocess.run([str(target)], check=True)
