"""GO2 连接自检：连接 -> 读状态 -> 抓一帧画面存盘。不发送任何运动指令。"""
import asyncio
import json
import sys
import time

from go2_webrtc_driver.webrtc_driver import Go2WebRTCConnection, WebRTCConnectionMethod
from go2_webrtc_driver.constants import RTC_TOPIC

ROBOT_IP = sys.argv[1] if len(sys.argv) > 1 else "192.168.123.161"

state = {}
frames = {"count": 0, "last": None, "shape": None}


async def main():
    conn = Go2WebRTCConnection(WebRTCConnectionMethod.LocalSTA, ip=ROBOT_IP)
    t0 = time.time()
    await conn.connect()
    print(f"[ok] WebRTC 已连接 ({time.time()-t0:.1f}s)")

    try:
        await conn.datachannel.disableTrafficSaving(True)
    except Exception as e:
        print("[warn] disableTrafficSaving:", e)

    def on_sport(msg):
        d = msg.get("data", {})
        state["sport"] = d

    def on_low(msg):
        state["low"] = msg.get("data", {})

    conn.datachannel.pub_sub.subscribe(RTC_TOPIC["SPORT_MOD_STATE"], on_sport)
    conn.datachannel.pub_sub.subscribe(RTC_TOPIC["LOW_STATE"], on_low)

    async def on_track(track):
        print("[ok] 收到视频轨道")
        while True:
            try:
                frame = await track.recv()
            except Exception as e:
                print("[warn] 视频中断:", e)
                return
            frames["count"] += 1
            arr = frame.to_ndarray(format="bgr24")
            frames["last"] = arr
            frames["shape"] = arr.shape

    conn.video.add_track_callback(on_track)

    await asyncio.sleep(6)

    print("\n===== 状态 =====")
    sp = state.get("sport", {})
    print("sport mode :", sp.get("mode"), "| gait:", sp.get("gait_type"),
          "| 速度:", sp.get("velocity"))
    low = state.get("low", {})
    bms = low.get("bms_state") or {}
    print("电量       :", bms.get("soc"), "%")
    print("机身姿态   : rpy =", (sp.get("imu_state") or {}).get("rpy"))
    print("视频帧数   :", frames["count"], "| 分辨率:", frames["shape"])

    if frames["last"] is not None:
        from PIL import Image
        img = Image.fromarray(frames["last"][:, :, ::-1])
        img.save("snapshot.jpg", quality=90)
        print("[ok] 已保存 snapshot.jpg")

    # 打印一条原始状态，便于确认真实字段
    print("\n原始 sportmode 字段:", list(sp.keys())[:20])
    await conn.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
