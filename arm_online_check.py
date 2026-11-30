# -*- coding: utf-8 -*-
"""树莓派重启后：走 IPv6 补回 eth0 的 IPv4，确认 systemd 机械臂服务自愈，验证 controller online。"""
import subprocess, time, socket, paramiko

V4 = "192.168.168.101"
R6 = "fe80::e0a6:ea89:7c84:b281%17"
RAW6 = "fe80::e0a6:ea89:7c84:b281"
USER, PASS = "unitree", "12345678"

def ping6():
    subprocess.run("ping -6 -n 1 -w 700 " + R6, shell=True, capture_output=True)

def open6():
    try:
        s=socket.socket(socket.AF_INET6,socket.SOCK_STREAM); s.settimeout(1)
        s.connect((RAW6,22,0,17)); s.close(); return True
    except: return False

def open4():
    try:
        s=socket.socket(socket.AF_INET,socket.SOCK_STREAM); s.settimeout(1)
        s.connect((V4,22)); s.close(); return True
    except: return False

cli=None
for i in range(30):
    if open4():
        try:
            c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(V4,username=USER,password=PASS,timeout=5,look_for_keys=False,allow_agent=False,banner_timeout=5)
            cli=c; print("[链路] IPv4",flush=True); break
        except: pass
    ping6()
    if open6():
        try:
            c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(R6,username=USER,password=PASS,timeout=5,look_for_keys=False,allow_agent=False,banner_timeout=5)
            cli=c; print("[链路] IPv6",flush=True); break
        except: pass
    if i%5==0: print("  等待树莓派... (v4=%s v6=%s)"%(open4(),open6()),flush=True)
    time.sleep(2)

if cli is None:
    print("[FAIL] 未连上树莓派",flush=True); raise SystemExit(1)

def run(cmd,t=20):
    _,o,e=cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; "+cmd,timeout=t)
    return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()

# 1) 确保 eth0 有 IPv4（补回）
o,_=run("ip -4 addr show dev eth0 | grep -o '192.168.168.101' || echo NOIP")
if "NOIP" in o:
    run("echo %s | sudo -S ip addr add %s/24 dev eth0 2>/dev/null"%(PASS,V4))
    time.sleep(1)
    o2,_=run("ip -4 addr show dev eth0 | grep -o '192.168.168.101' || echo STILL_NOIP")
    print("[1] 补 IPv4:",o2,flush=True)
else:
    print("[1] IPv4 已在:",o,flush=True)

# 2) systemd 服务状态（开机应自愈拉起）
o,e=run("systemctl --user is-active arm_bridge.service 2>&1")
print("[2] systemd active:",o,flush=True)
if o.strip()!="active":
    o2,e2=run("systemctl --user restart arm_bridge.service 2>&1; sleep 4; systemctl --user is-active arm_bridge.service",t=30)
    print("[2] 重启后:",o2,e2[:100],flush=True)

# 3) 本地 API 验证 controller
o,_=run("curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state | head -c 500")
print("[3] 本地API:",o if o else "(空)",flush=True)

# 4) 进程/端口
o,_=run("pgrep -af 'python3 -u arm_bridge.py' | head -2; echo '---'; (ss -ltn 2>/dev/null||netstat -ltn)|grep ':8090'||echo NOLISTEN")
print("[4] 进程/端口:",o.replace(chr(10)," | "),flush=True)

cli.close()
print("\n[完成]",flush=True)
