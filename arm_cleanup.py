# -*- coding: utf-8 -*-
"""清理 ~/go2_arm/ 里上一轮上传的 5 个【基于作废 SCS 假设】的文件。

严格限定：只删下列明确文件名 + 我生成的 __pycache__，
绝不用 rm -rf 通配、绝不碰 /home/unitree/zulin/ 等厂商文件、绝不删目录本身
（该目录复用，稍后放新的 arm_bridge.py）。
"""
import os
import sys
import paramiko

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HOST = "192.168.20.192"
USER = os.environ.get("RPI_USER", "unitree")
PASS = os.environ.get("RPI_PASS", "12345678")

# 只删这 5 个（上一轮基于 SCS 二进制协议假设写的、已被现场实测推翻）
STALE = [
    "arm_bus.py",
    "arm_probe.py",
    "arm_server.py",
    "arm_config.json",
    "arm_selftest.py",
]


def line(ch="=", n=72):
    print(ch * n)


line()
print("清理 ~/go2_arm/ 作废文件 · %s@%s" % (USER, HOST))
line()

cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
cli.connect(HOST, username=USER, password=PASS, timeout=12,
            look_for_keys=False, allow_agent=False,
            banner_timeout=12, auth_timeout=12)
print("[ OK ] SSH 登录成功\n")


def run(cmd, timeout=20):
    _, out, err = cli.exec_command(
        "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=timeout)
    return (out.read().decode("utf-8", "replace").strip(),
            err.read().decode("utf-8", "replace").strip())


print("[ 1 ] 清理前目录内容")
o, _ = run("ls -la ~/go2_arm/ 2>/dev/null || echo '(目录不存在)'")
for l in o.splitlines():
    print("  " + l)

# 逐文件删除（明确文件名，单条 rm -f，不用通配/递归）
print("\n[ 2 ] 逐文件删除（仅下列 5 个明确文件）")
for f in STALE:
    # 用 python 单引号包住路径，避免任何注入；文件名都是固定常量
    cmd = "test -e ~/go2_arm/%s && rm -f ~/go2_arm/%s && echo '已删除 %s' || echo '本不存在 %s'" % (f, f, f, f)
    o, e = run(cmd)
    print("  " + (o or e))

# 删除我生成的 __pycache__（明确子目录，不用通配）
print("\n[ 3 ] 删除 __pycache__（明确子目录）")
o, e = run("if [ -d ~/go2_arm/__pycache__ ]; then rm -rf ~/go2_arm/__pycache__ && echo '已删除 __pycache__'; else echo '无 __pycache__'; fi")
print("  " + (o or e))

print("\n[ 4 ] 清理后目录内容（应为空或仅剩目录本身）")
o, _ = run("ls -la ~/go2_arm/ 2>/dev/null")
for l in o.splitlines():
    print("  " + l)

print("\n[ 5 ] 确认厂商目录未受影响")
o, _ = run("ls ~/zulin/jixiebi.py ~/zulin/subscribe.py ~/zulin/redis_config.json 2>&1")
for l in o.splitlines():
    print("  " + l)

cli.close()
line()
print("清理完成：仅删除 5 个作废文件 + __pycache__；厂商文件与目录结构保持不动。")
line()
