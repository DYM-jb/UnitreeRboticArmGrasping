# -*- coding: utf-8 -*-
"""抓在线窗口一次性完成：补IPv4 + 固化到systemd(ExecStartPre调用独立脚本) + 验证controller + 电脑侧代理验证。"""
import subprocess, time, socket, paramiko

V4 = "192.168.168.101"
R6 = "fe80::e0a6:ea89:7c84:b281%17"
RAW6 = "fe80::e0a6:ea89:7c84:b281"
USER, PASS = "unitree", "12345678"
SVC = "/home/unitree/.config/systemd/user/arm_bridge.service"
ENS = "/home/unitree/go2_arm/ensure_ipv4.sh"

def ping6():
    subprocess.run("ping -6 -n 1 -w 700 " + R6, shell=True, capture_output=True)
def open6():
    try:
        s=socket.socket(socket.AF_INET6,socket.SOCK_STREAM); s.settimeout(1); s.connect((RAW6,22,0,17)); s.close(); return True
    except: return False
def open4():
    try:
        s=socket.socket(socket.AF_INET,socket.SOCK_STREAM); s.settimeout(1); s.connect((V4,22)); s.close(); return True
    except: return False

cli=None; via=""
for i in range(60):
    if open4():
        try:
            c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(V4,username=USER,password=PASS,timeout=5,look_for_keys=False,allow_agent=False,banner_timeout=5)
            cli=c; via="IPv4"; print("[链路] IPv4",flush=True); break
        except: pass
    ping6()
    if open6():
        try:
            c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(R6,username=USER,password=PASS,timeout=5,look_for_keys=False,allow_agent=False,banner_timeout=5)
            cli=c; via="IPv6"; print("[链路] IPv6",flush=True); break
        except: pass
    if i%5==0: print("  等待窗口... v4=%s v6=%s"%(open4(),open6()),flush=True)
    time.sleep(2)
if cli is None:
    print("[FAIL] 未抓到在线窗口",flush=True); raise SystemExit(1)

def run(cmd,t=25):
    try:
        _,o,e=cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; "+cmd,timeout=t)
        return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()
    except Exception as ex:
        return "(ERR %s)"%type(ex).__name__, ""

# 1) 若是走 IPv6 进来的，补回 IPv4
if via=="IPv6":
    run("echo %s | sudo -S ip addr add %s/24 dev eth0 2>/dev/null"%(PASS,V4))
    time.sleep(1)
o,_=run("ip -4 addr show dev eth0 | grep -o '192.168.168.101' || echo NOIP")
print("[1] IPv4:",o,flush=True)

# 2) 写独立补 IPv4 脚本（避免 systemd unit 里复杂引号）
ens='#!/bin/sh\nip -4 addr show dev eth0 | grep -q 192.168.168.101 || echo %s | sudo -S ip addr add %s/24 dev eth0 2>/dev/null\nexit 0\n'%(PASS,V4)
sftp=cli.open_sftp()
with sftp.open(ENS,"w") as f: f.write(ens)
run("chmod +x %s"%ENS)
print("[2] ensure_ipv4.sh 已写入",flush=True)

# 3) 备份并写新 service（ExecStartPre 调用独立脚本）
run("cp -f %s %s.bak-final 2>/dev/null"%(SVC,SVC))
svc='''[Unit]
Description=GO2 Arm Bridge (P1)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/unitree/go2_arm
ExecStartPre=/home/unitree/go2_arm/ensure_ipv4.sh
ExecStart=/usr/bin/python3 -u /home/unitree/go2_arm/arm_bridge.py
Restart=always
RestartSec=3
StandardOutput=append:/home/unitree/go2_arm/arm_bridge.log
StandardError=append:/home/unitree/go2_arm/arm_bridge.log

[Install]
WantedBy=default.target
'''
with sftp.open(SVC,"w") as f: f.write(svc)
o,e=run("systemctl --user daemon-reload 2>&1 && echo RELOADED")
print("[3] daemon-reload:",o,flush=True)

# 4) 验证本地服务与 controller
o,_=run("systemctl --user is-active arm_bridge.service 2>&1")
o2,_=run("curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state | head -c 260")
print("[4] service:",o,"| API:",o2 if o2 else "(空)",flush=True)
sftp.close(); cli.close()

# 5) 电脑侧经 8080 代理验证
time.sleep(1)
def curl():
    r=subprocess.run("curl -s --max-time 8 --noproxy '*' http://127.0.0.1:8080/api/arm/state",shell=True,capture_output=True)
    return r.stdout.decode("utf-8","replace")
proxy=""
for k in range(3):
    proxy=curl()
    if 'online' in proxy: break
    time.sleep(2)
if 'controller": "online' in proxy or 'controller":"online' in proxy:
    print("[5] 8080代理: controller=online ✓ 网页可用",flush=True)
else:
    print("[5] 8080代理:",proxy[:180],flush=True)
print("\n[完成]",flush=True)
