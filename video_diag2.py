"""统计修复后 H264 解码器实际产出的帧数，以及 track 回调是否被触发。"""
import time

import go2_link  # 应用全部修复（含 _h264_decode_safe）
from go2_link import Go2Link
from aiortc.codecs.h264 import H264Decoder

stat = {"decode": 0, "frames": 0}
_orig = H264Decoder.decode  # 这已经是 go2_link 的 _h264_decode_safe


def wrap(self, encoded_frame):
    stat["decode"] += 1
    r = _orig(self, encoded_frame)
    n = len(r or [])
    stat["frames"] += n
    if n and stat["frames"] <= 3:
        print("[dec] 产出 %d 帧: %dx%d" % (n, r[0].width, r[0].height), flush=True)
    return r


H264Decoder.decode = wrap

link = Go2Link()
ok = link.connect(retries=2, timeout=20)
print("[*] 连接:", ok, flush=True)
time.sleep(8)
print("\n===== 修复后视频诊断 =====", flush=True)
print("  decode 调用:", stat["decode"], "| 产出帧:", stat["frames"], flush=True)
print("  track_seen :", link.track_seen, flush=True)
print("  frame_count:", link.frame_count, "| video_error:", link.video_error, flush=True)
f = link.get_frame()
if f is not None:
    print("  帧形状:", f.shape, flush=True)
    from PIL import Image
    Image.fromarray(f[:, :, ::-1]).save("diag_frame.jpg", quality=90)
    print("  已保存 diag_frame.jpg", flush=True)
link.close()
