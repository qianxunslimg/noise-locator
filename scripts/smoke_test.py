"""对指定开发服务运行 HTTP 闭环；只创建并删除本脚本自己的模拟事件。"""

import argparse
import io
import json
import urllib.request
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    event_ids = []

    def request(path, payload=None, method=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as response:
            body = response.read()
            return json.loads(body) if "application/json" in response.headers.get("Content-Type", "") else body

    assert request("/health")["status"] == "ok"
    assert b"<html" in request("/")
    try:
        for scenario in ("upstairs_impact", "downstairs_impact", "upstairs_airborne", "same_floor"):
            event = request("/api/simulate", {"scenario": scenario})
            event_ids.append(event["id"])
            path = "/api/events/" + event["id"]
            detail = request(path)
            assert detail["calibration"] and detail["analysis_version"]
            assert detail["mic_top_peak"] is not None
            waveform = request(path + "/waveform?start_ms=-5&end_ms=5")
            assert waveform["t_mic_ms"] and not waveform["decimated"]
            assert request(path + "/audio.wav")[:4] == b"RIFF"
            with zipfile.ZipFile(io.BytesIO(request(path + "/export.zip"))) as archive:
                assert "manifest.json" in archive.namelist()
            print(scenario, detail["decision"]["classification"], "OK")
        print("HTTP_SMOKE_OK")
    finally:
        for event_id in event_ids:
            request("/api/events/" + event_id, method="DELETE")


if __name__ == "__main__":
    main()
