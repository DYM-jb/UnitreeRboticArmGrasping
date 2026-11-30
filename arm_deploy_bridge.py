# -*- coding: utf-8 -*-
"""部署 arm_bridge.py 到树莓派并后台启动，随后做只读联调验证。

严格边界：
  - 只上传 2 个文件到 ~/go2_arm/（arm_bridge.py 与配置），不动厂商 zulin/ 目录；
  - 启动参数 auto_detect=false，connect() 只读探测 ttyUSB1（不存在→不发任何字节），
    绝不碰 ttyUSB0(UWB)、不上扭矩、不点动、不回中、不改任何系统配置；
  - 不改 redis_config.json、不动 subscribe.py / jixiebi.py；
  - 服务以 offline 状态起来是预期（控制器串口当前未就绪），用于验证降级与重连。
"""
import json
import os
import sys
import time

import paramiko

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HOST = "192.168.20.192"
USER = os.environ.get("RPI_USER", "unitree")
PASS = os.environ.get("RPI_PASS", "12345678")
REMOTE_DIR = "/home/unitree/go2_arm"
LOCAL_BRIDGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arm_bridge.py")

CONFIG = {
    "port": "/dev/ttyUSB1",
    "baud": 115200,
    "host": "0.0.0.0",
    "listen": 8090,
    "init": {"x": 94.9, "y": -8.3, "z": 1.6, "rot": 4.07, "grip": 3.48},
    "step": {"move": 50.0, "rot": 0.5, "grip": 0.2},
    "gripper": {"open": 1.28, "close": 3.48, "spd": 200, "acc": 5},
    "home": {"x": 50.0, "y": 0.0, "z": 50.0},
    "limit": {"x": [-50.0, 300.0], "y": [-200.0, 200.0], "z": [-50.0, 250.0]},
    "arm_ttl": 30.0,
    "auto_detect": False,
    "cmd_whitelist": [101, 105, 106, 1041],
    "reconnect_interval": 5.0,
}


def line(ch="=", n=72):
    print(ch * n)


def run(cli, cmd, timeout=30):
    _, out, err = cli.exec_command(
        "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=timeout)
    return (out.read().decode("utf-8", "replace").strip(),
            err.read().decode("utf-8", "replace").strip())


def spawn(cli, cmd):
    """fire-and-forget：独立 channel 发命令后立即关闭，绝不 read，
    避免后台进程持有 channel 导致 exec_command 读 stdout 阻塞/超时。"""
    tr = cli.get_transport()
    ch = tr.open_session()
    ch.settimeout(5)
    ch.exec_command(cmd)
    time.sleep(0.4)
    try:
        ch.close()
    except Exception:
        pass


line()
print("部署 arm_bridge.py（路线 B）· %s@%s" % (USER, HOST))
line()

cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
cli.connect(HOST, username=USER, password=PASS, timeout=12,
            look_for_keys=False, allow_agent=False,
            banner_timeout=12, auth_timeout=12)
print("[ OK ] SSH 登录成功\n")

sftp = cli.open_sftp()

# 1) 确保目录
try:
    sftp.stat(REMOTE_DIR)
except IOError:
    sftp.mkdir(REMOTE_DIR)
print("[ 1 ] 目标目录 %s 就绪" % REMOTE_DIR)

# 2) 上传主程序
sftp.put(LOCAL_BRIDGE, REMOTE_DIR + "/arm_bridge.py")
print("[ 2 ] 已上传 arm_bridge.py (%d bytes)" % os.path.getsize(LOCAL_BRIDGE))

# 3) 写明确配置
with sftp.open(REMOTE_DIR + "/arm_bridge_config.json", "w") as f:
    f.write(json.dumps(CONFIG, ensure_ascii=False, indent=2))
print("[ 3 ] 已写入 arm_bridge_config.json (auto_detect=false, port=/dev/ttyUSB1)")

# 4) 停止任何已有实例（幂等，仅杀 arm_bridge.py 进程，不碰其它）
run(cli, "pkill -f 'python3 .*arm_bridge.py' 2>/dev/null; sleep 0.5; echo done")
print("[ 4 ] 已清理可能存在的旧 arm_bridge 实例")

# 5) 后台启动（stdout/stderr 落日志，与终端/channel 完全分离）
#    setsid 让进程脱离会话；stdin 接 /dev/null；日志落文件。
start = ("cd %s && setsid nohup python3 -u arm_bridge.py "
         "> arm_bridge.log 2>&1 < /dev/null &" % REMOTE_DIR)
spawn(cli, start)
print("[ 5 ] 已发出后台启动命令（setsid + nohup）")

# 6) 等待服务就绪并读日志
time.sleep(2.5)
o, _ = run(cli, "cat %s/arm_bridge.log 2>/dev/null | tail -20" % REMOTE_DIR)
print("\n[ 6 ] 启动日志：")
for l in o.splitlines():
    print("      " + l)

# 7) 树莓派本地 curl 自测（只读 GET）
print("\n[ 7 ] 树莓派本地 HTTP 自测")
o, _ = run(cli, "curl -s --max-time 3 http://127.0.0.1:8090/api/arm/state")
try:
    st = json.loads(o)
    print("      controller = %s" % st.get("controller"))
    print("      armed      = %s" % st.get("armed"))
    print("      port_cfg   = %s" % st.get("port_config"))
    print("      pyserial   = %s" % st.get("pyserial"))
    print("      proto      = %s" % st.get("proto"))
    print("      last_error = %s" % (st.get("last_error") or "(无)"))
except Exception:
    print("      (无法解析响应) " + o[:200])

# 8) 确认进程与端口
print("\n[ 8 ] 进程 / 端口 / 厂商目录确认")
o, _ = run(cli, "ps -eo pid,args | grep '[a]rm_bridge.py'; echo ---; "
                "ss -ltnp 2>/dev/null | grep 8090 || echo '(8090 未监听)'; echo ---; "
                "ls ~/zulin/jixiebi.py 2>&1")
for l in o.splitlines():
    print("      " + l)

sftp.close()
cli.close()
line()
print("部署完成：新增 2 个文件 + 1 个后台服务；厂商程序/配置一字未改，机械臂零动作。")
line()
