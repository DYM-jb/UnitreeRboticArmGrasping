"""控制链路验证：只发送“零速度 Move”和 StopMove，不产生实际位移。"""
import asyncio
import os
import sys
import time

for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)

import go2_webrtc_driver.unitree_auth as ua
from go2_webrtc_driver.webrtc_driver import Go2WebRTCConnection, WebRTCConnectionMethod
from go2_webrtc_driver.constants import RTC_TOPIC, SPORT_CMD

ua.send_sdp_to_local_peer_old_method = lambda ip, sdp: None

IP = sys.argv[1] if len(sys.argv) > 1 else "192.168.123.161"


async def main():
    conn = Go2WebRTCConnection(WebRTCConnectionMethod.LocalSTA, ip=IP)
    await conn.connect()
    print("[ok] 已连接，数据通道:", conn.datachannel.data_channel_opened)

    state = {}
    conn.datachannel.pub_sub.subscribe(
        RTC_TOPIC["SPORT_MOD_STATE"], lambda m: state.update(m.get("data") or {})
    )
    await asyncio.sleep(1.5)
    print("[state] mode =", state.get("mode"), "| gait =", state.get("gait_type"),
          "| battery =", state.get("battery_level"))

    r = await conn.datachannel.pub_sub.publish_request_new(
        RTC_TOPIC["SPORT_MOD"],
        {"api_id": SPORT_CMD["Move"], "parameter": {"x": 0.0, "y": 0.0, "z": 0.0}},
    )
    print("[cmd] Move(0,0,0) ->", r)

    r2 = await conn.datachannel.pub_sub.publish_request_new(
        RTC_TOPIC["SPORT_MOD"], {"api_id": SPORT_CMD["StopMove"]}
    )
    print("[cmd] StopMove ->", r2)
    await asyncio.sleep(0.5)
    await conn.disconnect()


asyncio.run(main())
