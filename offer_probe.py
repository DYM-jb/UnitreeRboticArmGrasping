"""验证假设：视频服务挂了导致带 video 的 SDP offer 被拒。
分别用「纯数据通道」和「带 video」的最小 offer 走 9991 握手，看机器人回什么。
用法: python offer_probe.py <0=纯datachannel | 1=带video>
"""
import asyncio
import base64
import json
import os
import sys

for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)

MODE = int(sys.argv[1])
IP = "192.168.123.161"

import requests
from aiortc import RTCPeerConnection
from go2_webrtc_driver.encryption import (
    aes_encrypt, aes_decrypt, generate_aes_key, rsa_encrypt, rsa_load_public_key
)
from go2_webrtc_driver.unitree_auth import _calc_local_path_ending


async def make_offer(with_video: bool) -> str:
    pc = RTCPeerConnection()
    if with_video:
        pc.addTransceiver("video", direction="recvonly")
    pc.createDataChannel("data")
    offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    for _ in range(50):
        if pc.iceGatheringState == "complete":
            break
        await asyncio.sleep(0.1)
    sdp = pc.localDescription.sdp
    await pc.close()
    return sdp


def main():
    sdp = asyncio.run(make_offer(MODE == 1))
    print(f"[*] mode={MODE} video={'是' if MODE else '否'} offer 长度={len(sdp)}", flush=True)
    print("    m-lines:", [l for l in sdp.splitlines() if l.startswith("m=")], flush=True)

    s = requests.Session()
    s.trust_env = False
    r = s.get(f"http://{IP}:9991/con_notify", timeout=5)
    data1 = json.loads(base64.b64decode(r.text).decode())["data1"]
    pem = data1[10:-10]
    ending = _calc_local_path_ending(data1)

    key = generate_aes_key()
    body = {
        "data1": aes_encrypt(json.dumps({"type": "offer", "sdp": sdp}), key),
        "data2": rsa_encrypt(key, rsa_load_public_key(pem)),
    }
    try:
        r2 = s.post(f"http://{IP}:9991/con_ing_{ending}", data=json.dumps(body),
                    headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=10)
        print(f"[*] con_ing HTTP {r2.status_code}, 长度 {len(r2.text)}", flush=True)
        try:
            plain = aes_decrypt(r2.text, key)
            j = json.loads(plain)
            print("[*] 响应 type =", j.get("type"), "| id =", j.get("id"), flush=True)
            ans = j.get("sdp", "")
            if ans == "reject":
                print("[!] 被拒（会话被占用）", flush=True)
            else:
                print("    answer m-lines:",
                      [l for l in ans.splitlines() if l.startswith("m=")], flush=True)
                print("    ---- 完整 answer SDP ----", flush=True)
                print(ans, flush=True)
        except Exception as e:
            print("[*] 响应前 120:", r2.text[:120], "| 解密失败:", e, flush=True)
    except Exception as e:
        print(f"[!] con_ing 失败: {type(e).__name__}: {e}", flush=True)


main()
