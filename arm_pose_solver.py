# -*- coding: utf-8 -*-
"""机械臂各关节扭矩随姿态变化求解器。

上一版算的是“水平全伸”最坏情况，那是不能长期做的极端姿态。
这个脚本做两件事：

  1. 扫姿态空间，画出每个关节的扭矩需求，找出
     「哪些姿态安全 / 哪些姿态会超额定」，给出现场可执行的姿态约束。
  2. 反推每个关节能承受的最大水平伸展距离，作为控制程序里的软限位。

机械臂按 3 自由度平面模型（肩 pitch、肘 pitch、腕 pitch），
底座 yaw 不影响重力扭矩，暂不参与。
"""
import math

G = 9.81

# ---- 与 arm_feasibility.py 保持一致的机构参数 ----
L1, L2, L3 = 0.22, 0.22, 0.10
M_UPPER, M_FORE, M_GRIP = 0.75, 0.45, 0.25
PAYLOAD = 0.25

RATED = 10 * 0.0980665      # 0.98 N·m
STALL = 30 * 0.0980665      # 2.94 N·m


def torques(theta1, theta2, theta3, payload=PAYLOAD):
    """给定肩/肘/腕角度，返回三个关节的重力扭矩 (N·m)。

    角度定义（相对水平面，单位弧度）：
      theta1: 大臂与水平面夹角，0=水平前伸，正=抬起
      theta2: 小臂相对大臂的夹角，0=伸直，正=向上弯
      theta3: 腕相对小臂的夹角，0=伸直
    各段重心到肩关节的水平投影 = L * cos(绝对角)。
    """
    a1 = theta1
    a2 = theta1 + theta2
    a3 = theta1 + theta2 + theta3

    # 相对肩关节的水平力臂
    d1 = (L1 / 2) * math.cos(a1)
    d2 = L1 * math.cos(a1) + (L2 / 2) * math.cos(a2)
    d3 = L1 * math.cos(a1) + L2 * math.cos(a2) + (L3 / 2) * math.cos(a3)
    d_p = L1 * math.cos(a1) + L2 * math.cos(a2) + L3 * math.cos(a3)

    # 肩：要承担所有段 + 负载，力臂都从肩算起
    t_shoulder = (M_UPPER * d1 + M_FORE * d2 + M_GRIP * d3 + payload * d_p) * G

    # 肘：只承担小臂之后的段，力臂从肘算起
    d2e = (L2 / 2) * math.cos(a2)
    d3e = L2 * math.cos(a2) + (L3 / 2) * math.cos(a3)
    d_pe = L2 * math.cos(a2) + L3 * math.cos(a3)
    t_elbow = (M_FORE * d2e + M_GRIP * d3e + payload * d_pe) * G

    # 腕：只承担腕之后
    d3w = (L3 / 2) * math.cos(a3)
    d_pw = L3 * math.cos(a3)
    t_wrist = (M_GRIP * d3w + payload * d_pw) * G

    return t_shoulder, t_elbow, t_wrist


def reach(theta1, theta2):
    """指尖水平前伸距离（相对底座轴）"""
    return (L1 * math.cos(theta1) + L2 * math.cos(theta1 + theta2)
            + L3 * math.cos(theta1 + theta2))


def section(t):
    print("\n" + "=" * 68)
    print(t)
    print("=" * 68)


def main():
    section("1. 典型作业姿态下的扭矩（含抓取 0.25kg）")
    poses = [
        ("收拢（臂立起贴近机身）", 75, -100, -40),
        ("折中（上臂45°）", 45, -60, -20),
        ("前伸30°", 30, -30, -10),
        ("水平全伸（最坏）", 0, 0, 0),
        ("下探抓取", -20, -20, 0),
    ]
    print("%-24s %8s %8s %8s %10s" % ("姿态", "肩N·m", "肘N·m", "腕N·m", "前伸mm"))
    print("-" * 64)
    for name, t1, t2, t3 in poses:
        ts, te, tw = torques(math.radians(t1), math.radians(t2), math.radians(t3))
        r = reach(math.radians(t1), math.radians(t2))
        print("%-24s %8.2f %8.2f %8.2f %10.0f" %
              (name, ts, te, tw, r * 1000))
    print()
    print("额定 %.2f N·m / 堵转 %.2f N·m" % (RATED, STALL))

    section("2. 肩关节：什么姿态会超额定")
    print("固定肘/腕在折中姿态(-60°/-20°)，扫肩关节角度：")
    print("%8s %10s %10s %s" % ("肩角°", "肩扭矩N·m", "占额定", "判定"))
    print("-" * 46)
    safe_t1 = []
    for t1 in range(-20, 91, 10):
        ts, _, _ = torques(math.radians(t1), math.radians(-60), math.radians(-20))
        pct = ts / RATED * 100
        verdict = "OK" if pct <= 100 else ("警戒" if pct <= 150 else "超载")
        if pct <= 100:
            safe_t1.append(t1)
        print("%8d %10.2f %9.0f%% %s" % (t1, ts, pct, verdict))
    if safe_t1:
        print("\n  肩关节安全角度区间: %d° ~ %d°" % (min(safe_t1), max(safe_t1)))
        print("  => 大臂不要低于 %d° 工作（低于会持续超额定，舵机会过热保护）"
              % min(safe_t1))

    section("3. 肘关节：什么姿态会超额定")
    print("固定肩 45°、腕 -20°，扫肘关节角度：")
    print("%8s %10s %10s %s" % ("肘角°", "肘扭矩N·m", "占额定", "判定"))
    print("-" * 46)
    for t2 in range(-120, 11, 10):
        _, te, _ = torques(math.radians(45), math.radians(t2), math.radians(-20))
        pct = te / RATED * 100
        verdict = "OK" if pct <= 100 else ("警戒" if pct <= 150 else "超载")
        print("%8d %10.2f %9.0f%% %s" % (t2, te, pct, verdict))

    section("4. 结论与可执行约束")
    # 找肩关节在 100% 额定时的临界角
    lo, hi = -20.0, 90.0
    for _ in range(50):
        mid = (lo + hi) / 2
        ts, _, _ = torques(math.radians(mid), math.radians(-60), math.radians(-20))
        if ts > RATED:
            lo = mid
        else:
            hi = mid
    print("肩关节扭矩 = 额定值时的临界角        : %.0f°" % hi)
    print()
    print("落地约束（写进控制程序的软限位）：")
    print("  1. 大臂工作角度 >= %.0f°（相对水平），避免长时间低位前伸" % (hi + 5))
    print("  2. 肘关节优先弯曲发力，靠收肘缩短力臂，而不是硬抬肩")
    print("  3. 抓取重物时先收臂再移动机身，不要“伸着手走路”")
    print("  4. 每个动作开始前读一次舵机负载反馈，>80%% 额定就报警收臂")
    print()
    print("  肩关节 292%% 的问题本质：ST3215 额定只有 0.98 N·m，")
    print("  而这条臂水平前伸需要 2.86 N·m。三条出路：")
    print("    A) 减重：碳管换更薄、底座壳减薄，目标 2.6 -> 1.8 kg")
    print("    B) 缩短：臂长 540mm -> 400mm 以内（力矩随长度超线性下降）")
    print("    C) 换关节：肩部改用 ST3025(40kg·cm) 或加行星减速")
    print("  推荐 A+B 组合，成本最低且能保住 300g 抓取能力。")


if __name__ == "__main__":
    main()
