"""手动走一遍 9991 加密握手，带超时，判断机器人 WebRTC 服务是否还被挂住。"""
import base64
import json
import os
import time

os.environ.pop("http_proxy", None)
os.environ.pop("https_proxy", None)
os.environ.pop("HTTP_PROXY", None)
os.environ.pop("HTTPS_PROXY", None)

import requests

from go2_webrtc_driver.encryption import aes_encrypt, generate_aes_key, rsa_encrypt, rsa_load_public_key
from go2_webrtc_driver.unitree_auth import _calc_local_path_ending

IP = "192.168.123.161"
S = requests.Session()
S.trust_env = False

t0 = time.time()
r = S.get(f"http://{IP}:9991/con_notify", timeout=5)
print(f"con_notify: {r.status_code} ({time.time()-t0:.2f}s)")

data1 = json.loads(base64.b64decode(r.text).decode())["data1"]
pem = data1[10 : len(data1) - 10]
ending = _calc_local_path_ending(data1)
print("public key 长度:", len(pem), "| 路径后缀:", ending)

aes_key = generate_aes_key()
body = {"data1": aes_encrypt('{"type":"offer","sdp":"v=0\\r\\n"}', aes_key),
        "data2": rsa_encrypt(aes_key, rsa_load_public_key(pem))}

t1 = time.time()
try:
    r2 = S.post(f"http://{IP}:9991/con_ing_{ending}", data=json.dumps(body),
                headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=8)
    print(f"con_ing: {r2.status_code} ({time.time()-t1:.2f}s) 长度={len(r2.text)}")
    print("响应前 80 字符:", r2.text[:80])
except Exception as e:
    print(f"con_ing 失败 ({time.time()-t1:.2f}s): {type(e).__name__}: {e}")
