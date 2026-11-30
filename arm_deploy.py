# -*- coding: utf-8 -*-
"""树莓派一键「只读体检」部署脚本（本轮绝不让机械臂动作）。

阶段：
  A 系统信息只读采集
  B 依赖检查（缺 pyserial 才装）
  C 上传程序文件到 ~/go2_arm/
  D 运行 arm_probe.py 只读体检（不带 --jog）
  E 下载体检报告到本地

安全约束：
  - 不执行 arm_server.py
  - 不执行 arm_probe.py --jog
  - 不写任何舵机寄存器（体检内部只读 Present_* / Torque_Enable 状态）
  - 不修改树莓派网络、系统服务、GO2 控制台
"""
import os
import sys
import json
import re
import time

import paramiko

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HOST = os.environ.get("RPI_HOST", "192.168.20.192")
USER = os.environ.get("RPI_USER", "pi")
PASS = os.environ.get("RPI_PASS", "")
REMOTE_DIR = "go2_arm"
LOCAL_DIR = os.path.dirname(os.path.abspath(__file__))
FILES = [
    "arm_bus.py", "arm_probe.py", "arm_server.py",
    "arm_config.json", "arm_selftest.py",
]

if not PASS:
    print("[FAIL] 未设置 RPI_PASS 环境变量")
    sys.exit(2)


def hr(t):
    print("\n" + "=" * 68)
    print(t)
    print("=" * 68)


def run(cli, cmd, timeout=40, env_prefix="export LANG=C.UTF-8 LC_ALL=C.UTF-8; "):
    """执行远端命令，返回 (rc, out, err)。"""
    full = env_prefix + cmd
    try:
        stdin, stdout, stderr = cli.exec_command(full, timeout=timeout)
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        rc = stdout.channel.recv_exit_status()
        return rc, out.strip(), err.strip()
    except Exception as e:
        return -1, "", "%s: %s" % (type(e).__name__, e)


def show(label, rc, out, err, maxlines=40):
    print("\n--- %s  (rc=%d) ---" % (label, rc))
    lines = [l for l in out.splitlines() if l.strip()]
    for l in lines[:maxlines]:
        print("  " + l)
    if len(lines) > maxlines:
        print("  ... 共 %d 行，已截断" % len(lines))
    if err.strip():
        print("  [stderr] " + err.strip().replace("\n", "\n  [stderr] ")[:800])
    return out


def main():
    hr("SSH 连接 %s@%s" % (USER, HOST))
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        cli.connect(HOST, username=USER, password=PASS, timeout=12,
                    look_for_keys=False, allow_agent=False,
                    banner_timeout=12, auth_timeout=12)
    except Exception as e:
        print("[FAIL] SSH 登录失败：%s: %s" % (type(e).__name__, e))
        sys.exit(1)
    print("[ OK ] 登录成功")

    # ---------------- A 系统信息（只读） ----------------
    hr("阶段 A：系统信息只读采集")
    probes = [
        ("主机名/内核", "hostname; uname -a"),
        ("系统版本", "cat /etc/os-release | head -4"),
        ("Python", "python3 --version; which python3"),
        ("pyserial", "python3 -c \"import serial; print('pyserial', serial.VERSION, serial.__file__)\" 2>&1"),
        ("串口设备", "ls -l /dev/ttyUSB* /dev/ttyACM* /dev/ttyAMA* /dev/ttyS* /dev/serial* 2>/dev/null || echo '(无 /dev/tty* 串口节点)'"),
        ("USB 设备", "lsusb 2>/dev/null | head -20 || echo '(无 lsusb)'"),
        ("用户组/串口权限", "id; echo '--- udev 规则 ---'; ls /etc/udev/rules.d/ 2>/dev/null | head -10"),
        ("IP 地址", "ip -4 -brief addr 2>/dev/null || ip -4 addr"),
        ("磁盘", "df -h / | tail -1"),
        ("已有 arm 程序", "ls -la ~/arm_*.py ~/go2_arm/ 2>/dev/null || echo '(home 下无 arm 程序)'"),
        ("占用端口", "ss -ltnp 2>/dev/null | head -15"),
    ]
    info = {}
    for label, cmd in probes:
        rc, out, err = run(cli, cmd)
        info[label] = out
        show(label, rc, out, err)

    serial_ok = "pyserial" in info.get("pyserial", "") and "Error" not in info.get("pyserial", "")
    has_tty = "ttyUSB" in info.get("串口设备", "") or "ttyACM" in info.get("串口设备", "") \
              or "ttyAMA" in info.get("串口设备", "") or "serial0" in info.get("串口设备", "")

    # ---------------- B 依赖 ----------------
    hr("阶段 B：pyserial 依赖")
    if serial_ok:
        print("[ OK ] 已安装 pyserial，无需操作")
    else:
        print("[ .. ] 未检测到 pyserial，尝试安装（--user --break-system-packages）")
        rc, out, err = run(cli,
            "python3 -m pip install --user --break-system-packages pyserial 2>&1 "
            "|| python3 -m pip install --user pyserial 2>&1 "
            "|| sudo -S apt-get install -y python3-serial 2>&1", timeout=120)
        show("安装输出", rc, out, err, maxlines=25)
        rc2, out2, err2 = run(cli,
            "python3 -c \"import serial; print('pyserial', serial.VERSION)\" 2>&1")
        show("安装后验证", rc2, out2, err2)
        serial_ok = out2.startswith("pyserial")

    if not serial_ok:
        print("\n[FAIL] pyserial 不可用，无法进行总线体检。中止，不上传、不体检。")
        cli.close()
        sys.exit(1)

    # ---------------- C 上传 ----------------
    hr("阶段 C：上传程序文件到 ~/go2_arm/")
    run(cli, "mkdir -p ~/%s" % REMOTE_DIR)
    sftp = cli.open_sftp()
    for f in FILES:
        lp = os.path.join(LOCAL_DIR, f)
        if not os.path.exists(lp):
            print("  [SKIP] %s 本地不存在" % f)
            continue
        rp = "%s/%s" % (REMOTE_DIR, f)
        sftp.put(lp, rp)
        st = sftp.stat(rp)
        print("  [ OK ] %-22s %6d bytes" % (f, st.st_size))
    sftp.close()

    # ---------------- D 只读体检 ----------------
    hr("阶段 D：arm_probe.py 只读体检（不带 --jog，机械臂不会动）")
    rc, out, err = run(cli,
        "cd ~/%s && python3 arm_probe.py --json arm_probe_report.json 2>&1" % REMOTE_DIR,
        timeout=180)
    show("体检输出", rc, out, err, maxlines=80)
    print("\n体检退出码 rc=%d（0=全部正常, 1=发现问题, 2=无串口）" % rc)

    # 若默认扫不到，且存在可能的 UART 串口，再用指定端口重试一次
    if rc in (1, 2) and has_tty:
        # 精确匹配真实串口节点，避免把 "ls -l" 输出里的 "/dev/serial:" 目录名、
        # "无节点" 提示里的字面 "/dev/tty*" 通配符当成端口传给 --port
        cand = re.findall(
            r"/dev/(?:ttyUSB\d+|ttyACM\d+|ttyAMA\d+|serial0|ttyS\d+)\b",
            info.get("串口设备", ""))
        # 去重并优先 USB / serial0
        cand = sorted(set(cand), key=lambda x: (("ttyUSB" not in x and "ttyACM" not in x), x))
        print("\n[ .. ] 默认扫描未成功，尝试候选串口：%s" % (cand or "无"))
        for p in cand[:4]:
            print("\n  >>> 指定端口 %s 重试" % p)
            rc2, out2, err2 = run(cli,
                "cd ~/%s && python3 arm_probe.py --port %s --json arm_probe_report.json 2>&1"
                % (REMOTE_DIR, p), timeout=180)
            show("  %s 结果" % p, rc2, out2, err2, maxlines=45)
            if rc2 == 0:
                print("  [ OK ] %s 上扫到舵机" % p)
                rc = rc2
                break

    # ---------------- E 下载报告 ----------------
    hr("阶段 E：下载体检报告")
    report_local = os.path.join(LOCAL_DIR, "arm_probe_report.json")
    try:
        sftp = cli.open_sftp()
        sftp.get("%s/arm_probe_report.json" % REMOTE_DIR, report_local)
        sftp.close()
        with open(report_local, encoding="utf-8") as f:
            data = json.load(f)
        print("[ OK ] 报告已下载：%s" % report_local)
        print("\n  时间  : %s" % data.get("time"))
        print("  端口  : %s @ %d bps" % (data.get("port"), data.get("baud")))
        print("  舵机数: %d" % len(data.get("servos", [])))
        print("\n  ID   位置    角度°    负载%   电压V  温度°C 扭矩 状态")
        for s in data.get("servos", []):
            if s.get("ok"):
                print("  %-4d  %-7d %-8.2f %-7.1f %-6.1f %-6d %-4s %s"
                      % (s["id"], s["pos"], s["deg"], s["load_pct"],
                         s["voltage"], s["temp"],
                         "开" if s["torque"] else "关",
                         "、".join(s.get("errors", []))))
            else:
                print("  %-4d  读不到" % s["id"])
        print("\n  问题  : %s" % (data.get("issues") or "无"))
        print("  备注  : %s" % (data.get("notes") or "无"))
    except Exception as e:
        print("[WARN] 报告下载/解析失败：%s: %s" % (type(e).__name__, e))

    cli.close()
    hr("完成：本轮未启动服务、未上扭矩、未点动、未修改 GO2 控制台")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断")
        sys.exit(130)
