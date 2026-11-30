"""
方案 B：最小修复。

保留库原有的「同步阻塞信令」时序（实测它能让 setRemoteDescription 正常返回），
唯一改动：在 setRemoteDescription 之前预置 __pendingRemoteDescription，
使被挤压到其中途才运行的 __connect() 在 __remoteRtp() 里拿得到 .media，
不再抛 NoneType.media 而崩溃 —— ICE/DTLS/SCTP 得以正常启动。

同时把 wait_datachannel_open 换成不 sys.exit 的版本（否则超时会打挂事件循环）。
其余规避沿用：清代理、跳过 8081、给 9991 请求加 timeout。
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
from aiortc.rtcpeerconnection import RTCPeerConnection as _PC
from aiortc import sdp as _sdp

IP = "192.168.123.161"

# ---- 跳过已失效的 8081 旧信令 ----
ua.send_sdp_to_local_peer_old_method = lambda ip, sdp: None

# ---- 给同步信令请求加超时（保持同步！不要改异步，时序会被破坏）----
def _mlr(path, body=None, headers=None, timeout=8):
    try:
        r = requests.post(url=path, data=body, headers=headers, timeout=timeout)
        r.raise_for_status()
        return r
    except Exception as e:
        print("[!] 信令请求失败: %s %s" % (type(e).__name__, e), flush=True)
        return None


ua.make_local_request = _mlr

# ---- 核心修复：预置 pendingRemoteDescription ----
_o_srd = _PC.setRemoteDescription


async def _srd(self, desc):
    if desc.type == "answer":
        parsed = _sdp.SessionDescription.parse(desc.sdp)
        parsed.type = "answer"
        self._RTCPeerConnection__pendingRemoteDescription = parsed
        print("[fixB] 预置 pendingRemoteDescription, m-lines=%d" % len(parsed.media),
              flush=True)
    t = time.time()
    try:
        return await _o_srd(self, desc)
    finally:
        print("[fixB] setRemoteDescription 结束 (%.2fs)" % (time.time() - t), flush=True)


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
                    print("[mon] ice=%s conn=%s sctp=%s dc=%s open=%s" % (
                        pc.iceConnectionState, pc.connectionState,
                        getattr(sctp, "state", None),
                        dc.channel.readyState if dc else "?",
                        dc.data_channel_opened if dc else "?"), flush=True)
                except Exception as e:
                    print("[mon] err: %s" % e, flush=True)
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
        print("  sctp  :", getattr(getattr(pc, "sctp", None), "state", None), flush=True)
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
            print("  Move 异常: %s %s" % (type(e).__name__, e), flush=True)

    try:
        await conn.disconnect()
    except Exception:
        pass


asyncio.run(main())
