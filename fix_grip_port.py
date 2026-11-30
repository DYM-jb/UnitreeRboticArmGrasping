# -*- coding: utf-8 -*-
"""清理 8090 端口占用（旧手动进程），让 systemd 加载含 grip set 的新版 arm_bridge.py，
再实测 grip set 2.48 回读是否 ≈2.48。

健壮性：
- 分步短命令，避免长 sleep 卡死 SSH channel（上次 EOFError 的根因）
- 每条命令断线自动重连重试一次
- 精确按 PID kill，避免 pkill -f 误杀承载 shell
"""
import sys, json, time, socket
import paramiko

V4 = "192.168.168.101"
USER, PASS = "unitree", "12345678"
cli = None


def connect():
    for i in range(15):
        try:
            s = socket.create_connection((V4, 22), timeout=2); s.close()
            c = paramiko.SSHClient()
            c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(V4, username=USER, password=PASS, timeout=8,
                      look_for_keys=False, allow_agent=False,
                      banner_timeout=8, auth_timeout=8)
            print("[SSH] connected (try %d)" % (i + 1), flush=True)
            return c
        except Exception as e:
            print("[SSH] retry %d: %s" % (i + 1, str(e)[:90]), flush=True)
            time.sleep(2)
    return None


cli = connect()
if cli is None:
    print("[FAIL] SSH unreachable", flush=True)
    sys.exit(1)


def run(cmd, t=15, retry=True):
    global cli
    full = "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd
    try:
        _, o, e = cli.exec_command(full, timeout=t)
        return o.read().decode("utf-8", "replace").strip(), e.read().decode("utf-8", "replace").strip()
    except Exception as ex:
        print("[WARN] exec failed(%s); reconnecting" % str(ex)[:80], flush=True)
        try: cli.close()
        except Exception: pass
        cli = connect()
        if cli is None: return "", ""
        if retry:
            _, o, e = cli.exec_command(full, timeout=t)
            return o.read().decode("utf-8", "replace").strip(), e.read().decode("utf-8", "replace").strip()
        return "", ""


# ---- 1) 停 systemd（避免杀掉后又被自动拉起）----
o, e = run("systemctl --user stop arm_bridge.service 2>&1; echo STOP_DONE")
print("[1] stop systemd: %s %s" % (o, e[:80]), flush=True)
time.sleep(1)

# ---- 2) 列出所有 arm_bridge 进程，按 PID 精确 kill ----
o, e = run("pgrep -af 'arm_bridge.py' || true")
print("[2] 进程列表:\n%s" % o, flush=True)
pids = []
for line in o.splitlines():
    parts = line.strip().split(None, 1)
    if not parts or not parts[0].isdigit():
        continue
    pid, rest = parts[0], (parts[1] if len(parts) > 1 else "")
    low = rest.lower()
    if "pgrep" in low or "grep" in low or "bash -c" in low or "fix_grip" in low:
        continue
    pids.append(pid)
print("[2] 待杀 PID: %s" % pids, flush=True)
if pids:
    o, e = run("kill -9 %s 2>/dev/null; echo KILLED" % " ".join(pids))
    print("    kill: %s" % o, flush=True)
    time.sleep(1)

# ---- 3) 确认 8090 空闲 ----
o, e = run("ss -ltnp 2>/dev/null | grep ':8090' || echo PORT_FREE")
print("[3] 8090 端口: %s" % o, flush=True)

# ---- 4) 启动 systemd ----
o, e = run("systemctl --user start arm_bridge.service 2>&1; echo START_ISSUED")
print("[4] start systemd: %s %s" % (o, e[:80]), flush=True)
time.sleep(3)
o, e = run("systemctl --user is-active arm_bridge.service")
print("    is-active: %s" % o, flush=True)
o, e = run("systemctl --user show arm_bridge.service -p ActiveState -p SubState -p NRestarts 2>/dev/null")
print("    %s" % o.replace("\n", " "), flush=True)

# ---- 5) 验证 controller ----
o, e = run("curl -s --max-time 5 http://127.0.0.1:8090/api/arm/state")
st = {}
try:
    st = json.loads(o)
    print("[5] controller=%s pyserial=%s port=%s last_error=%s" % (
        st.get("controller"), st.get("pyserial"),
        (st.get("port") or "")[:46], st.get("last_error")), flush=True)
except Exception:
    print("[5] state 解析失败: %s" % o[:200], flush=True)

# ---- 6) 实测 grip set 2.48 ----
if st.get("controller") == "online":
    run("curl -s --max-time 3 -X POST http://127.0.0.1:8090/api/arm/arm "
        "-H 'Content-Type: application/json' -d '{}' > /dev/null 2>&1; echo ARMED")
    time.sleep(0.5)
    o, e = run("curl -s --max-time 4 -X POST http://127.0.0.1:8090/api/arm/grip "
               "-H 'Content-Type: application/json' -d '{\\\"action\\\":\\\"set\\\",\\\"value\\\":2.48}'")
    print("[6] grip set 2.48 返回: %s" % o[:200], flush=True)
    time.sleep(0.7)
    o2, _ = run("curl -s --max-time 4 http://127.0.0.1:8090/api/arm/state")
    try:
        pos = json.loads(o2).get("pos") or {}
        print("    回读 grip = %s (目标 2.48)" % pos.get("grip"), flush=True)
    except Exception:
        print("    回读解析失败: %s" % o2[:150], flush=True)
else:
    print("[6] 跳过：controller 不在线", flush=True)

try: cli.close()
except Exception: pass
print("\n[完成]", flush=True)
