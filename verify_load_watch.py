# -*- coding: utf-8 -*-
"""验证 load_watch：加装机械臂后要用的负载/姿态监控接口。

机器狗全程零运动（只连接、只读状态）。
验证内容：
  1. 能否正确读出姿态角、足端力、机身高度、电机温度
  2. 正常状态判定是否 ok=True
  3. 人为收紧阈值时能否正确报警（证明判据真的生效，不是永远 True）
"""
import time

from go2_link import Go2Link

link = Go2Link()
print("[*] 连接 ...", flush=True)
ok = link.connect(retries=2, timeout=20)
print("[%s] 连接" % ("ok" if ok else "FAIL"), flush=True)
if not ok:
    raise SystemExit(1)

time.sleep(2.0)

print("\n===== 1. status() 新增字段 =====", flush=True)
s = link.status()
for k in ("rpy", "body_height", "foot_force", "power_v", "current", "motors"):
    print("  %-12s %s" % (k, s.get(k)), flush=True)

print("\n===== 2. load_watch() 正常判定 =====", flush=True)
w = link.load_watch()
for k, v in w.items():
    print("  %-16s %s" % (k, v), flush=True)

print("\n===== 3. 阈值收紧，验证报警真的会触发 =====", flush=True)
# 把限位收到极小，任何微小角度都应触发
w2 = link.load_watch(roll_limit=0.01, pitch_limit=0.01)
print("  ok        =", w2.get("ok"), flush=True)
print("  problems  =", w2.get("problems"), flush=True)
print("  reason    =", w2.get("reason"), flush=True)

triggered = w2.get("ok") is False and w2.get("problems")
print("\n===== 结论 =====", flush=True)
print("  正常状态 ok=%s（期望 True）" % w.get("ok"), flush=True)
print("  收紧后 ok=%s（期望 False）" % w2.get("ok"), flush=True)
print("  判据%s生效" % ("已" if triggered else "未"), flush=True)

link.close()
print("\n[*] 已断开（全程未发运动指令）", flush=True)
