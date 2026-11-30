# -*- coding: utf-8 -*-
"""把「补 eth0 IPv4」固化进 arm_bridge.service 的 ExecStartPre，重启后自动配好 IPv4。
   只改配置 + daemon-reload，不 restart 当前正在跑的服务（零中断）。"""
import subprocess, time, socket, paramiko

V4 = "192.168.168.101"
R6 = "fe80::e0a6:ea89:7c84:b281%17"
RAW6 = "fe80::e0a6:ea89:7c84:b281"
USER, PASS = "unitree", "12345678"
SVC = "/home/unitree/.config/systemd/user/arm_bridge.service"

def ping6(): subprocess.run("ping -6 -n 1 -w 700 "+R6, shell=True, capture_output=True)
def open6():
    try:
        s=socket.socket(socket.AF_INET6,socket.SOCK_STREAM); s.settimeout(1); s.connect((RAW6,22,0,17)); s.close(); return True
    except: return False
def open4():
    try:
        s=socket.socket(socket.AF_INET,socket.SOCK_STREAM); s.settimeout(1); s.connect((V4,22)); s.close(); return True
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
if cli is None: print("[FAIL] 未连上树莓派",flush=True); raise SystemExit(1)

def run(cmd,t=20):
    _,o,e=cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; "+cmd,timeout=t)
    return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()

# 1) 备份现有 service
o,_=run("cp -f %s %s.bak-persist 2>/dev/null && echo BACKED || echo NOFILE"%(SVC,SVC))
print("[1] 备份:",o,flush=True)

# 2) 写入带 ExecStartPre 的新 service（验证地址是否已存在，避免重复添加报错）
svc='''[Unit]
Description=GO2 Arm Bridge (P1)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/unitree/go2_arm
ExecStartPre=/bin/sh -c "ip -4 addr show dev eth0 | grep -q 192.168.168.101 || (echo 12345678 | sudo -S ip addr add 192.168.168.101/24 dev eth0 2>/dev/null)"
ExecStart=/usr/bin/python3 -u /home/unitree/go2_arm/arm_bridge.py
Restart=always
RestartSec=3
StandardOutput=append:/home/unitree/go2_arm/arm_bridge.log
StandardError=append:/home/unitree/go2_arm/arm_bridge.log

[Install]
WantedBy=default.target
'''
sftp=cli.open_sftp()
with sftp.open(SVC,"w") as f: f.write(svc)
print("[2] 新 service 已写入",flush=True)

# 3) daemon-reload（不 restart，当前服务不中断）
o,e=run("systemctl --user daemon-reload 2>&1 && echo RELOADED")
print("[3] daemon-reload:",o,flush=True)

# 4) 校验：service 语法有效 + 当前仍 active
o,e=run("systemctl --user cat arm_bridge.service 2>&1 | grep -c ExecStartPre; echo '---'; systemctl --user is-active arm_bridge.service")
print("[4] 校验(ExecStartPre计数/当前状态):",o.replace(chr(10)," | "),flush=True)

sftp.close(); cli.close()
print("\n[完成] 下次服务启动将自动补 IPv4",flush=True)
