# -*- coding: utf-8 -*-
"""接线/上电后 USB 层深入【只读】诊断。

目的：确认内核到底有没有看到「机械臂下位机控制器」这次插入/上电产生的 USB 枚举。
严格只读：只看 dmesg / lsusb / sysfs / 日志 / 进程 / 配置；不打开串口写字节、
不发运动指令、不改任何配置、不启停服务、不删文件、不留远端文件。
"""
import os
import sys
import socket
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
            "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=timeout)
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


# ---------- 0) 电脑侧：绕开本机 http_proxy，socket 直连 8090 ----------
line()
print("USB 层深入只读诊断  ·  %s@%s" % (USER, HOST))
line()
print("\n[本机] socket 直连 192.168.20.192:8090（绕开代理，判断服务是否真挂）")
s = socket.socket()
s.settimeout(3)
try:
    s.connect((HOST, 8090))
    s.sendall(b"GET /api/arm/state HTTP/1.0\r\nHost: 192.168.20.192\r\n\r\n")
    data = s.recv(1024)
    print("  TCP 8090 可连，应答首行: %s" % data.decode("utf-8", "replace").splitlines()[0])
except Exception as ex:
    print("  TCP 8090 直连失败: %s: %s" % (type(ex).__name__, ex))
    print("  → 服务当前未在 8090 监听（电脑侧 502 多半是本机代理对不可达地址的应答）")
finally:
    s.close()

cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    cli.connect(HOST, username=USER, password=PASS, timeout=12,
                look_for_keys=False, allow_agent=False,
                banner_timeout=12, auth_timeout=12)
    print("\n[ OK ] SSH 登录成功")
except Exception as ex:
    print("[FAIL] 登录失败：%s: %s" % (type(ex).__name__, ex))
    sys.exit(2)

show(cli, "启动时间 / 当前时间（判断是否刚重启）",
     "uptime -p; uptime -s 2>/dev/null; who -b 2>/dev/null; date '+%F %T %Z'")

show(cli, "dmesg 尾部（人类可读时间，看 13:0x 之后有无新插入事件）",
     "(dmesg -T 2>/dev/null || sudo -n dmesg -T 2>/dev/null || dmesg 2>/dev/null) | tail -45", 45)

show(cli, "dmesg 全部 USB 枚举/断开/串口绑定事件",
     "(dmesg 2>/dev/null || sudo -n dmesg 2>/dev/null) | "
     "grep -iE 'new (full|high|super|low)-speed|USB disconnect|device number|"
     "ch34|cp210|ftdi|pl2303|cdc_acm|attached to tty|ttyUSB|ttyACM|ttyS' | tail -50", 50)

show(cli, "lsusb 设备清单",
     "lsusb 2>/dev/null || echo '(无 lsusb)'", 30)

show(cli, "lsusb -t 设备树（看挂在哪个 hub / 端口）",
     "lsusb -t 2>/dev/null || echo '(无 lsusb -t)'", 30)

show(cli, "sysfs 全部 USB 设备 VID:PID / 厂商 / 产品 / 串口绑定",
     "for d in /sys/bus/usb/devices/*/; do [ -f \"$d/idVendor\" ] || continue; "
     "v=$(cat \"$d/idVendor\" 2>/dev/null); p=$(cat \"$d/idProduct\" 2>/dev/null); "
     "prod=$(cat \"$d/product\" 2>/dev/null); mfr=$(cat \"$d/manufacturer\" 2>/dev/null); "
     "busnum=$(cat \"$d/busnum\" 2>/dev/null); devnum=$(cat \"$d/devnum\" 2>/dev/null); "
     "echo \"bus=$busnum dev=$devnum  $v:$p  mfr=[$mfr] product=[$prod]\"; "
     "ttys=$(ls \"$d\" 2>/dev/null | grep -iE '^ttyUSB|^ttyACM' | tr '\\n' ' '); "
     "[ -n \"$ttys\" ] && echo \"    绑定串口: $ttys\"; done", 50)

show(cli, "当前所有 tty 节点 + 是否可打开",
     "ls -l /dev/ttyUSB* /dev/ttyACM* 2>/dev/null; echo '--- 谁占用 ---'; "
     "fuser -v /dev/ttyUSB* /dev/ttyACM* 2>&1 || echo '(fuser 无占用)'", 20)

show(cli, "arm_bridge.log（上次为何停 / 有没有报错）",
     "cat ~/go2_arm/arm_bridge.log 2>/dev/null | tail -40 || echo '(无日志)'", 40)

show(cli, "arm_bridge_config.json（当前端口/自动探测设置）",
     "cat ~/go2_arm/arm_bridge_config.json 2>/dev/null || echo '(无配置)'", 20)

show(cli, "arm_bridge 进程 / 是否开机自启",
     "ps -ef | grep -i arm_bridge | grep -v grep || echo '(无 arm_bridge 进程)'; "
     "echo '--- 自启单元 ---'; "
     "(systemctl --user list-unit-files 2>/dev/null; "
     "systemctl list-unit-files 2>/dev/null) | grep -iE 'arm|go2_arm' || echo '(无 arm_bridge 自启单元)'; "
     "ls -l ~/.config/systemd/user/*arm* /etc/systemd/system/*arm* 2>/dev/null || true", 20)

show(cli, "厂商进程（重启后自启的部分）",
     "ps -eo pid,etime,args | grep -iE 'jixiebi|subscribe|redis-server|gensui' | "
     "grep -v grep || echo '(无)'", 15)

cli.close()
line()
print("诊断完成：全程只读，未打开串口写字节、未发运动指令、未改配置、未启停服务、未删文件。")
line()
