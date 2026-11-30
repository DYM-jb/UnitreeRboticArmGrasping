# -*- coding: utf-8 -*-
"""只读查看厂商遗留程序，挖出真实串口/波特率/舵机 ID/协议。

严格约束：只 cat / grep / find / unzip -l，绝不执行任何脚本、不改配置、不碰舵机。
"""
import os
import sys
import paramiko

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HOST = os.environ.get("RPI_HOST", "192.168.20.192")
USER = os.environ.get("RPI_USER", "unitree")
PASS = os.environ.get("RPI_PASS", "")

cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
cli.connect(HOST, username=USER, password=PASS, timeout=12,
            look_for_keys=False, allow_agent=False,
            banner_timeout=12, auth_timeout=12)


def run(cmd, cap=60):
    try:
        _, out, err = cli.exec_command(
            "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=25)
        o = out.read().decode("utf-8", "replace").strip()
        e = err.read().decode("utf-8", "replace").strip()
        ls = [l for l in o.splitlines() if l.strip()]
        for l in ls[:cap]:
            print("  " + l)
        if not ls:
            print("  (无输出)")
        if len(ls) > cap:
            print("  ... 共 %d 行，截断" % len(ls))
        if e:
            print("  [stderr] " + e.replace("\n", " | ")[:300])
    except Exception as ex:
        print("  [异常] %s: %s" % (type(ex).__name__, ex))


def sec(t):
    print("\n" + "=" * 70)
    print("### " + t)
    print("-" * 70)


sec("zulin 目录文件清单")
run("find /home/unitree/zulin -maxdepth 3 -type f -printf '%p  %s bytes\\n' "
    "2>/dev/null | sort | head -60")

sec("关键参数 grep（串口/波特率/ID/协议）")
pat = ("ttyUSB|/dev/tty|serial|baudrate|baud|1000000|115200|57600|"
       "ST3215|SCS|STS|PortHandler|packet|servo|joint|arm|gripper")
run("grep -rinE '%s' /home/unitree/zulin /home/unitree/redis接收.py "
    "2>/dev/null | head -60" % pat, 60)

sec("subscribe.py（正在运行的主程序）")
run("cat /home/unitree/zulin/subscribe.py 2>/dev/null", 90)

sec("redis接收.py")
run("cat /home/unitree/redis接收.py 2>/dev/null", 60)

sec("zulin.zip 内容清单（只读）")
run("unzip -l /home/unitree/zulin.zip 2>/dev/null | head -45", 45)

sec("开机自启 / 启动脚本线索")
run("grep -rinE 'subscribe|zulin|redis|python3' /home/unitree/.config/autostart "
    "/etc/rc.local /etc/xdg/autostart /home/unitree/.bashrc 2>/dev/null | head -25", 25)

cli.close()
print("\n" + "=" * 70)
print("结束：全程只读查看文本文件，未执行任何脚本、未改配置、未碰舵机。")
