# -*- coding: utf-8 -*-
"""网线直连场景：给树莓派 eth0 加临时 IPv4 + 备份 + 上传 P1 arm_bridge + 重启服务 + 验证。
循环触发 NDP 直到 SSH 通，抢占树莓派不稳定窗口。"""
import subprocess, time, socket, os, paramiko

HOST6 = "fe80::e0a6:ea89:7c84:b281%17"
RAW6 = "fe80::e0a6:ea89:7c84:b281"
USER, PASS = "unitree", "12345678"
RDIR = "/home/unitree/go2_arm"
LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arm_bridge.py")

def trigger():
    subprocess.run("ping -6 -n 1 -w 800 " + HOST6, shell=True, capture_output=True)
    subprocess.run("ping -6 -n 1 -w 800 ff02::1%17", shell=True, capture_output=True)

def port22():
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM); s.settimeout(1.5)
        s.connect((RAW6, 22, 0, 17)); s.close(); return True
    except Exception:
        return False

# 循环登录
cli = None
for i in range(30):
    trigger()
    if port22():
        try:
            cli = paramiko.SSHClient()
            cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            cli.connect(HOST6, username=USER, password=PASS, timeout=6,
                        look_for_keys=False, allow_agent=False, banner_timeout=6, auth_timeout=6)
            print("[OK] SSH 登录成功（第 %d 次）" % (i+1), flush=True)
            break
        except Exception as e:
            cli = None
    if i % 5 == 0:
        print("  等待树莓派就绪... (%d)" % i, flush=True)
    time.sleep(2)

if cli is None:
    print("[FAIL] 未能登录，树莓派 eth0 不稳定", flush=True)
    raise SystemExit(1)

def run(cmd, t=25):
    _, o, e = cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=t)
    return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()

# 1) 加临时 IPv4
o, _ = run("echo 12345678 | sudo -S ip addr add 192.168.168.101/24 dev eth0 2>/dev/null; ip -4 addr show eth0 | grep '192.168.168.101' || echo NOIP")
print("\n[1] 加 IPv4 192.168.168.101:", o, flush=True)

# 2) 备份旧程序
ts = time.strftime("%Y%m%d-%H%M%S")
o, _ = run("cd %s && cp arm_bridge.py arm_bridge.py.bak-wired-%s 2>/dev/null && echo BACKED || echo NOFILE" % (RDIR, ts))
print("[2] 备份旧程序:", o, flush=True)

# 3) 上传 P1 版
sftp = cli.open_sftp()
sftp.put(LOCAL, RDIR + "/arm_bridge.py")
o, _ = run("grep -c 'def trajectory' %s/arm_bridge.py" % RDIR)
print("[3] 上传 P1 版 (%d bytes), trajectory 计数=%s" % (os.path.getsize(LOCAL), o), flush=True)

# 4) 重启服务（用 boot 脚本方式，完整重定向）
o, _ = run("pkill -f 'python3 -u arm_bridge.py' 2>/dev/null; sleep 1; "
           "cd %s && nohup python3 -u arm_bridge.py > arm_bridge.log 2>&1 < /dev/null & " % RDIR +
           "sleep 3; (ss -ltn 2>/dev/null || netstat -ltn) | grep ':8090' || echo NOLISTEN", t=30)
print("[4] 重启服务:", o, flush=True)

# 5) 本地验证 controller (T:105 只读回读)
o, _ = run("sleep 1; curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state | head -c 500", t=15)
print("[5] 服务状态:", o, flush=True)

# 6) 确认 IPv4 从树莓派能 ping 电脑
o, _ = run("ping -c 2 -W 1 192.168.168.100 2>&1 | tail -2")
print("[6] ping 电脑:", o.replace(chr(10), " | "), flush=True)

sftp.close()
cli.close()
print("\n[完成]", flush=True)
