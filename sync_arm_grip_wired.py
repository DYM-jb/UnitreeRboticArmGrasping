# -*- coding: utf-8 -*-
"""同步带 grip set 的 arm_bridge.py 到树莓派，走网线直连 192.168.168.101。
- 备份远端旧版；不碰 arm_bridge_config.json（保留 by-id 串口配置）
- 上传后校验标记（action=="set" / grip(self,action,data）
- systemd --user 重启；验证 controller=online + 实测 grip set 回读
"""
import os, sys, json, time, socket
import paramiko

V4 = "192.168.168.101"
USER, PASS = "unitree", "12345678"
RDIR = "/home/unitree/go2_arm"
LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arm_bridge.py")


def port_open(host, port, timeout=2):
    try:
        s = socket.create_connection((host, port), timeout=timeout); s.close(); return True
    except Exception:
        return False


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
        except Exception:
            cli = None
    time.sleep(2)
if cli is None:
    print("[FAIL] 无法 SSH 到 %s" % V4, flush=True)
    sys.exit(1)


def run(cmd, t=25):
    _, o, e = cli.exec_command("export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=t)
    return (o.read().decode("utf-8", "replace").strip(),
            e.read().decode("utf-8", "replace").strip())


# 0) 探测托管方式
o, _ = run("systemctl --user is-active arm_bridge.service 2>/dev/null || echo INACTIVE")
systemd_active = (o == "active")
print("[0] systemd 状态: %s -> %s" % (o, "systemctl" if systemd_active else "nohup"), flush=True)

# 1) 备份
ts = time.strftime("%Y%m%d-%H%M%S")
o, _ = run("cd %s && cp arm_bridge.py arm_bridge.py.bak-grip-%s 2>/dev/null && echo BACKED || echo NOFILE" % (RDIR, ts))
print("[1] 备份远端旧版: %s (arm_bridge.py.bak-grip-%s)" % (o, ts), flush=True)

# 2) 上传
sftp = cli.open_sftp()
sftp.put(LOCAL, RDIR + "/arm_bridge.py")
print("[2] 已上传 (%d bytes)" % os.path.getsize(LOCAL), flush=True)

# 3) 校验标记
o, _ = run("grep -c 'action == \"set\"' %s/arm_bridge.py; grep -c 'def grip(self, action, data' %s/arm_bridge.py; grep -c 'b.grip(str(data.get' %s/arm_bridge.py" % (RDIR, RDIR, RDIR))
marks = o.splitlines()
print("[3] 标记 set/grip签名/调用 = %s (应 >=1/>=1/>=1)" % marks, flush=True)
if len(marks) < 3 or any(int(x or 0) < 1 for x in marks):
    print("[FAIL] 标记不全，中止", flush=True)
    sftp.close(); cli.close(); sys.exit(1)

# 4) 重启
if systemd_active:
    o, e = run("systemctl --user restart arm_bridge.service 2>&1; sleep 4; systemctl --user is-active arm_bridge.service", t=30)
    print("[4] systemd 重启: %s %s" % (o, e[:100]), flush=True)
else:
    o, _ = run("pgrep -f 'python3 -u arm_bridge.py' | xargs -r kill -9 2>/dev/null; sleep 1; "
               "cd %s && setsid nohup python3 -u arm_bridge.py > arm_bridge.log 2>&1 < /dev/null & " % RDIR +
               "sleep 4; echo STARTED", t=30)
    print("[4] nohup 重启: %s" % o, flush=True)

# 5) 验证 controller
o, _ = run("curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state", t=15)
try:
    st = json.loads(o)
    print("[5] controller=%s pyserial=%s port=%s last_error=%s" % (
        st.get("controller"), st.get("pyserial"),
        (st.get("port") or "")[:50], st.get("last_error")), flush=True)
    ctl_ok = st.get("controller") == "online"
except Exception:
    print("[5] 解析失败: %s" % o[:200], flush=True)
    ctl_ok = False

# 6) 实测 grip set（回读到目标角度）—— 需要使能
if ctl_ok:
    run("curl -s --max-time 3 -X POST http://127.0.0.1:8090/api/arm/arm -H 'Content-Type: application/json' -d '{}' > /dev/null")
    time.sleep(0.5)
    o, _ = run("curl -s --max-time 4 -X POST http://127.0.0.1:8090/api/arm/grip -H 'Content-Type: application/json' -d '{\"action\":\"set\",\"value\":2.48}'", t=10)
    print("[6] grip set 2.48 返回: %s" % o[:200], flush=True)
    time.sleep(0.5)
    o2, _ = run("curl -s --max-time 4 http://127.0.0.1:8090/api/arm/state", t=10)
    try:
        st2 = json.loads(o2)
        pos = st2.get("pos") or {}
        print("    回读 grip = %s (应≈2.48)" % pos.get("grip"), flush=True)
    except Exception:
        print("    回读解析失败: %s" % o2[:150], flush=True)

sftp.close(); cli.close()
print("\n[完成] 控制器状态: %s" % ("online ✓" if ctl_ok else "异常"), flush=True)
