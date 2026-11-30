# -*- coding: utf-8 -*-
"""同步最新版 arm_bridge.py（延迟优化+旋转方向修复）到树莓派，走网线直连 192.168.168.101。
- 备份远端旧版 arm_bridge.py；不碰 arm_bridge_config.json（保留 by-id 串口配置）
- 上传后校验关键标记（rot_absolute / wait=0.04）
- 按远端实际托管方式重启（systemd --user 优先，否则 setsid nohup）
- 验证 controller=online
"""
import os, sys, json, time, socket
import paramiko

V4 = "192.168.168.101"
USER, PASS = "unitree", "12345678"
RDIR = "/home/unitree/go2_arm"
LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arm_bridge.py")


def port_open(host, port, timeout=2):
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


# --- 连接（带重试，应对树莓派掉线老毛病）---
cli = None
for i in range(10):
    if port_open(V4, 22):
        try:
            cli = paramiko.SSHClient()
            cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            cli.connect(V4, username=USER, password=PASS, timeout=8,
                        look_for_keys=False, allow_agent=False,
                        banner_timeout=8, auth_timeout=8)
            print("[OK] SSH 登录成功（第 %d 次）" % (i + 1), flush=True)
            break
        except Exception as e:
            cli = None
    if i % 3 == 0:
        print("  等待树莓派... (%d) port22=%s" % (i, port_open(V4, 22)), flush=True)
    time.sleep(2)

if cli is None:
    print("[FAIL] 无法 SSH 到 %s，请检查网线/树莓派供电" % V4, flush=True)
    sys.exit(1)


def run(cmd, t=25):
    _, o, e = cli.exec_command(
        "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=t)
    return (o.read().decode("utf-8", "replace").strip(),
            e.read().decode("utf-8", "replace").strip())


# 0) 探测当前服务托管方式
o, _ = run("systemctl --user is-active arm_bridge.service 2>/dev/null || echo INACTIVE")
systemd_active = (o == "active")
print("[0] systemd 服务状态: %s -> 采用 %s 重启" %
      (o, "systemctl --user" if systemd_active else "setsid nohup"), flush=True)

# 1) 备份远端旧版
ts = time.strftime("%Y%m%d-%H%M%S")
o, _ = run("cd %s && cp arm_bridge.py arm_bridge.py.bak-fb-%s 2>/dev/null && echo BACKED || echo NOFILE" % (RDIR, ts))
print("[1] 备份远端旧版: %s (arm_bridge.py.bak-fb-%s)" % (o, ts), flush=True)

# 2) 上传新版
sftp = cli.open_sftp()
sftp.put(LOCAL, RDIR + "/arm_bridge.py")
print("[2] 已上传新版 arm_bridge.py (%d bytes)" % os.path.getsize(LOCAL), flush=True)

# 3) 校验关键标记（旋转方向修复 + 延迟优化）
o, _ = run("grep -c 'rot_absolute' %s/arm_bridge.py; grep -c 'wait=0.04' %s/arm_bridge.py; grep -c 'def trajectory' %s/arm_bridge.py" % (RDIR, RDIR, RDIR))
marks = o.splitlines()
print("[3] 标记校验 rot_absolute/wait0.04/trajectory = %s (应 >=1/>=2/>=1)" % marks, flush=True)
if len(marks) < 3 or int(marks[0] or 0) < 1 or int(marks[1] or 0) < 2:
    print("[FAIL] 标记不完整，上传可能失败，中止重启", flush=True)
    sftp.close(); cli.close(); sys.exit(1)

# 4) 按托管方式重启
if systemd_active:
    o, e = run("systemctl --user restart arm_bridge.service 2>&1; sleep 4; "
               "systemctl --user is-active arm_bridge.service", t=30)
    print("[4] systemd 重启: %s %s" % (o, e[:100]), flush=True)
else:
    o, _ = run("pgrep -f 'python3 -u arm_bridge.py' | xargs -r kill -9 2>/dev/null; sleep 1; "
               "cd %s && setsid nohup python3 -u arm_bridge.py > arm_bridge.log 2>&1 < /dev/null & " % RDIR +
               "sleep 4; echo STARTED", t=30)
    print("[4] nohup 重启: %s" % o, flush=True)

# 5) 验证 controller 在线（本地 curl）
o, _ = run("curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state | head -c 600", t=15)
print("[5] 本地 API 状态:", flush=True)
try:
    st = json.loads(o)
    for k in ("controller", "armed", "port_config", "pyserial", "last_error", "msg"):
        print("      %s = %s" % (k, st.get(k)), flush=True)
    ctl = st.get("controller")
    print("\n[结果] %s" % ("控制器 online，同步成功" if ctl == "online" else
                          "控制器 %s — 检查 USB/供电/串口" % ctl), flush=True)
except Exception:
    print("      (解析失败) %s" % o[:300], flush=True)

# 6) 端口确认
print("[6] 8090 监听:", port_open(V4, 8090), flush=True)

sftp.close()
cli.close()
print("\n[完成]", flush=True)
