# -*- coding: utf-8 -*-
"""循环触发 NDP + SSH 登录，给 eth0 加临时 IPv4 192.168.168.101/24。不动 wlan0/串口/程序。"""
import subprocess, time, socket, paramiko

HOST6 = "fe80::e0a6:ea89:7c84:b281%17"
HOST6_RAW = "fe80::e0a6:ea89:7c84:b281"

def port22_open():
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM); s.settimeout(2)
        s.connect((HOST6_RAW, 22, 0, 17)); s.close(); return True
    except Exception:
        return False

cli = None
for attempt in range(15):
    # 触发邻居解析
    subprocess.run("ping -6 -n 1 -w 800 " + HOST6, shell=True, capture_output=True)
    if port22_open():
        try:
            cli = paramiko.SSHClient()
            cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            cli.connect(HOST6, username="unitree", password="12345678", timeout=8,
                        look_for_keys=False, allow_agent=False, banner_timeout=8, auth_timeout=8)
            print("[OK] SSH 登录成功（第 %d 次尝试）" % (attempt + 1))
            break
        except Exception as e:
            print("  第 %d 次登录失败: %s" % (attempt + 1, type(e).__name__))
            cli = None
    else:
        print("  第 %d 次: 22端口未就绪" % (attempt + 1))
    time.sleep(1)

if cli is None:
    print("[FAIL] 15 次均未能登录，树莓派 eth0 太不稳定")
    raise SystemExit(1)

def run(cmd, t=20):
    _, o, e = cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=t)
    return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()

print("\n===== 1. 本地验证 8090 服务 =====")
o, _ = run("curl -s --max-time 4 http://127.0.0.1:8090/api/arm/state | head -c 300")
print("  ", o if o else "(无响应)")

print("\n===== 2. 加临时 IPv4 192.168.168.101/24 =====")
o, _ = run("echo 12345678 | sudo -S ip addr add 192.168.168.101/24 dev eth0 2>/dev/null; ip -4 addr show eth0 | grep inet || echo FAIL")
print("  ", o)

print("\n===== 3. 树莓派 ping 电脑 192.168.168.100 =====")
o, _ = run("ping -c 2 -W 1 192.168.168.100 2>&1 | tail -2")
print("  ", o.replace(chr(10), " | "))

cli.close()
print("\n[完成]")
