"""验证：跳过已失效的 8081 旧信令，直连 9991。"""
import asyncio
import os
import time

os.environ.pop("http_proxy", None)
os.environ.pop("https_proxy", None)
os.environ.pop("HTTP_PROXY", None)
os.environ.pop("HTTPS_PROXY", None)

import go2_webrtc_driver.unitree_auth as ua
from go2_webrtc_driver.webrtc_driver import Go2WebRTCConnection, WebRTCConnectionMethod
from go2_webrtc_driver.constants import RTC_TOPIC, SPORT_CMD

# --- 修 aiortc 竞态：answer 还没写进 current 描述时，连接任务就读取了它 ---
import aiortc.rtcpeerconnection as _rpc
from aiortc import sdp as _sdp

_orig_set_remote = _rpc.RTCPeerConnection.setRemoteDescription


async def _patched_set_remote(self, description):
    if description.type == "answer":
        try:
            parsed = _sdp.SessionDescription.parse(description.sdp)
            parsed.type = "answer"
            self._RTCPeerConnection__pendingRemoteDescription = parsed
        except Exception as e:
            print("[patch] 预置远端描述失败:", e)
    return await _orig_set_remote(self, description)


_rpc.RTCPeerConnection.setRemoteDescription = _patched_set_remote


# 让库直接使用 9991 新信令，避免旧接口 8081 超时
def _skip_old(ip, sdp):
    return None
ua.send_sdp_to_local_peer_old_method = _skip_old

IP = "192.168.123.161"
st = {"n": 0, "err": None, "sport": None}


async def main():
    conn = Go2WebRTCConnection(WebRTCConnectionMethod.LocalSTA, ip=IP)

    async def on_track(track):
        print("[track] 视频轨 readyState =", track.readyState)
        while True:
            try:
                f = await track.recv()
            except Exception as e:
                st["err"] = f"{type(e).__name__}"
                print("[track] 结束:", st["err"], "帧数:", st["n"])
                return
            st["n"] += 1
            if st["n"] in (1, 10, 30):
                arr = f.to_ndarray(format="bgr24")
                print(f"[track] 第{st['n']}帧 {f.width}x{f.height}")
                st["frame"] = arr

    orig = Go2WebRTCConnection.init_webrtc

    async def patched(self, *a, **kw):
        await orig(self, *a, **kw)
        self.video.add_track_callback(on_track)

    Go2WebRTCConnection.init_webrtc = patched

    t0 = time.time()
    await conn.connect()
    print(f"[ok] 连接 {time.time()-t0:.1f}s, datachannel =", conn.datachannel.data_channel_opened)

    conn.datachannel.pub_sub.subscribe(
        RTC_TOPIC["SPORT_MOD_STATE"], lambda m: st.__setitem__("sport", m.get("data"))
    )
    try:
        conn.video.switchVideoChannel(True)
    except Exception as e:
        print("[warn] switchVideoChannel:", e)

    await asyncio.sleep(10)
    print("帧数:", st["n"], "| 视频错误:", st["err"])
    sp = st["sport"] or {}
    print("sport mode:", sp.get("mode"), "gait:", sp.get("gait_type"), "vel:", sp.get("velocity"))
    if st.get("frame") is not None:
        from PIL import Image
        Image.fromarray(st["frame"][:, :, ::-1]).save("snapshot.jpg", quality=90)
        print("[ok] snapshot.jpg 已保存")
    await conn.disconnect()


asyncio.run(main())
