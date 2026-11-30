"""视频联调：按官方推荐顺序，先挂回调再连接，连接后打开视频通道。"""
import asyncio
import time

from go2_webrtc_driver.webrtc_driver import Go2WebRTCConnection, WebRTCConnectionMethod
from go2_webrtc_driver.constants import RTC_TOPIC

IP = "192.168.123.161"
stats = {"n": 0, "err": None}


async def main():
    conn = Go2WebRTCConnection(WebRTCConnectionMethod.LocalSTA, ip=IP)

    async def on_track(track):
        print("[track] 收到视频轨, state =", track.readyState)
        while True:
            try:
                f = await track.recv()
            except Exception as e:
                stats["err"] = f"{type(e).__name__}: {e}"
                print("[track] 结束:", stats["err"], "已收帧:", stats["n"])
                return
            stats["n"] += 1
            if stats["n"] in (1, 10, 30, 60):
                print(f"[track] 第 {stats['n']} 帧 {f.width}x{f.height}")

    # 该版本 video 通道在 init_webrtc 里才创建，需在其后立刻挂回调
    orig_init = Go2WebRTCConnection.init_webrtc

    async def patched_init(self, *a, **kw):
        await orig_init(self, *a, **kw)
        self.video.add_track_callback(on_track)

    Go2WebRTCConnection.init_webrtc = patched_init

    t0 = time.time()
    try:
        await conn.connect()
    except SystemExit as e:
        print("[fail] connect 退出:", e)
        return
    print(f"[ok] 连接完成 {time.time()-t0:.1f}s")

    try:
        conn.video.switchVideoChannel(True)
    except Exception as e:
        print("[warn] switchVideoChannel:", e)

    conn.datachannel.pub_sub.subscribe(
        RTC_TOPIC["SPORT_MOD_STATE"], lambda m: print("[state] sport:", str(m.get("data"))[:200])
    )

    await asyncio.sleep(12)
    print("总帧数:", stats["n"], "| 错误:", stats["err"])
    await conn.disconnect()


asyncio.run(main())
