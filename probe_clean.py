"""
干净诊断：不打 _safe_connect 补丁（首次成功的 go2_probe.py 也没打），
跑库原生 WebRTC 连接，逐秒记录 ICE / DTLS / SCTP / 数据通道状态，
并捕获后台 task 里被吞掉的异常（尤其是 NoneType.media）。

只保留三个已验证无害的规避：清代理、跳过 8081、给 9991 请求加 timeout。
另外把 wait_datachannel_open 换成不 sys.exit 的版本，避免打挂事件循环。
"""
import asyncio
import logging
import os
import time
import traceback

for _k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
           "all_proxy", "ALL_PROXY"):
    os.environ.pop(_k, None)

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("aioice").setLevel(logging.WARNING)
logging.getLogger("aiortc").setLevel(logging.INFO)

import requests
import go2_webrtc_driver.unitree_auth as ua
from go2_webrtc_driver.webrtc_driver import Go2WebRTCConnection, WebRTCConnectionMethod
from go2_webrtc_driver.webrtc_datachannel import WebRTCDataChannel
from go2_webrtc_driver.constants import RTC_TOPIC, SPORT_CMD

IP = "192.168.123.161"

# ---- 跳过已失效的 8081 旧信令 ----
ua.send_sdp_to_local_peer_old_method = lambda ip, sdp: None

# ---- 给 9991 请求加超时，避免同步阻塞事件循环 ----
def _mlr(path, body=None, headers=None, timeout=8):
    try:
        r = requests.post(url=path, data=body, headers=headers, timeout=timeout)
        r.raise_for_status()
        return r
    except Exception as e:
        print("[!] 信令请求失败:", type(e).__name__, e, flush=True)
        return None


ua.make_local_request = _mlr

# ---- 关键修复：把同步阻塞的 9991 信令挪到线程池 ----
# 库在 async 的 get_answer_from_local_peer 里直接跑同步 requests，冻结事件循环，
# 使 setLocalDescription 调度的 __connect() 被挤压到 setRemoteDescription 中途
# （__remoteIce 已填、__currentRemoteDescription 未赋值）才运行，
# 撞上 __remoteRtp() -> NoneType.media 崩溃，ICE/SCTP 从此永不启动。
# 异步化后 __connect() 会在 __remoteIce 为空时按预期空跑一次，竞态消失。
import json

_orig_get_answer = Go2WebRTCConnection.get_answer_from_local_peer


async def _async_get_answer(self, pc, ip):
    sdp_offer = pc.localDescription
    sdp_offer_json = {
        "id": "STA_localNetwork"
        if self.connectionMethod == WebRTCConnectionMethod.LocalSTA else "",
        "sdp": sdp_offer.sdp,
        "type": sdp_offer.type,
        "token": self.token,
    }
    payload = json.dumps(sdp_offer_json)
    loop = asyncio.get_running_loop()
    try:
        ans = await loop.run_in_executor(
            None, lambda: ua.send_sdp_to_local_peer(ip, payload))
        print("[sig] 返回: %s" % (("len=%d head=%s" % (len(ans), ans[:80]))
                                  if ans else "None"), flush=True)
        return ans
    except BaseException as e:
        print("[!] 信令异常: %s %r" % (type(e).__name__, e), flush=True)
        return None


Go2WebRTCConnection.get_answer_from_local_peer = _async_get_answer

# ---- 分层打点：setRemoteDescription 进出耗时 ----
from aiortc.rtcpeerconnection import RTCPeerConnection as _PC

_o_srd = _PC.setRemoteDescription


async def _srd(self, desc):
    print("[pc] setRemoteDescription 进入 type=%s len=%d"
          % (desc.type, len(desc.sdp)), flush=True)
    t = time.time()
    try:
        r = await _o_srd(self, desc)
        print("[pc] setRemoteDescription 返回 (%.2fs)" % (time.time() - t), flush=True)
        return r
    except BaseException as e:
        print("[pc] setRemoteDescription 异常: %s %r" % (type(e).__name__, e), flush=True)
        raise


_PC.setRemoteDescription = _srd

# ---- 不 sys.exit 的 wait，带状态打印 ----
async def _wait_verbose(self, timeout=20):
    t0 = time.time()
    last = ""
    while not self.data_channel_opened:
        pc = self.conn.pc
        try:
            sctp = getattr(pc, "sctp", None)
            st = "%s/%s sctp=%s dc=%s" % (
                pc.iceConnectionState, pc.connectionState,
                getattr(sctp, "state", None), self.channel.readyState)
        except Exception as e:
            st = "err:" + str(e)
        if st != last:
            print("[dc] wait ... %s" % st, flush=True)
            last = st
        if time.time() - t0 > timeout:
            print("[dc] 等待超时，未 open", flush=True)
            return False
        await asyncio.sleep(0.25)
    print("[dc] OK 已 open", flush=True)
    return True


WebRTCDataChannel.wait_datachannel_open = _wait_verbose


async def main():
    loop = asyncio.get_running_loop()

    def on_exc(loop, ctx):
        exc = ctx.get("exception")
        print("[loop-exception] %s" % ctx.get("message"), flush=True)
        if exc is not None:
            print("".join(traceback.format_exception(
                type(exc), exc, exc.__traceback__)), flush=True)

    loop.set_exception_handler(on_exc)

    conn = Go2WebRTCConnection(WebRTCConnectionMethod.LocalSTA, ip=IP)

    async def monitor():
        while True:
            pc = getattr(conn, "pc", None)
            if pc is not None:
                try:
                    sctp = getattr(pc, "sctp", None)
                    dc = getattr(conn, "datachannel", None)
                    print("[mon] ice=%s conn=%s gather=%s sctp=%s dc=%s open=%s" % (
                        pc.iceConnectionState, pc.connectionState,
                        pc.iceGatheringState,
                        getattr(sctp, "state", None),
                        dc.channel.readyState if dc else "?",
                        dc.data_channel_opened if dc else "?"), flush=True)
                except Exception as e:
                    print("[mon] err:", e, flush=True)
            await asyncio.sleep(1.5)

    mon = asyncio.ensure_future(monitor())
    try:
        await asyncio.wait_for(conn.connect(), 25)
        print("[*] connect() 正常返回", flush=True)
    except BaseException as e:
        print("[!] connect() 异常: %s %r" % (type(e).__name__, e), flush=True)
    finally:
        mon.cancel()

    pc = conn.pc
    print("\n===== 最终状态 =====", flush=True)
    if pc is not None:
        print("  ice   :", pc.iceConnectionState, "| conn:", pc.connectionState, flush=True)
        sctp = getattr(pc, "sctp", None)
        print("  sctp  :", getattr(sctp, "state", None), flush=True)
    print("  dc open:", conn.datachannel.data_channel_opened, flush=True)

    if conn.datachannel.data_channel_opened:
        got = {"n": 0}

        def on_msg(m):
            got["n"] += 1
            if got["n"] <= 2:
                print("[state msg]", str(m)[:200], flush=True)

        conn.datachannel.pub_sub.subscribe(RTC_TOPIC["LOW_STATE"], on_msg)
        for _ in range(20):
            await asyncio.sleep(0.25)
            if got["n"]:
                break
        print("  状态消息数:", got["n"], flush=True)
        try:
            r = await asyncio.wait_for(
                conn.datachannel.pub_sub.publish_request_new(
                    RTC_TOPIC["SPORT_MOD"],
                    {"api_id": SPORT_CMD["Move"],
                     "parameter": {"x": 0.0, "y": 0.0, "z": 0.0}}), 6)
            print("  Move(0,0,0) ->", str(r)[:200], flush=True)
        except Exception as e:
            print("  Move 异常:", type(e).__name__, e, flush=True)

    try:
        await conn.disconnect()
    except Exception:
        pass


asyncio.run(main())
