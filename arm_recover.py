# -*- coding: utf-8 -*-
"""恢复被树莓派重启弄丢的 arm_bridge 服务，并加固：开机自启 + 放宽端口探测。

纯软件、可逆、幂等：只动 ~/go2_arm/ 下自己的文件与【用户级】crontab。
不碰厂商 zulin/ 目录、不碰系统服务/网络/防火墙、不改任何运动逻辑、
不发任何运动指令、不上扭矩、不点动、不回中位，机械臂全程零动作。

撤销自启： crontab -l | grep -v arm_bridge_boot.sh | crontab -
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
REMOTE = "/home/unitree/go2_arm"


def line(ch="=", n=72):
    print(ch * n)


def run(cli, cmd, timeout=30):
    _, out, err = cli.exec_command(
        "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=timeout)
    return (out.read().decode("utf-8", "replace").strip(),
            err.read().decode("utf-8", "replace").strip())


def spawn(cli, cmd):
    """fire-and-forget：独立 channel 发命令后立即关，不 read，避免后台进程持有 channel 阻塞。"""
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
print("恢复 arm_bridge + 加固（开机自启 / 端口探测）· %s@%s" % (USER, HOST))
line()

cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    cli.connect(HOST, username=USER, password=PASS, timeout=12,
                look_for_keys=False, allow_agent=False,
                banner_timeout=12, auth_timeout=12)
    print("[ OK ] SSH 登录成功\n")
except Exception as ex:
    print("[FAIL] 登录失败：%s: %s" % (type(ex).__name__, ex))
    sys.exit(2)

# ---- 1) 现状只读快照 ----
print("[ 1 ] 恢复前现状（只读）")
o, _ = run(cli,
           "ps -eo pid,args | grep '[a]rm_bridge.py' || echo '  服务进程: 无'; "
           "echo '  --- 8090 ---'; ss -ltnp 2>/dev/null | grep 8090 || echo '  8090 未监听'; "
           "echo '  --- cron 服务 ---'; systemctl is-active cron 2>/dev/null || echo '  cron 未启用'; "
           "echo '  --- 现有自启条目 ---'; crontab -l 2>/dev/null | grep -i arm_bridge || echo '  无'")
for l in o.splitlines():
    print("  " + l)

sftp = cli.open_sftp()

# ---- 2) 放宽端口探测：auto_detect=true（保留其余所有字段） ----
cfg_path = REMOTE + "/arm_bridge_config.json"
with sftp.open(cfg_path) as f:
    cfg = json.loads(f.read().decode("utf-8"))
old = cfg.get("auto_detect")
cfg["auto_detect"] = True                 # 控制器若漂移成 ttyUSB2/ttyACM0 也能被自动认出
with sftp.open(cfg_path, "w") as f:
    f.write(json.dumps(cfg, ensure_ascii=False, indent=2))
print("\n[ 2 ] 端口探测已放宽：auto_detect %s -> True" % old)
print("      （仍排除已知 UWB 口 ttyUSB0；T:105 只读查询，绝不触发运动）")

# ---- 3) 写开机启动脚本（幂等，先清旧实例再起） ----
boot = (
    "#!/bin/sh\n"
    "cd %s || exit 1\n"
    "pkill -f 'python3 -u arm_bridge.py' 2>/dev/null || true\n"
    "sleep 1\n"
    "setsid nohup python3 -u arm_bridge.py > arm_bridge.log 2>&1 < /dev/null &\n" % REMOTE
)
boot_path = REMOTE + "/arm_bridge_boot.sh"
with sftp.open(boot_path, "w") as f:
    f.write(boot)
sftp.chmod(boot_path, 0o755)
print("\n[ 3 ] 已写入开机启动脚本 %s (0755)" % boot_path)

# ---- 4) 注册用户级 @reboot（幂等去重） ----
o, e = run(cli,
           "( crontab -l 2>/dev/null | grep -v 'arm_bridge_boot.sh'; "
           "  echo '@reboot %s' ) | crontab - && echo REGISTERED" % boot_path)
print("\n[ 4 ] 开机自启注册：%s %s" % (o.strip(), ("[stderr]" + e.strip()) if e.strip() else ""))
o, _ = run(cli, "crontab -l 2>/dev/null | grep -i arm_bridge || echo '(无)'")
print("      当前自启条目：%s" % o.strip())

# ---- 5) 立即恢复服务 ----
spawn(cli, "cd %s && setsid nohup python3 -u arm_bridge.py "
           "> arm_bridge.log 2>&1 < /dev/null &" % REMOTE)
print("\n[ 5 ] 已发出后台启动命令（setsid + nohup）")
time.sleep(2.5)

# ---- 6) 验证 ----
print("\n[ 6 ] 验证服务与端口")
o, _ = run(cli, "ps -eo pid,etime,args | grep '[a]rm_bridge.py' || echo '(无进程)'; "
                "echo '---'; ss -ltnp 2>/dev/null | grep 8090 || echo '(8090 未监听)'; "
                "echo '--- log ---'; tail -8 %s/arm_bridge.log" % REMOTE)
for l in o.splitlines():
    print("  " + l)

print("\n[ 7 ] 树莓派本地 HTTP 自测（GET，只读）")
o, _ = run(cli, "curl -s --max-time 3 http://127.0.0.1:8090/api/arm/state")
try:
    st = json.loads(o)
    for k in ("controller", "armed", "port_config", "baud", "proto", "last_error"):
        if k in st:
            print("      %-12s = %s" % (k, st.get(k)))
except Exception:
    print("      (无法解析) " + o[:200])

sftp.close()
cli.close()
line()
print("完成：服务已恢复 + 开机自启 + 端口探测放宽。厂商程序/系统配置未动，机械臂零动作。")
print("撤销自启： crontab -l | grep -v arm_bridge_boot.sh | crontab -")
line()
