"""用 go2_link 封装做一次完整验证：连接 / 状态 / 视频帧 / 零速度控制指令。"""
import sys
import time

from go2_link import Go2Link, SPORT_CMD

link = Go2Link()
print("[*] 正在连接 ...", flush=True)
t0 = time.time()
try:
    ok = link.connect(retries=3, timeout=20)
    print(f"[{'ok' if ok else 'FAIL'}] 连接返回 {ok} ({time.time()-t0:.1f}s)", flush=True)
except Exception as e:
    print("[FAIL] 连接异常:", type(e).__name__, e, flush=True)
    sys.exit(1)

print("     数据通道:", link.conn.datachannel.data_channel_opened if link.conn else "?", flush=True)

# 等状态 + 视频帧
for i in range(12):
    time.sleep(0.5)
    if link.frame_count > 0 and link.state:
        break

print("\n===== 状态 =====", flush=True)
print("  电量   :", link.battery(), "%", flush=True)
print("  mode   :", link.mode(), "| gait:", link.state.get("gait_type"), flush=True)
print("  速度   :", link.state.get("velocity"), flush=True)
print("  state字段:", list(link.state.keys())[:12], flush=True)

print("\n===== 视频 =====", flush=True)
print("  帧数   :", link.frame_count, flush=True)
frame = link.get_frame()
if frame is not None:
    print("  分辨率 :", frame.shape, flush=True)
    from PIL import Image
    Image.fromarray(frame[:, :, ::-1]).save("snapshot.jpg", quality=90)
    print("  已保存 snapshot.jpg", flush=True)
else:
    print("  无帧   | video_error =", link.video_error, flush=True)

print("\n===== 控制链路（零速度，不产生位移）=====", flush=True)
try:
    r = link.move(0.0, 0.0, 0.0)
    print("  Move(0,0,0) ->", str(r)[:300], flush=True)
except Exception as e:
    print("  Move 异常:", type(e).__name__, e, flush=True)
try:
    r2 = link.stop()
    print("  StopMove   ->", str(r2)[:300], flush=True)
except Exception as e:
    print("  StopMove 异常:", type(e).__name__, e, flush=True)

time.sleep(0.5)
link.close()
print("\n[*] 完成，已断开", flush=True)
