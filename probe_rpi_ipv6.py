# -*- coding: utf-8 -*-
"""只读探查树莓派（网线直连，走 IPv6 link-local）。不修改任何东西。"""
import paramiko

HOST = "fe80::e0a6:ea89:7c84:b281%17"
USER = "unitree"
PASS = "12345678"
DIR = "/home/unitree/go2_arm"

cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    cli.connect(HOST, username=USER, password=PASS, timeout=15,
                look_for_keys=False, allow_agent=False,
                banner_timeout=15, auth_timeout=15)
except Exception as e:
    print("[FAIL] SSH 登录失败: %s" % e)
    raise SystemExit(1)
print("[OK] SSH 登录成功\n")


def run(cmd, timeout=25):
    _, out, err = cli.exec_command(
        "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=timeout)
    return (out.read().decode("utf-8", "replace").strip(),
            err.read().decode("utf-8", "replace").strip())


print("===== 1. 网卡与 IP (ip -4 / -6 addr) =====")
o, e = run("ip -br addr 2>/dev/null || ip addr")
print(o[:1500])

print("\n===== 2. 串口设备 =====")
o, e = run("ls -l /dev/serial/by-id/ 2>/dev/null; echo '--- ttyUSB ---'; ls -l /dev/ttyUSB* 2>/dev/null")
print(o[:1200])

print("\n===== 3. arm_bridge 目录文件 =====")
o, e = run("ls -la %s/ 2>/dev/null | head -40" % DIR)
print(o[:2000])

print("\n===== 4. 当前串口配置 =====")
o, e = run("cat %s/arm_bridge_config.json 2>/dev/null" % DIR)
print(o[:800] if o else "(无配置文件)")

print("\n===== 5. arm_bridge.py 版本标志 =====")
o, e = run("grep -nE 'def trajectory|def jog|ARM_POST_ACTIONS' %s/arm_bridge.py 2>/dev/null | head" % DIR)
print(o if o else "(未找到 P1 标志 / 文件不存在)")

print("\n===== 6. 服务状态 (8090) =====")
o, e = run("ps aux | grep -iE 'arm_bridge|arm_server' | grep -v grep; echo '--- 端口 ---'; (ss -ltnp 2>/dev/null || netstat -ltnp 2>/dev/null) | grep -E '8090|8081' || echo '8090/8081 未监听'")
print(o[:1200])

print("\n===== 7. 网络连接(确认 WiFi 15729) =====")
o, e = run("iwconfig 2>/dev/null | grep -iE 'ESSID|wlan' | head; echo '--- route ---'; ip route 2>/dev/null | head")
print(o[:1000])

cli.close()
print("\n[完成] 只读探查结束，未修改任何内容。")
