"""诊断：视频通道开关 + 状态话题探测"""
import asyncio
import time

from go2_webrtc_driver.webrtc_driver import Go2WebRTCConnection, WebRTCConnectionMethod
from go2_webrtc_driver.constants import RTC_TOPIC

IP = "192.168.123.161"
cnt = {"n": 0}
msgs = []


async def main():
    conn = Go2WebRTCConnection(WebRTCConnectionMethod.LocalSTA, ip=IP)
    await conn.connect()

    # 先开视频通道，再注册回调
    conn.video.switchVideoChannel(True)
    await conn.datachannel.disableTrafficSaving(True)

    async def on_track(track):
        print("[track] got video track, state=", track.readyState)
        while True:
            try:
                f = await track.recv()
            except Exception as e:
                print("[track] recv end:", type(e).__name__, "frames=", cnt["n"])
                return
            cnt["n"] += 1
            if cnt["n"] % 30 == 1:
                print(f"[track] frame {cnt['n']} {f.width}x{f.height}")

    conn.video.add_track_callback(on_track)

    conn.datachannel.channel.on("message", lambda m: msgs.append(m if isinstance(m, str) else "bin"))

    for topic in ("rt/sportmodestate", "rt/lf/sportmodestate", "rt/multiplestate"):
        conn.datachannel.pub_sub.subscribe(topic, lambda msg, t=topic: print("[state]", t, str(msg)[:180]))

    print("transceivers:", [(t.kind, t.direction) for t in conn.pc.getTransceivers()])
    await asyncio.sleep(10)
    print("total frames:", cnt["n"], "| datachannel msgs:", len(msgs))
    print("first msgs:", [m[:120] for m in msgs[:5]])
    await conn.disconnect()


asyncio.run(main())
