# -*- coding: utf-8 -*-
"""树莓派串口/舵机不上线 —— 深度只读诊断。

严格约束：
  - 不向任何串口写数据（被动 cat 只读取）
  - 不发 PING，不发 Goal Position，不上扭矩，机械臂不会动
  - 不停止/启动任何服务，不改任何配置
"""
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

if not PASS:
    print("[FAIL] 未设置 RPI_PASS")
    sys.exit(2)


def line(ch="=", n=70):
    print("\n" + ch * n)
    print(ch * n)


PROBES = [
    ("进程（按 CPU）",
     "ps -eo pid,user,pcpu,pmem,comm,args --sort=-pcpu --no-headers | head -22"),
    ("运行中的服务",
     "systemctl list-units --type=service --state=running --no-pager --no-legend 2>/dev/null | head -40"),
    ("串口是否被占用（决定性）",
     "echo '-- lsof --'; (command -v lsof >/dev/null && lsof /dev/ttyUSB0 /dev/ttyAMA10 /dev/serial0 2>&1 || echo 'lsof 未安装'); "
     "echo '-- fuser --'; (command -v fuser >/dev/null && fuser -v /dev/ttyUSB0 /dev/ttyAMA10 /dev/serial0 2>&1 || echo 'fuser 未安装'); "
     "echo '-- /proc 里打开 tty 的进程 --'; "
     "for p in /proc/[0-9]*/fd/*; do t=$(readlink \"$p\" 2>/dev/null); case \"$t\" in /dev/ttyUSB*|/dev/ttyAMA*|/dev/serial0) echo \"$p -> $t\";; esac; done | head -20"),
    ("CH340 / USB 串口设备详情",
     "echo '-- by-id --'; ls -l /dev/serial/by-id/ /dev/serial/by-path/ 2>/dev/null; "
     "echo '-- udevadm --'; udevadm info -n /dev/ttyUSB0 2>/dev/null | grep -iE 'ID_VENDOR|ID_MODEL|ID_SERIAL|ID_PATH|DEVLINKS|DRIVER' | head -20; "
     "echo '-- stty 当前参数 --'; stty -F /dev/ttyUSB0 -a 2>&1 | head -4"),
    ("内核日志（USB 枚举 / 欠压）",
     "(sudo -n dmesg 2>/dev/null || dmesg 2>/dev/null || echo 'dmesg 受权限限制') | "
     "grep -iE 'ch34|1a86|usb 1-1|ttyUSB|ttyAMA|under.voltage|brown|over.current' | tail -35"),
    ("UART / 扩展板配置",
     "for f in /boot/firmware/config.txt /boot/config.txt; do if [ -f \"$f\" ]; then echo \"-- $f --\"; "
     "grep -inE 'enable_uart|dtoverlay|uart_2|uart0|dtparam' \"$f\" | grep -v '^.*#' | head -25; fi; done; "
     "echo '-- 已加载 dtoverlay --'; (sudo -n dtoverlay -l 2>/dev/null || echo '需权限')"),
    ("厂商程序 / 服务线索",
     "echo '-- /opt /home/unitree --'; ls -la /opt /home/unitree 2>/dev/null | head -45; "
     "echo '-- 关键字文件 --'; find /opt /usr/local /home/unitree -maxdepth 3 "
     "\\( -iname '*servo*' -o -iname '*arm*' -o -iname '*robot*' -o -iname '*st3215*' \\) 2>/dev/null | head -30; "
     "echo '-- systemd 自定义单元 --'; ls /etc/systemd/system/*.service /lib/systemd/system/*servo* 2>/dev/null | head -20"),
    ("Redis 6379 / 33211 是什么",
     "ps -eo pid,user,args | grep -iE 'redis|33211|arm|servo' | grep -v grep | head -15; "
     "echo '-- 监听 --'; ss -ltnp 2>/dev/null | grep -E ':(6379|33211|631|22)\\b'"),
    ("供电线索（PMIC / I2C 电源监控）",
     "echo '-- 核心电压 --'; (vcgencmd measure_volts 2>/dev/null || echo 'vcgencmd 不可用'); "
     "echo '-- 节流状态 --'; (vcgencmd get_throttled 2>/dev/null || echo 'n/a'); "
     "echo '-- I2C 总线设备（只读扫描）--'; (i2cdetect -y 1 2>/dev/null | head -20 || echo 'i2cdetect 不可用'); "
     "echo '-- PMIC ADC --'; (sudo -n vcgencmd pmic_read_adc 2>/dev/null | head -12 || echo '需权限/不支持')"),
    ("被动监听串口 2 秒（不发送任何字节）",
     "echo '-- /dev/ttyUSB0 --'; timeout 2 cat /dev/ttyUSB0 2>/dev/null | od -An -tx1 | head -6; echo '(监听结束)'; "
     "echo '-- /dev/serial0 --'; timeout 2 cat /dev/serial0 2>/dev/null | od -An -tx1 | head -6; echo '(监听结束)'"),
    ("启动时间 / 负载",
     "uptime; echo '-- 开机时长 --'; systemd-analyze 2>/dev/null | head -3"),
]


def main():
    line()
    print("串口/舵机不上线 —— 深度只读诊断（不向串口写任何字节）")
    print("目标 %s@%s" % (USER, HOST))
    line()

    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        cli.connect(HOST, username=USER, password=PASS, timeout=12,
                    look_for_keys=False, allow_agent=False,
                    banner_timeout=12, auth_timeout=12)
    except Exception as e:
        print("[FAIL] SSH 登录失败：%s: %s" % (type(e).__name__, e))
        sys.exit(1)
    print("[ OK ] 登录成功\n")

    for label, cmd in PROBES:
        print("\n" + "-" * 70)
        print("### " + label)
        print("-" * 70)
        try:
            _, out, err = cli.exec_command(
                "export LANG=C.UTF-8 LC_ALL=C.UTF-8; " + cmd, timeout=25)
            o = out.read().decode("utf-8", "replace").strip()
            e = err.read().decode("utf-8", "replace").strip()
            lines = [l for l in o.splitlines() if l.strip()]
            for l in lines[:45]:
                print("  " + l)
            if not lines:
                print("  (无输出)")
            if len(lines) > 45:
                print("  ... 共 %d 行，已截断" % len(lines))
            if e:
                print("  [stderr] " + e.replace("\n", " | ")[:400])
        except Exception as ex:
            print("  [异常] %s: %s" % (type(ex).__name__, ex))

    cli.close()
    line()
    print("诊断结束：全程只读，未向串口写入、未发 PING、未上扭矩、未改配置。")
    line()


if __name__ == "__main__":
    main()
