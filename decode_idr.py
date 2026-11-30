"""独立解码 idr.bin：判断是解码器状态被污染，还是 av 版本不兼容。"""
import fractions

import av

data = open("idr.bin", "rb").read()
print("idr.bin 长度:", len(data), "头部:", data[:16].hex())

codec = av.CodecContext.create("h264", "r")
packet = av.Packet(data)
packet.pts = 0
packet.time_base = fractions.Fraction(1, 90000)
try:
    frames = codec.decode(packet)
    print("独立解码:", len(frames), "帧")
    for f in frames[:2]:
        print("  ->", f.width, "x", f.height, f.format.name)
except Exception as e:
    print("独立解码异常:", type(e).__name__, e)

# 再试：把 SPS/PPS 抽出来塞进 extradata 的 AVCC 方式
try:
    c2 = av.CodecContext.create("h264", "r")
    frames = c2.decode(packet)
    print("第二次解码:", len(frames), "帧")
except Exception as e:
    print("第二次异常:", type(e).__name__, e)
