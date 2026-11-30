# -*- coding: utf-8 -*-
"""等待 arm_bridge controller 上线，实测 grip set 2.48 回读。不重启服务。"""
import sys, json, time, socket
import paramiko

V4 = "192.168.168.101"; USER, PASS = "unitree", "12345678"
cli = None

def connect():
    for i in range(15):
        try:
            s = socket.create_connection((V4, 22), timeout=2); s.close()
            c = paramiko.SSHClient(); c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(V4, username=USER, password=PASS, timeout=8, look_for_keys=False,
                      allow_agent=False, banner_timeout=8, auth_timeout=8)
            print("[SSH] connected", flush=True); return c
        except Exception as e:
            print("[SSH] retry %d: %s" % (i+1, str(e)[:70]), flush=True); time.sleep(2)
    return None

cli = connect()
if cli is None: sys.exit(1)

def run(cmd, t=12):
    global cli
    full = "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd
    for attempt in range(2):
        try:
            _, o, e = cli.exec_command(full, timeout=t)
            return o.read().decode("utf-8", "replace").strip(), e.read().decode("utf-8", "replace").strip()
        except Exception as ex:
            print("[WARN] exec fail %s, reconnect" % str(ex)[:60], flush=True)
            try: cli.close()
            except Exception: pass
            cli = connect()
            if cli is None: return "", ""
    return "", ""

st = {}
for i in range(15):
    o, e = run("curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state")
    if o:
        try:
            st = json.loads(o)
        except Exception:
            st = {}
    ctl = st.get("controller")
    print("[state %02d] controller=%s pyserial=%s last_error=%s raw=%s" % (
        i+1, ctl, st.get("pyserial"), st.get("last_error"), (o or "")[:60]), flush=True)
    if ctl == "online":
        break
    time.sleep(2)

if st.get("controller") != "online":
    print("[FAIL] controller 未能上线", flush=True)
    o, e = run("systemctl --user show arm_bridge.service -p ActiveState -p SubState -p NRestarts; "
               "journalctl --user -u arm_bridge.service -n 25 --no-pager 2>/dev/null | tail -25")
    print("[diag]\n%s" % o, flush=True)
    try: cli.close()
    except Exception: pass
    sys.exit(2)

# 使能 + grip set
run("curl -s --max-time 3 -X POST http://127.0.0.1:8090/api/arm/arm "
    "-H 'Content-Type: application/json' -d '{}' > /dev/null 2>&1; echo ARMED")
time.sleep(0.5)
body = json.dumps({"action": "set", "value": 2.48})
o, e = run("curl -s --max-time 4 -X POST http://127.0.0.1:8090/api/arm/grip "
           "-H 'Content-Type: application/json' -d '%s'" % body)
print("\n[grip set 2.48] 返回: %s" % o[:200], flush=True)
time.sleep(0.8)
o2, _ = run("curl -s --max-time 4 http://127.0.0.1:8090/api/arm/state")
try:
    pos = json.loads(o2).get("pos") or {}
    grip = pos.get("grip")
    print("[回读] grip = %s (目标 2.48)  %s" % (
        grip, "✓ OK" if grip is not None and abs(float(grip) - 2.48) < 0.15 else "✗ 偏差"), flush=True)
except Exception:
    print("[回读] 解析失败: %s" % o2[:150], flush=True)

try: cli.close()
except Exception: pass
print("[完成]", flush=True)
