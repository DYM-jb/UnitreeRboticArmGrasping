# -*- coding: utf-8 -*-
"""读取 GO2 实时状态字段结构，确认加装机械臂后可用于安全监控的判据。

机器狗全程零运动：只连接、只订阅、不发任何运动指令。
"""
import json
import time

from go2_link import Go2Link

link = Go2Link()
print("[*] 连接 ...", flush=True)
ok = link.connect(retries=2, timeout=20)
print("[%s] 连接 %s" % ("ok" if ok else "FAIL", ok), flush=True)
if not ok:
    raise SystemExit(1)

time.sleep(2.0)   # 等两路状态都到

print("\n===== sportmodestate（运动状态）=====", flush=True)
print("顶层键:", list(link.state.keys()), flush=True)
imu = link.state.get("imu_state") or {}
print("  imu_state.rpy        =", imu.get("rpy"), flush=True)
print("  imu_state.quaternion =", imu.get("quaternion"), flush=True)
print("  body_height          =", link.state.get("body_height"), flush=True)
print("  foot_force           =", link.state.get("foot_force"), flush=True)
print("  position             =", link.state.get("position"), flush=True)
print("  velocity             =", link.state.get("velocity"), flush=True)
print("  mode / gait_type     =", link.state.get("mode"),
      "/", link.state.get("gait_type"), flush=True)

print("\n===== lowstate（硬件状态）=====", flush=True)
print("顶层键:", list(link.low.keys()), flush=True)
bms = link.low.get("bms_state") or {}
print("  bms_state.soc        =", bms.get("soc"), flush=True)
print("  bms_state.current    =", bms.get("current"), flush=True)
print("  power_v              =", link.low.get("power_v"), flush=True)
print("  foot_force           =", link.low.get("foot_force"), flush=True)
ms = link.low.get("motor_state") or []
if ms:
    temps = [m.get("temperature") for m in ms if m.get("temperature")]
    print("  电机数量 / 温度范围   =", len(ms),
          "/", (min(temps), max(temps)) if temps else None, flush=True)

print("\n===== 能否算整机负载（判据验证）=====", flush=True)
print("  IMU 加速度可用于推算支撑力，但只有方向不含合力大小；", flush=True)
print("  足端力 foot_force 只在特定版本/固件有效，当前值 =",
      link.low.get("foot_force"), flush=True)
print("  结论：无法直接读整机重量，加装后需用「站立电流 + 姿态角」做间接监控。",
      flush=True)

link.close()
print("\n[*] 已断开（全程未发运动指令）", flush=True)
