# -*- coding: utf-8 -*-
"""只读设备连通性检查：ping + TCP 端口，不下发任何控制指令。"""
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.20.254", 80))
        return s.getsockname()[0]
    except Exception:
        return "?"
    finally:
        s.close()

def ping(host):
    # Windows: -n 1 一次, -w 超时毫秒; 只判 returncode，避免中文编码乱码
    r = subprocess.run(["ping", "-n", "1", "-w", "1200", host],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return r.returncode == 0

def tcp(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False

TARGETS = [
    # (显示名, 主机, [(端口, 说明), ...])
    ("Go2 本体", "192.168.123.161", [(9991, "WebRTC 信令"), (8080, "HTTP")]),
    ("机械臂树莓派", "192.168.20.192", [(22, "SSH"), (8090, "arm_bridge")]),
    ("本机控制台", "127.0.0.1", [(8080, "GO2 网页入口")]),
]

print("=" * 66)
print("设备连通性检查（只读）  ·  本机出口 IP: %s" % local_ip())
print("=" * 66)

def check_one(item):
    name, host, ports = item
    alive = ping(host)
    pres = [(p, desc, tcp(host, p)) for p, desc in ports]
    return name, host, alive, pres

with ThreadPoolExecutor(max_workers=4) as ex:
    results = list(ex.map(check_one, TARGETS))

for name, host, alive, pres in results:
    print("\n● %s  (%s)" % (name, host))
    print("   ping        : %s" % ("通 ✓" if alive else "不通 ✗"))
    for p, desc, ok in pres:
        print("   %-5d %-14s: %s" % (p, desc, "OPEN ✓" if ok else "关闭/拒绝 ✗"))

print("\n" + "=" * 66)
