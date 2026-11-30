# -*- coding: utf-8 -*-
"""
同步 P1 版 arm_bridge.py 到树莓派（狗热点 15729 场景）
- 目标: 192.168.12.101
- 只上传 arm_bridge.py，备份旧版；不覆盖 arm_bridge_config.json（保留已修好的 CP2102N by-id 串口配置）
- 重启 arm_bridge 服务并验证 controller=online
运行前提: 电脑已连狗热点 15729，能 ping 通 192.168.12.101
"""
import os, sys, json, time
import paramiko

HOST = os.environ.get("RPI_HOST", "192.168.12.101")
USER = os.environ.get("RPI_USER", "unitree")
PASS = os.environ.get("RPI_PASS", "12345678")
REMOTE_DIR = "/home/unitree/go2_arm"
LOCAL_BRIDGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arm_bridge.py")


def run(cli, cmd, timeout=30):
    _, out, err = cli.exec_command(
        "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=timeout)
    return (out.read().decode("utf-8", "replace").strip(),
            err.read().decode("utf-8", "replace").strip())


def spawn(cli, cmd):
    tr = cli.get_transport()
    ch = tr.open_session()
    ch.settimeout(5)
    ch.exec_command(cmd)
    time.sleep(0.4)
    try:
        ch.close()
    except Exception:
        pass


print("同步 P1 版 arm_bridge.py -> %s@%s" % (USER, HOST), flush=True)
cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    cli.connect(HOST, username=USER, password=PASS, timeout=12,
                look_for_keys=False, allow_agent=False,
                banner_timeout=12, auth_timeout=12)
except Exception as e:
    print("[FAIL] SSH 连接失败: %s" % e, flush=True)
    print("       请确认: 电脑在 15729 网 / 树莓派已上电并连 15729 / IP 是 %s" % HOST, flush=True)
    sys.exit(1)
print("[OK] SSH 登录成功\n", flush=True)

# 0) 读取当前串口配置（只读，确认是 CP2102N by-id 而非 ttyUSB1）
o, _ = run(cli, "cat %s/arm_bridge_config.json 2>/dev/null" % REMOTE_DIR)
print("[0] 树莓派当前配置:", flush=True)
port_cfg = "?"
try:
    cfg = json.loads(o)
    port_cfg = cfg.get("port", "?")
    print("      port = %s" % port_cfg, flush=True)
    print("      listen = %s" % cfg.get("listen", "?"), flush=True)
    if "ttyUSB1" in str(port_cfg):
        print("      [警告] 当前配的是 ttyUSB1，之前实测那是 UWB，不是机械臂控制器！", flush=True)
except Exception:
    print("      (配置读取/解析失败) 原文: %s" % o[:200], flush=True)

sftp = cli.open_sftp()

# 1) 备份旧 arm_bridge.py
ts = time.strftime("%Y%m%d-%H%M%S")
o, _ = run(cli, "cd %s && [ -f arm_bridge.py ] && cp arm_bridge.py arm_bridge.py.bak-%s && echo backed || echo nofile" % (REMOTE_DIR, ts))
print("\n[1] 旧程序备份: %s" % o, flush=True)

# 2) 上传 P1 版 arm_bridge.py
sftp.put(LOCAL_BRIDGE, REMOTE_DIR + "/arm_bridge.py")
size = os.path.getsize(LOCAL_BRIDGE)
print("[2] 已上传 P1 版 arm_bridge.py (%d bytes)" % size, flush=True)

# 3) 确认上传的版本含 trajectory（P1 标志）
o, _ = run(cli, "grep -c 'def trajectory' %s/arm_bridge.py" % REMOTE_DIR)
print("[3] trajectory 函数计数: %s (应为 >=1)" % o, flush=True)

# 4) 停旧实例 + 后台重启（不碰 config）
run(cli, "pkill -f 'python3 .*arm_bridge.py' 2>/dev/null; sleep 0.5; echo done")
start = ("cd %s && setsid nohup python3 -u arm_bridge.py "
         "> arm_bridge.log 2>&1 < /dev/null &" % REMOTE_DIR)
spawn(cli, start)
print("[4] 已重启 arm_bridge 服务", flush=True)

# 5) 等服务就绪 + 读日志
time.sleep(3)
o, _ = run(cli, "cat %s/arm_bridge.log 2>/dev/null | tail -20" % REMOTE_DIR)
print("\n[5] 启动日志:", flush=True)
for line in o.splitlines():
    print("      " + line, flush=True)

# 6) 本地自测 controller 状态
print("\n[6] 树莓派本地自测 /api/arm/state:", flush=True)
o, _ = run(cli, "curl -s --max-time 3 http://127.0.0.1:8090/api/arm/state")
try:
    st = json.loads(o)
    for k in ("controller", "armed", "port_config", "pyserial", "last_error"):
        print("      %s = %s" % (k, st.get(k)), flush=True)
    ctl = st.get("controller")
    if ctl == "online":
        print("\n[结果] 控制器 online，机械臂就绪，可以去网页测试了", flush=True)
    else:
        print("\n[结果] 控制器 %s — 检查 USB/供电/串口配置" % ctl, flush=True)
except Exception:
    print("      (无法解析) %s" % o[:300], flush=True)

sftp.close()
cli.close()
