# -*- coding: utf-8 -*-
"""走 IPv4 192.168.168.101 SSH，用 setsid + 完整重定向启动 arm_bridge 服务，验证。"""
import paramiko, time

RDIR = "/home/unitree/go2_arm"
cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
cli.connect("192.168.168.101", username="unitree", password="12345678", timeout=10,
            look_for_keys=False, allow_agent=False, banner_timeout=10)
def run(cmd, t=20):
    _, o, e = cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=t)
    return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()

print("===== 1. 清理旧进程 =====")
o, _ = run("pkill -9 -f 'arm_bridge.py' 2>/dev/null; sleep 1; pgrep -af arm_bridge.py || echo CLEAN")
print("  ", o)

print("\n===== 2. setsid 启动服务 =====")
start = ("cd %s && setsid python3 -u arm_bridge.py > arm_bridge.log 2>&1 < /dev/null & " % RDIR +
         "sleep 4; echo STARTED")
o, e = run(start, t=20)
print("  ", o, e[:100])

print("\n===== 3. 进程与端口 =====")
o, _ = run("pgrep -af arm_bridge.py; echo '---'; (ss -ltn 2>/dev/null||netstat -ltn)|grep ':8090'||echo NOLISTEN")
print("  ", o.replace(chr(10), " | "))

print("\n===== 4. 本地 API 状态 =====")
o, _ = run("curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state | head -c 500")
print("  ", o if o else "(空)")

print("\n===== 5. 日志末尾 =====")
o, _ = run("tail -12 %s/arm_bridge.log 2>/dev/null" % RDIR)
print("  ", o.replace(chr(10), " | ")[:600])

cli.close()
