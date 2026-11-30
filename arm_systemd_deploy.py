# -*- coding: utf-8 -*-
"""把 arm_bridge.service 装到树莓派 user systemd，enable --now 自愈启动。走 IPv4/IPv6 自愈。"""
import subprocess, time, socket, os, paramiko

V4 = "192.168.168.101"
R6 = "fe80::e0a6:ea89:7c84:b281%17"
RAW6 = "fe80::e0a6:ea89:7c84:b281"
RDIR = "/home/unitree/go2_arm"
SVC_LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arm_bridge.service")

def ping6():
    subprocess.run("ping -6 -n 1 -w 700 " + R6, shell=True, capture_output=True)
def open4():
    try:
        s=socket.socket(socket.AF_INET,socket.SOCK_STREAM); s.settimeout(1); s.connect((V4,22)); s.close(); return True
    except: return False
def open6():
    try:
        s=socket.socket(socket.AF_INET6,socket.SOCK_STREAM); s.settimeout(1); s.connect((RAW6,22,0,17)); s.close(); return True
    except: return False

def connect():
    if open4():
        try:
            c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(V4,username="unitree",password="12345678",timeout=5,look_for_keys=False,allow_agent=False,banner_timeout=5)
            print("  [链路] IPv4",flush=True); return c
        except: pass
    ping6()
    if open6():
        try:
            c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(R6,username="unitree",password="12345678",timeout=5,look_for_keys=False,allow_agent=False,banner_timeout=5)
            print("  [链路] IPv6",flush=True)
            # 补 IPv4
            c.exec_command("echo 12345678 | sudo -S ip addr add 192.168.168.101/24 dev eth0 2>/dev/null")
            time.sleep(1); return c
        except: pass
    return None

cli=None
for i in range(40):
    cli=connect()
    if cli: print("[OK] 第%d轮连上"%(i+1),flush=True); break
    if i%5==0: print("  等待... (v4=%s v6=%s)"%(open4(),open6()),flush=True)
    time.sleep(3)
if cli is None: print("[FAIL] 未连上",flush=True); raise SystemExit(1)

def run(cmd,t=20):
    _,o,e=cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; "+cmd,timeout=t)
    return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()

# 1) 停掉所有手动启动的旧进程（精确匹配 python3 的 arm_bridge，不误杀 shell）
o,_=run("pgrep -f 'python3 -u arm_bridge.py' | xargs -r kill -9 2>/dev/null; sleep 1; echo CLEANED")
print("[1] 清理旧进程:",o,flush=True)

# 2) 上传 service 文件
sftp=cli.open_sftp()
udir="/home/unitree/.config/systemd/user"
run("mkdir -p %s" % udir)
sftp.put(SVC_LOCAL, udir+"/arm_bridge.service")
print("[2] service 文件已上传",flush=True)

# 3) enable --now（loginctl linger 保证开机自启）
o,e=run("systemctl --user daemon-reload && systemctl --user enable arm_bridge.service 2>&1 && systemctl --user restart arm_bridge.service 2>&1; sleep 4; systemctl --user is-active arm_bridge.service",t=30)
print("[3] systemd 状态:",o,e[:120],flush=True)

# 4) 验证 API
o,_=run("curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state | head -c 400")
print("[4] 本地API:",o if o else "(空)",flush=True)

# 5) 进程/端口
o,_=run("pgrep -af 'python3 -u arm_bridge.py'; echo '---'; (ss -ltn 2>/dev/null||netstat -ltn)|grep ':8090'||echo NOLISTEN")
print("[5] 进程/端口:",o.replace(chr(10)," | "),flush=True)

sftp.close(); cli.close()
print("\n[完成]",flush=True)
