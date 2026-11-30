# -*- coding: utf-8 -*-
"""机械臂上电后的只读闭环验证：串口枚举 -> 服务状态 -> rescan -> T:105 只读回读。
全程只读查询，不下发任何运动指令、不上扭矩、不点动、不回中位。"""
import json
import sys
import time
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import paramiko

RPI = "192.168.20.192"
USER, PASS = "unitree", "12345678"
PROXY = "http://127.0.0.1:8080"     # 经 GO2 控制台代理（本机，无代理干扰）
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def line(ch="=", n=68):
    print(ch * n)

def ssh_run(cli, cmd, timeout=20):
    _, out, err = cli.exec_command(
        "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=timeout)
    return out.read().decode("utf-8", "replace").strip(), err.read().decode("utf-8", "replace").strip()

def http(path, method="GET", data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(PROXY + path, data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=6) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

line()
print("机械臂上电后 · 只读闭环验证")
line()

# ---------- 1) 树莓派串口枚举 ----------
print("\n[1] 树莓派 USB 串口枚举（只读）")
cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    cli.connect(RPI, username=USER, password=PASS, timeout=12,
                look_for_keys=False, allow_agent=False,
                banner_timeout=12, auth_timeout=12)
    o, _ = ssh_run(cli, "ls -l /dev/ttyUSB* /dev/ttyACM* 2>/dev/null; "
                        "echo '--- lsusb ---'; "
                        "lsusb | grep -iE 'ch34|cp210|ftdi|pl2303|serial' || echo '(无串口芯片)'")
    print("  " + o.replace("\n", "\n  "))
except Exception as ex:
    print("  [FAIL] SSH: %s: %s" % (type(ex).__name__, ex))
    sys.exit(2)

# ---------- 2) arm_bridge 服务状态 ----------
print("\n[2] arm_bridge 服务状态（经代理 /api/arm/state）")
try:
    st = http("/api/arm/state")
    for k in ("ok", "controller", "port", "baud", "armed", "arm_ttl_left", "last_error"):
        print("  %-14s = %s" % (k, st.get(k)))
except Exception as ex:
    print("  [FAIL] %s: %s" % (type(ex).__name__, ex))

# ---------- 3) 若 offline，触发只读 rescan ----------
if str(st.get("controller", "")).lower() != "online":
    print("\n[3] 当前非 online → 触发只读 rescan（T:105 定性，不触发运动）")
    try:
        rs = http("/api/arm/rescan", method="POST", data={})
        print("  " + json.dumps(rs, ensure_ascii=False)[:500])
    except Exception as ex:
        print("  [FAIL] rescan: %s: %s" % (type(ex).__name__, ex))
    time.sleep(1.5)
    st = http("/api/arm/state")
    print("  rescan 后 controller = %s, armed = %s" % (st.get("controller"), st.get("armed")))

# ---------- 4) T:105 只读回读 ----------
print("\n[4] T:105 只读回读当前位置（纯查询，零运动）")
try:
    rd = http("/api/arm/read", method="POST", data={})
    print("  " + json.dumps(rd, ensure_ascii=False)[:600])
except Exception as ex:
    print("  [FAIL] read: %s: %s" % (type(ex).__name__, ex))

# ---------- 5) 最终状态 ----------
print("\n[5] 最终状态")
st = http("/api/arm/state")
for k in ("controller", "port", "armed", "last_error"):
    print("  %-12s = %s" % (k, st.get(k)))

cli.close()
line()
print("验证完成：全程只读回读，未下发运动指令、未上扭矩、未点动、未回中位。")
line()
