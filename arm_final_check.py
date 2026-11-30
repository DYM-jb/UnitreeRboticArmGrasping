# -*- coding: utf-8 -*-
"""收尾只读确认：机械臂控制器串口 /dev/ttyUSB1 是否曾枚举、厂商进程状态、历史线索。
全程不向串口写任何字节、不启动任何程序、不改配置。"""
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


def sec(t):
    print("\n" + "=" * 68)
    print("### " + t)
    print("-" * 68)


def run(cmd, cap=40):
    try:
        _, out, err = cli.exec_command(
            "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=25)
        o = out.read().decode("utf-8", "replace").strip()
        ls = [l for l in o.splitlines() if l.strip()]
        for l in ls[:cap]:
            print("  " + l)
        if not ls:
            print("  (无输出)")
        if len(ls) > cap:
            print("  ... 共 %d 行，截断" % len(ls))
    except Exception as ex:
        print("  [异常] %s: %s" % (type(ex).__name__, ex))


sec("当前所有 ttyUSB 节点（厂商预期 ttyUSB1 给机械臂）")
run("ls -l /dev/ttyUSB* /dev/ttyACM* 2>&1; echo '-- by-id 全量 --'; "
    "find /dev/serial -type l -printf '%f -> %l\\n' 2>/dev/null")

sec("USB 枚举全历史（是否曾有第二个串口 / 断连记录）")
run("(sudo -n dmesg 2>/dev/null || dmesg 2>/dev/null) | "
    "grep -iE 'usb [0-9]-[0-9]|ch34|cp210|ftdi|pl2303|ttyUSB|disconnect|reset|over-current' "
    "| tail -40")

sec("厂商控制进程是否在跑")
run("ps -eo pid,user,args | grep -iE 'jixiebi|gensui|subscribe|wanjuqiang|yuyin|redis' "
    "| grep -v grep")

sec("subscribe 服务状态（只读）")
run("systemctl --user status subscribe.service --no-pager -l 2>&1 | head -18; "
    "echo '-- 是否开机自启 --'; systemctl --user is-enabled subscribe.service 2>&1")

sec("zulin 目录全部脚本")
run("find /home/unitree/zulin -maxdepth 1 -type f -name '*.py' -printf '%f  %s B\\n' | sort")

sec("bash_history 里与机械臂/串口相关的操作线索")
run("grep -inE 'jixiebi|ttyUSB|serial|python3|chmod|Jstart|redis|stty|minicom' "
    "/home/unitree/.bash_history 2>/dev/null | tail -35")

sec("Redis 当前频道（只读）")
run("(redis-cli -h 127.0.0.1 pubsub channels 2>&1 | head -20) || echo '无 redis-cli'")

sec("串口控制台占用（ttyAMA10 被 getty 占，不能给机械臂用）")
run("systemctl is-active serial-getty@ttyAMA10.service 2>&1; "
    "ps -eo pid,args | grep -E 'getty.*ttyAMA10' | grep -v grep")

cli.close()
print("\n" + "=" * 68)
print("结束：全程只读，未向串口写入、未启动/停止任何进程、未改配置、未碰舵机。")
