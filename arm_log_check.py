# -*- coding: utf-8 -*-
"""走IPv4读arm_bridge日志，诊断服务为何起不来。"""
import paramiko, socket, subprocess, time
V4="192.168.168.101"; RDIR="/home/unitree/go2_arm"

def wait4():
    for i in range(40):
        try:
            s=socket.socket(socket.AF_INET,socket.SOCK_STREAM); s.settimeout(1)
            s.connect((V4,22)); s.close(); return True
        except: pass
        # 尝试IPv6加IP
        try:
            s=socket.socket(socket.AF_INET6,socket.SOCK_STREAM); s.settimeout(1)
            s.connect(("fe80::e0a6:ea89:7c84:b281",22,0,17)); s.close()
            subprocess.run("ping -6 -n 1 fe80::e0a6:ea89:7c84:b281%17",shell=True,capture_output=True)
            c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect("fe80::e0a6:ea89:7c84:b281%17",username="unitree",password="12345678",timeout=5,look_for_keys=False,allow_agent=False)
            c.exec_command("echo 12345678 | sudo -S ip addr add 192.168.168.101/24 dev eth0 2>/dev/null")
            time.sleep(1); c.close()
        except: pass
        time.sleep(2)
    return False

if not wait4():
    print("[FAIL] 树莓派未上线"); raise SystemExit(1)

c=paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(V4,username="unitree",password="12345678",timeout=8,look_for_keys=False,allow_agent=False)
def run(cmd,t=15):
    _,o,e=c.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; "+cmd,timeout=t)
    return o.read().decode("utf-8","replace").strip(),e.read().decode("utf-8","replace").strip()

print("===== 日志全文 =====")
o,_=run("cat %s/arm_bridge.log 2>/dev/null | tail -40" % RDIR)
print(o if o else "(空)")

print("\n===== 进程 =====")
o,_=run("pgrep -af 'arm_bridge' || echo 无进程")
print(o)

print("\n===== 手动前台跑5秒看报错 =====")
o,e=run("cd %s && timeout 5 python3 -u arm_bridge.py 2>&1 | head -30" % RDIR, t=12)
print(o)
print("STDERR:", e[:200])
c.close()
