# -*- coding: utf-8 -*-
"""自愈：循环等待树莓派上线(IPv6或IPv4) -> 确保IPv4 -> 启动arm_bridge -> 验证。
树莓派反复重启，脚本持续重试直到成功。"""
import subprocess, time, socket, paramiko

R6 = "fe80::e0a6:ea89:7c84:b281%17"
RAW6 = "fe80::e0a6:ea89:7c84:b281"
V4 = "192.168.168.101"
RDIR = "/home/unitree/go2_arm"

def ping6():
    subprocess.run("ping -6 -n 1 -w 700 " + R6, shell=True, capture_output=True)

def open6():
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM); s.settimeout(1.2)
        s.connect((RAW6, 22, 0, 17)); s.close(); return True
    except Exception:
        return False

def open4():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); s.settimeout(1.2)
        s.connect((V4, 22)); s.close(); return True
    except Exception:
        return False

def connect():
    if open4():
        try:
            c = paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(V4, username="unitree", password="12345678", timeout=6,
                      look_for_keys=False, allow_agent=False, banner_timeout=6, auth_timeout=6)
            print("  [链路] IPv4 登录成功", flush=True); return c
        except Exception: pass
    ping6()
    if open6():
        try:
            c = paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(R6, username="unitree", password="12345678", timeout=6,
                      look_for_keys=False, allow_agent=False, banner_timeout=6, auth_timeout=6)
            print("  [链路] IPv6 登录成功", flush=True); return c
        except Exception: pass
    return None

def run(c, cmd, t=20):
    _, o, e = c.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=t)
    return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()

cli = None
for i in range(40):
    cli = connect()
    if cli:
        print("[OK] 第 %d 轮连上树莓派" % (i+1), flush=True); break
    if i % 4 == 0:
        print("  等待树莓派上线... (第%d轮, IPv4=%s IPv6=%s)" % (i, open4(), open6()), flush=True)
    time.sleep(3)

if cli is None:
    print("[FAIL] 120秒内树莓派未上线", flush=True); raise SystemExit(1)

# 1) 确保 IPv4 存在
o, _ = run(cli, "ip -4 addr show eth0 | grep '192.168.168.101' || echo MISSING")
if "MISSING" in o:
    o, _ = run(cli, "echo 12345678 | sudo -S ip addr add 192.168.168.101/24 dev eth0 2>/dev/null; ip -4 addr show eth0 | grep '192.168.168.101' || echo FAIL")
    print("[1] 补加 IPv4:", o, flush=True)
else:
    print("[1] IPv4 已存在:", o.strip(), flush=True)

# 2) 确认 P1 程序在
o, _ = run(cli, "grep -c 'def trajectory' %s/arm_bridge.py" % RDIR)
print("[2] P1程序 trajectory 计数:", o, flush=True)

# 3) 启动服务
o, _ = run(cli, "pkill -9 -f 'arm_bridge.py' 2>/dev/null; sleep 1; cd %s && setsid python3 -u arm_bridge.py > arm_bridge.log 2>&1 < /dev/null & sleep 4; pgrep -af arm_bridge.py || echo NOPROC" % RDIR, t=25)
print("[3] 启动服务:", o.replace(chr(10), " | "), flush=True)

# 4) 验证本地 API
o, _ = run(cli, "curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state | head -c 400")
print("[4] 本地API:", o if o else "(空)", flush=True)

cli.close()
print("\n[完成]", flush=True)
