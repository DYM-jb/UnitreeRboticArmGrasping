# -*- coding: utf-8 -*-
"""把厂商遗留程序只读下载到本地 vendor_src/ 供分析（不执行、不修改远端）。"""
import os
import sys
import paramiko

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HOST = os.environ.get("RPI_HOST", "192.168.20.192")
USER = os.environ.get("RPI_USER", "unitree")
PASS = os.environ.get("RPI_PASS", "")
BASE = "/home/unitree/zulin"
LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor_src")

FILES = [
    "jixiebi.py", "subscribe.py", "gensui.py",
    "redis_config.json", "subscribe.service", "install.sh",
]

os.makedirs(LOCAL, exist_ok=True)
cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
cli.connect(HOST, username=USER, password=PASS, timeout=12,
            look_for_keys=False, allow_agent=False,
            banner_timeout=12, auth_timeout=12)
sftp = cli.open_sftp()
for f in FILES:
    try:
        rp = "%s/%s" % (BASE, f)
        lp = os.path.join(LOCAL, f)
        sftp.get(rp, lp)
        print("  [ OK ] %-22s %6d bytes" % (f, os.path.getsize(lp)))
    except Exception as e:
        print("  [SKIP] %-22s %s" % (f, e))
# 额外：home 下的 redis接收.py
try:
    lp = os.path.join(LOCAL, "redis接收.py")
    sftp.get("/home/unitree/redis接收.py", lp)
    print("  [ OK ] %-22s %6d bytes" % ("redis接收.py", os.path.getsize(lp)))
except Exception as e:
    print("  [SKIP] redis接收.py", e)
sftp.close()
cli.close()
print("\n下载目录：%s" % LOCAL)
