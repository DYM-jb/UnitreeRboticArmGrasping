# -*- coding: utf-8 -*-
"""接好线后的纯只读复检：确认机械臂控制器串口 /dev/ttyUSB1 是否出现、
设备身份、是否被厂商进程占用，并盘点待清理目录。

严格只读：不打开串口、不写任何字节、不发任何运动指令、不改任何配置、
不启停任何服务、不删任何文件。
"""
import os
import sys
import paramiko

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HOST = "192.168.20.192"
USER = os.environ.get("RPI_USER", "unitree")
PASS = os.environ.get("RPI_PASS", "12345678")


def line(ch="=", n=72):
    print(ch * n)


def run(cli, cmd, timeout=25):
    try:
        _, out, err = cli.exec_command(
            "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=timeout
        )
        o = out.read().decode("utf-8", "replace").strip()
        e = err.read().decode("utf-8", "replace").strip()
        return o, e
    except Exception as ex:
        return "", "%s: %s" % (type(ex).__name__, ex)


def show(cli, title, cmd, cap=40):
    print("\n" + "-" * 72)
    print("### " + title)
    print("-" * 72)
    o, e = run(cli, cmd)
    ls = [l for l in o.splitlines() if l.strip()]
    if not ls and not e:
        print("  (无输出)")
    for l in ls[:cap]:
        print("  " + l)
    if len(ls) > cap:
        print("  ... 共 %d 行，截断" % len(ls))
    if e:
        print("  [stderr] " + e.replace("\n", " | ")[:400])


line()
print("接线后纯只读复检  ·  %s@%s" % (USER, HOST))
line()

cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    cli.connect(HOST, username=USER, password=PASS, timeout=12,
                look_for_keys=False, allow_agent=False,
                banner_timeout=12, auth_timeout=12)
    print("[ OK ] SSH 登录成功")
except Exception as ex:
    print("[FAIL] 登录失败：%s: %s" % (type(ex).__name__, ex))
    sys.exit(2)

show(cli, "身份 / 时间", "whoami; hostname; date '+%F %T %Z'")

show(cli, "全部串口节点 ttyUSB* / ttyACM* / ttyAMA*",
     "ls -l /dev/ttyUSB* /dev/ttyACM* /dev/ttyAMA* 2>/dev/null || echo '(没有任何 ttyUSB/ACM/AMA 节点)'")

show(cli, "usb 转串口绑定 by-id",
     "ls -l /dev/serial/by-id/ 2>/dev/null || echo '(无 by-id)'")

show(cli, "内核 USB 枚举日志 (dmesg)",
     "(dmesg 2>/dev/null || sudo -n dmesg 2>/dev/null) | "
     "grep -iE 'usb|ch34|cp210|ftdi|pl2303|cdc_acm|tty' | tail -30", 30)

show(cli, "USB 设备清单 (lsusb)",
     "lsusb 2>/dev/null || echo '(无 lsusb / 需权限)'", 30)

show(cli, "ttyUSB1 udev 身份 (厂商代码硬编码此端口)",
     "if [ -e /dev/ttyUSB1 ]; then "
     "udevadm info -a -n /dev/ttyUSB1 2>/dev/null | "
     "grep -iE 'idVendor|idProduct|manufacturer|product|serial' | head -20; "
     "else echo '/dev/ttyUSB1 不存在'; fi", 20)

show(cli, "串口占用 (谁打开了串口)",
     "for d in /dev/ttyUSB* /dev/ttyACM*; do [ -e \"$d\" ] || continue; "
     "echo \"== $d ==\"; fuser -v \"$d\" 2>&1; done; echo '--- lsof ---'; "
     "lsof /dev/ttyUSB* 2>/dev/null || echo '(lsof 无结果/未安装)'", 30)

show(cli, "厂商相关进程",
     "ps -eo pid,ppid,user,etime,args | "
     "grep -iE 'jixiebi|subscribe|redis-server|gensui|arm_bridge|arm_server' | "
     "grep -v grep || echo '(无相关进程)'", 20)

show(cli, "监听端口 (ss)",
     "ss -ltnp 2>/dev/null | head -20 || echo '(ss 不可用)'", 20)

show(cli, "待清理目录 ~/go2_arm/",
     "ls -la ~/go2_arm/ 2>/dev/null || echo '(目录不存在)'", 30)

show(cli, "pyserial 版本",
     "python3 -c 'import serial;print(\"pyserial\", serial.VERSION)' 2>&1")

show(cli, "serial 用户组 (能否免 sudo 开串口)",
     "id; echo '--- /dev/ttyUSB* 权限 ---'; "
     "ls -l /dev/ttyUSB* 2>/dev/null | awk '{print $1,$3,$4,$10}'")

cli.close()
line()
print("复检完成：全程只读，未打开串口、未写字节、未发运动指令、未改配置、未启停服务、未删文件。")
line()
