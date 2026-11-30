# -*- coding: utf-8 -*-
"""本机 driver：通过 SSH 在树莓派上跑一段【只读】串口定性探测。

远端脚本只做两件事：
  1) 被动读取串口是否有自发数据；
  2) 发唯一一个只读查询帧 {"T":105}（厂商 get_current_position），读应答。
绝不发送任何运动指令(1041/101/106 等)，绝不写配置文件，端口一律 RTS/DTR 拉低避免复位。
通过 base64 走 stdin 传给远端 python3，不在树莓派上留任何文件。
"""
import os
import sys
import base64
import paramiko

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HOST = "192.168.20.192"
USER = os.environ.get("RPI_USER", "unitree")
PASS = os.environ.get("RPI_PASS", "12345678")

# ---- 远端要执行的脚本（在树莓派本地跑，能用 pyserial） ----
REMOTE = r'''# -*- coding: utf-8 -*-
import glob, time, sys
import serial

def probe(port):
    print("\n==== 端口 %s ====" % port)
    ser = None
    try:
        ser = serial.Serial(port, 115200, timeout=1, dsrdtr=None)
        try:
            ser.setRTS(False)
            ser.setDTR(False)
        except Exception:
            pass
        time.sleep(2.0)                      # 与厂商 init_serial 一致，等控制器稳定
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        # 1) 被动：读自发上报
        time.sleep(0.3)
        idle = b""
        if ser.in_waiting:
            idle = ser.read(ser.in_waiting)
        print("  [被动] 自发数据:", repr(idle[:160]) if idle else "(无)")
        # 2) 唯一写动作：只读位置查询 T:105
        ser.write(b'{"T":105}\n')
        ser.flush()
        time.sleep(1.2)
        resp = b""
        if ser.in_waiting:
            resp = ser.read(ser.in_waiting)
        txt = resp.decode("utf-8", "replace")
        print("  [T:105] 应答:", repr(resp[:400]) if resp else "(无应答)")
        # 3) 定性
        looks_json = ("{" in txt and ("T" in txt or "x" in txt or "X" in txt or "pos" in txt.lower()))
        if looks_json:
            print("  >>> 判定: 机械臂控制器(JSON 反馈)  <<<")
            return port, txt
        else:
            print("  >>> 判定: 非机械臂控制器(UWB / 其它 / 无应答)")
            return None, txt
    except Exception as e:
        print("  打开/读写异常: %s: %s" % (type(e).__name__, e))
        return None, ""
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

ports = sorted(set(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*")))
print("发现 USB/ ACM 串口:", ports or "(无)")
arm_port = None
arm_resp = ""
for p in ports:
    hit, txt = probe(p)
    if hit and not arm_port:
        arm_port, arm_resp = hit, txt

print("\n" + "=" * 48)
if arm_port:
    print("结论: 机械臂控制器 = %s" % arm_port)
    print("回读: %s" % arm_resp.strip()[:300])
else:
    print("结论: 现有 USB 串口中未发现机械臂控制器(JSON 无应答)")
    print("      ttyUSB1 未出现；机械臂控制器的 USB/供电可能仍未就绪。")
print("=" * 48)
'''

b64 = base64.b64encode(REMOTE.encode("utf-8")).decode("ascii")
remote_cmd = "echo %s | base64 -d | python3 -u -" % b64


def line(ch="=", n=72):
    print(ch * n)


line()
print("串口定性探测（只读 T:105 查询，绝不触发运动）· %s@%s" % (USER, HOST))
line()

cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    cli.connect(HOST, username=USER, password=PASS, timeout=12,
                look_for_keys=False, allow_agent=False,
                banner_timeout=12, auth_timeout=12)
    print("[ OK ] SSH 登录成功\n")
except Exception as ex:
    print("[FAIL] 登录失败: %s: %s" % (type(ex).__name__, ex))
    sys.exit(2)

try:
    _, out, err = cli.exec_command(
        "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + remote_cmd, timeout=60)
    o = out.read().decode("utf-8", "replace")
    e = err.read().decode("utf-8", "replace")
    print(o)
    if e.strip():
        print("[远端 stderr] " + e.strip()[:600])
except Exception as ex:
    print("[执行异常] %s: %s" % (type(ex).__name__, ex))

cli.close()
line()
print("探测完成：唯一写动作为只读 T:105 查询帧；未发任何运动指令、未改配置、未留文件。")
line()
