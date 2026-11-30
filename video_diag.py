"""诊断 H264 视频帧：看 depacketizer 交给解码器的字节到底是什么。"""
import time

import go2_link  # 应用全部连接修复
from go2_link import Go2Link
from aiortc.codecs.h264 import H264Decoder

stat = {"n": 0, "err": 0, "ok": 0, "nals": set()}
_orig_decode = H264Decoder.decode


def decode(self, encoded_frame):
    stat["n"] += 1
    d = encoded_frame.data
    if stat["n"] <= 10:
        nals = []
        for i in range(len(d) - 4):
            if d[i:i + 4] == b"\x00\x00\x00\x01":
                nals.append(d[i + 4] & 0x1F)
        print("[h264] #%d len=%d head=%s NAL=%s" % (
            stat["n"], len(d), d[:12].hex(), sorted(set(nals))), flush=True)
    nals_set = {d[i + 4] & 0x1F for i in range(len(d) - 4)
                if d[i:i + 4] == b"\x00\x00\x00\x01"}
    stat["nals"].update(nals_set)
    if {5, 7, 8} <= nals_set and not stat.get("dumped"):
        with open("idr.bin", "wb") as fp:
            fp.write(d)
        stat["dumped"] = True
        print("[h264] 已保存 idr.bin len=%d" % len(d), flush=True)
    try:
        frames = _orig_decode(self, encoded_frame)
        stat["ok"] += 1
        if stat["n"] <= 3:
            print("[h264] #%d 解出 %d 帧" % (stat["n"], len(frames)), flush=True)
        return frames
    except Exception as e:
        stat["err"] += 1
        if stat["n"] <= 3:
            print("[h264] #%d 解码异常: %s %s" % (stat["n"], type(e).__name__, e),
                  flush=True)
        raise


H264Decoder.decode = decode

link = Go2Link()
ok = link.connect(retries=2, timeout=20)
print("[*] 连接:", ok, flush=True)
time.sleep(6)
print("\n===== 视频诊断 =====", flush=True)
print("  解码调用 :", stat["n"], "| 成功:", stat["ok"], "| 异常:", stat["err"], flush=True)
print("  帧数     :", link.frame_count, "| track_seen:", link.track_seen, flush=True)
print("  video_error:", link.video_error, flush=True)
f = link.get_frame()
if f is not None:
    print("  帧形状   :", f.shape, flush=True)
link.close()
