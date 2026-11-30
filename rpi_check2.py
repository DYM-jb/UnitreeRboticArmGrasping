# -*- coding: utf-8 -*-
"""只读：1) 原始socket验证8090 HTTP  2) 查树莓派网络管理方式"""
import socket, paramiko

print("===== A. 原始 socket 验证 8090 HTTP（走 IPv6 scope 17）=====")
try:
    s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM); s.settimeout(6)
    s.connect(("fe80::e0a6:ea89:7c84:b281", 8090, 0, 17))
    s.sendall(b"GET /api/arm/state HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    data = b""
    while True:
        try:
            b = s.recv(4096)
            if not b: break
            data += b
        except socket.timeout:
            break
    print("  原始HTTP响应:", data[:400].decode("utf-8", "replace").replace("\r\n", " | "))
    s.close()
except Exception as e:
    print("  失败:", type(e).__name__, str(e)[:150])

print("\n===== B. 树莓派网络管理方式 =====")
cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
cli.connect("fe80::e0a6:ea89:7c84:b281%17", username="unitree", password="12345678",
            timeout=15, look_for_keys=False, allow_agent=False, banner_timeout=15)
def run(cmd, t=20):
    _, o, e = cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=t)
    return o.read().decode("utf-8","replace").strip(), e.read().decode("utf-8","replace").strip()

o, e = run("nmcli -t -f NAME,TYPE,DEVICE con show 2>/dev/null || echo NMCLI_UNAVAILABLE")
print("  nmcli 连接:", o[:600])

o, e = run("nmcli -t -f NAME,IP4.ADDRESS,IP6.ADDRESS con show 2>/dev/null | head -20")
print("  nmcli IP:", o[:600])

o, e = run("sudo -n cat /etc/dhcpcd.conf 2>/dev/null | grep -vE '^#|^$' | head -30 || echo NO_SUDO")
print("  dhcpcd.conf:", o[:600] if o else "(空)")

o, e = run("systemctl is-active NetworkManager 2>/dev/null; systemctl is-active dhcpcd 2>/dev/null")
print("  服务(NM/dhcpcd):", o.replace(chr(10), " / "))

cli.close()
print("\n[只读完成]")
