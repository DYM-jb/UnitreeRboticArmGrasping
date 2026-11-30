# -*- coding: utf-8 -*-
"""ST3215 机械臂体检：自动找串口 / 波特率 / 舵机 ID，先只读不动作。

用法（树莓派或 Windows 都一样）：
    python3 arm_probe.py                  # 自动扫所有串口
    python3 arm_probe.py --port /dev/ttyUSB0
    python3 arm_probe.py --port COM3 --baud 1000000
    python3 arm_probe.py --jog            # 加做点动测试（需确认，会动）
    python3 arm_probe.py --jog --yes      # 点动不再询问
    python3 arm_probe.py --json report.json

默认全程只读，不会让任何关节动，可以放心先跑这一遍。
"""
import argparse
import json
import sys
import time

from arm_bus import (
    StsBus, list_serial_ports, scan_bus,
    REG_TORQUE_ENABLE, POS_MAX,
)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

OK = "[ OK ]"
WARN = "[ !! ]"
BAD = "[FAIL]"


def hr(ch="=", n=64):
    return ch * n


def collect(port, baud, ids, bus):
    rows = []
    for sid in ids:
        st = bus.read_status(sid)
        if st is None:
            rows.append({"id": sid, "ok": False})
            continue
        st["ok"] = True
        st["status_byte"] = bus.read_status_byte(sid)
        st["errors"] = StsBus.decode_status_byte(st["status_byte"])
        tq = bus.read(pid := sid, REG_TORQUE_ENABLE, 1)
        st["torque"] = None if tq is None else tq[0] & 0x01
        rows.append(st)
    return rows


def diagnose(rows, baud):
    """返回 (issues, notes)，issues 为需要处理的问题。"""
    issues, notes = [], []
    good = [r for r in rows if r.get("ok")]
    if not good:
        issues.append("所有舵机都读不到状态，总线或供电有问题")
        return issues, notes

    volts = [r["voltage"] for r in good if r["voltage"] > 0]
    temps = [r["temp"] for r in good if r["temp"] > 0]

    if volts:
        vmin, vmax = min(volts), max(volts)
        if vmax < 9.0:
            issues.append("供电偏低 %.1fV（ST3215 需 9~12.6V），检查电池电量或线损" % vmax)
        elif vmax > 13.5:
            issues.append("供电偏高 %.1fV，超过 12.6V 上限，可能烧舵机" % vmax)
        elif vmax - vmin > 0.8:
            issues.append("各舵机电压差 %.1fV，总线线径偏细或接触不良" % (vmax - vmin))
        else:
            notes.append("%s 供电 %.1fV，在 3S 锂电正常区间" % (OK, vmax))

    if temps:
        tmax = max(temps)
        if tmax >= 70:
            issues.append("舵机温度 %.0f°C 过高，先断电散热再测" % tmax)
        elif tmax >= 60:
            notes.append("%s 最高温度 %.0f°C，偏高但可运行" % (WARN, tmax))
        else:
            notes.append("%s 温度 %d~%d°C，正常" % (OK, min(temps), tmax))

    bad_status = [r for r in good if r["status_byte"]]
    if bad_status:
        for r in bad_status:
            issues.append("ID %d 状态异常：%s" % (r["id"], "、".join(r["errors"])))
    else:
        notes.append("%s 全部舵机状态字节为 0" % OK)

    loose = [r for r in good if r["torque"] == 0]
    if loose:
        notes.append("%s ID %s 扭矩是关的（可手动掰动），属上电默认状态"
                     % (WARN, ",".join(str(r["id"]) for r in loose)))

    hot_load = [r for r in good if abs(r["load"]) > 100]
    if hot_load:
        notes.append("%s 静止时负载偏高：%s（可能卡滞或预紧过大）"
                     % (WARN, "、".join("ID%d %.0f%%" % (r["id"], r["load_pct"])
                                        for r in hot_load)))

    if baud != 1000000:
        notes.append("%s 波特率是 %d，不是默认 1Mbps，写配置时要注意一致" % (WARN, baud))

    return issues, notes


def print_table(rows):
    print()
    print("%-4s %-8s %-9s %-8s %-8s %-8s %-6s %s"
          % ("ID", "位置", "角度°", "负载%", "电压V", "温度°C", "扭矩", "状态"))
    print(hr("-", 78))
    for r in rows:
        if not r.get("ok"):
            print("%-4d %-8s %-9s %-8s %-8s %-8s %-6s %s"
                  % (r["id"], "--", "--", "--", "--", "--", "--", "读不到"))
            continue
        print("%-4d %-8d %-9.2f %-8.1f %-8.1f %-8d %-6s %s"
              % (r["id"], r["pos"], r["deg"], r["load_pct"], r["voltage"],
                 r["temp"], "开" if r["torque"] else "关",
                 "、".join(r["errors"])))


def jog_test(bus, rows, amp_step=34, dwell=0.55):
    """每个舵机在当前位置 ±amp_step(≈3°) 来回一次，看是否真的会动。

    amp_step=34 步 ≈ 3.0°。动作很小，但足以判断通信/扭矩/卡滞。
    """
    print("\n" + hr())
    print("点动测试：每个舵机在当前位置 ±3° 往返，观察位置是否变化")
    print(hr())
    results = []
    for r in rows:
        if not r.get("ok"):
            results.append({"id": r["id"], "moved": None, "note": "读不到"})
            continue
        sid = r["id"]
        if not r["torque"]:
            bus.enable(sid, safe=True)
            time.sleep(0.05)
        st0 = bus.read_status(sid)
        if st0 is None:
            results.append({"id": sid, "moved": None, "note": "读不到位置"})
            continue
        p0 = st0["pos"]
        a = max(0, min(POS_MAX, p0 + amp_step))
        b = max(0, min(POS_MAX, p0 - amp_step))
        bus.move(sid, a, time_ms=int(dwell * 1000))
        time.sleep(dwell)
        st1 = bus.read_status(sid)
        bus.move(sid, b, time_ms=int(dwell * 1000))
        time.sleep(dwell)
        st2 = bus.read_status(sid)
        bus.move(sid, p0, time_ms=int(dwell * 1000))
        time.sleep(dwell)

        if st1 is None or st2 is None:
            results.append({"id": sid, "moved": None, "note": "回读失败"})
            continue
        d1 = abs(st1["pos"] - p0)
        d2 = abs(st2["pos"] - p0)
        moved = d1 > 5 or d2 > 5
        peak_load = max(abs(st1["load"]), abs(st2["load"]))
        note = ""
        if not moved:
            note = "位置几乎没变：可能卡死、扭矩没上、或该关节被结构限位"
        elif peak_load > 600:
            note = "能动但负载峰值 %.0f%%，偏重" % (peak_load / 10.0)
        else:
            note = "能动，峰值负载 %.0f%%" % (peak_load / 10.0)
        results.append({"id": sid, "moved": moved, "delta": [d1, d2],
                        "peak_load_pct": round(peak_load / 10.0, 1), "note": note})
        print("  ID %-2d  位移 %3d/%3d 步  %s  %s"
              % (sid, d1, d2, "✅" if moved else "❌", note))
    return results


def main():
    ap = argparse.ArgumentParser(description="ST3215 机械臂体检（默认只读）")
    ap.add_argument("--port", help="串口，如 /dev/ttyUSB0 或 COM3；不填自动扫")
    ap.add_argument("--baud", type=int, help="波特率，不填自动试")
    ap.add_argument("--ids", type=int, nargs="*", help="指定 ID 列表，默认扫 1~20")
    ap.add_argument("--jog", action="store_true", help="加做点动测试（会让关节动）")
    ap.add_argument("--yes", action="store_true", help="点动不再二次确认")
    ap.add_argument("--json", help="把结果写到 JSON 文件")
    args = ap.parse_args()

    print(hr())
    print("ST3215 机械臂体检　%s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    print(hr())

    ports = list_serial_ports()
    print("\n可用串口 %d 个：" % len(ports))
    for p in ports:
        print("  %-14s %s" % (p["device"], p["desc"]))
    if not ports:
        print("  （没有发现串口设备）")
        print("\n排查：")
        print("  1. USB 转总线舵机板是否插好，指示灯是否亮")
        print("  2. 树莓派上执行 ls /dev/ttyUSB* /dev/ttyACM* 看有没有设备")
        print("  3. Windows 先装 CH340/CP210x 驱动，设备管理器里看 COM 号")
        print("  4. 如果用的是树莓派 GPIO 单线半双工，需要额外的方向控制，"
              "建议改用 USB 转接板")
        return 2

    targets = [args.port] if args.port else [p["device"] for p in ports]

    baudrates = ([args.baud] if args.baud
                 else [1000000, 500000, 250000, 115200, 57600])
    id_max = 20
    if args.ids:
        id_max = max(args.ids)

    chosen = None
    for port in targets:
        print("\n扫描 %s ..." % port)
        baud, bus, found = scan_bus(port, baudrates=baudrates, id_max=id_max)
        if bus is not None and found:
            chosen = (port, baud, bus, found)
            break

    if chosen is None:
        print("\n" + hr())
        print("%s 所有串口都没扫到舵机" % BAD)
        print(hr())
        print("排查顺序：")
        print("  1. 舵机是否供电：测总线电源端电压，应在 11~12.6V")
        print("  2. 总线接线：TX/RX 是否交叉、地线是否共地")
        print("  3. 波特率：Waveshare 出厂多为 1000000，但也可能被改过")
        print("  4. ID：可能不在 1~20 范围内，用 --ids 扩大范围")
        print("  5. 半双工方向：部分转接板需要 RTS 控制收发切换")
        return 1

    port, baud, bus, found = chosen
    if args.ids:
        found = [i for i in args.ids if i in found]
    print("\n使用 %s @ %d bps，ID: %s" % (port, baud, found))

    rows = collect(port, baud, found, bus)
    print_table(rows)
    issues, notes = diagnose(rows, baud)

    print("\n" + hr("-"))
    print("诊断")
    print(hr("-"))
    for n in notes:
        print("  " + n)
    for m in issues:
        print("  %s %s" % (BAD, m))

    jog_results = None
    if args.jog:
        if not args.yes:
            print("\n即将做点动测试：每个关节会在当前位置 ±3° 往返一次。")
            print("请确认：机械臂周围没有障碍物、没有人手在关节附近、机身固定不会倒。")
            ans = input("确认执行请输入 yes：").strip().lower()
            if ans != "yes":
                print("已跳过点动测试。")
                args.jog = False
        if args.jog:
            jog_results = jog_test(bus, rows)

    print("\n" + hr())
    if not issues:
        print("结论：总线通信正常，%d 台舵机在线，供电与温度正常。" % len(rows))
        if jog_results:
            stuck = [r["id"] for r in jog_results if r.get("moved") is False]
            if stuck:
                print("　　　但 ID %s 点动时位置不动，需要单独排查。" % stuck)
            else:
                print("　　　点动测试全部通过，可以进入控制程序 arm_server.py。")
        else:
            print("　　　下一步：加 --jog 做点动测试，确认每个关节真的能动。")
    else:
        print("结论：发现 %d 个问题，先按上面的提示处理。" % len(issues))
    print(hr())

    if args.json:
        payload = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "port": port, "baud": baud,
            "servos": rows, "issues": issues, "notes": notes,
            "jog": jog_results,
            "stats": bus.stats,
        }
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print("报告已写入 %s" % args.json)

    bus.close()
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
