# -*- coding: utf-8 -*-
"""肩关节改造方案对比：找出真正能落地的配置。

前面的计算揭示了一个硬约束：ST3215 额定 0.98 N·m，
而这条臂在**任何**姿态下肩关节都需要 1.7~4.8 N·m，全部超额定。
所以问题不在"姿态怎么摆"，而在"肩关节选型不匹配"。

本脚本对比 5 种改造方案，输出可落地的选择依据：
  A. 现状（ST3215 直驱）
  B. 缩短臂长至 400mm
  C. 减重至 1.8kg
  D. 肩部换 ST3025（40kg·cm）
  E. 肩部 ST3215 + 1:2 同步带减速
  F. B+C 组合
"""
import math

G = 9.81
RATED_ST3215 = 10 * 0.0980665     # 10 kg.cm
STALL_ST3215 = 30 * 0.0980665
RATED_ST3025 = 40 * 0.0980665     # 40 kg.cm 额定按同名比例估
STALL_ST3025 = 40 * 0.0980665


def section(t):
    print("\n" + "=" * 70)
    print(t)
    print("=" * 70)


def shoulder_torque(L1, L2, L3, m_upper, m_fore, m_grip, payload, theta1_deg=0):
    """肩关节最大静态扭矩（近似取水平伸展，力臂最长）"""
    a = math.radians(theta1_deg)
    d1 = (L1 / 2) * math.cos(a)
    d2 = L1 * math.cos(a) + (L2 / 2) * math.cos(a)
    d3 = L1 * math.cos(a) + L2 * math.cos(a) + (L3 / 2) * math.cos(a)
    d_p = L1 * math.cos(a) + L2 * math.cos(a) + L3 * math.cos(a)
    return (m_upper * d1 + m_fore * d2 + m_grip * d3 + payload * d_p) * G


def elbow_torque(L2, L3, m_fore, m_grip, payload, theta=0):
    a = math.radians(theta)
    d2 = (L2 / 2) * math.cos(a)
    d3 = L2 * math.cos(a) + (L3 / 2) * math.cos(a)
    d_p = L2 * math.cos(a) + L3 * math.cos(a)
    return (m_fore * d2 + m_grip * d3 + payload * d_p) * G


BASE = dict(L1=0.22, L2=0.22, L3=0.10,
            m_upper=0.75, m_fore=0.45, m_grip=0.25, payload=0.25)

CASES = [
    # name, 参数覆盖, 肩关节额定扭矩, 说明
    ("A 现状 ST3215 直驱", {} , RATED_ST3215, "当前配置"),
    ("B 臂长缩到 400mm", dict(L1=0.165, L2=0.165, L3=0.07), RATED_ST3215,
     "力矩随力臂线性下降"),
    ("C 臂减重到 1.8kg", dict(m_upper=0.50, m_fore=0.32, m_grip=0.18), RATED_ST3215,
     "碳管减薄+底座壳减料"),
    ("D 肩改 ST3025(40kgcm)", {}, RATED_ST3025, "只换肩关节舵机"),
    ("E 肩 ST3215+1:2 减速", {}, RATED_ST3215 * 2, "同步带/行星,额定翻倍"),
    ("F B+C 组合", dict(L1=0.165, L2=0.165, L3=0.07,
                       m_upper=0.50, m_fore=0.32, m_grip=0.18),
     RATED_ST3215, "缩短+减重同时做"),
]

section("各方案肩/肘关节扭矩占用（按额定）")
print("%-24s %10s %10s %10s %10s %s" %
      ("方案", "肩N·m", "肩占额定", "肘N·m", "肘占额定", "判定"))
print("-" * 78)

rows = []
for name, ov, rated, note in CASES:
    p = dict(BASE); p.update(ov)
    ts = shoulder_torque(p["L1"], p["L2"], p["L3"],
                         p["m_upper"], p["m_fore"], p["m_grip"], p["payload"])
    te = elbow_torque(p["L2"], p["L3"], p["m_fore"], p["m_grip"], p["payload"])
    ps, pe = ts / rated * 100, te / rated * 100
    worst = max(ps, pe)
    verdict = "可用" if worst <= 70 else ("临界" if worst <= 100 else "不可用")
    rows.append((name, ts, ps, te, pe, verdict))
    print("%-24s %10.2f %9.0f%% %10.2f %9.0f%% %s" %
          (name, ts, ps, te, pe, verdict))

print()
print("判定标准：<=70% 可长期工作（留 30% 动态余量）；70~100% 临界；>100% 不可用")

section("方案取舍（由上面的计算结果驱动）")
for name, ts, ps, te, pe, verdict in rows:
    print("%-24s 肩 %.0f%% 肘 %.0f%% -> %s" % (name, ps, pe, verdict))
print()
print("说明：")
print("  质量降 30% 只能让扭矩降 30%，所以「只减重」从 489% 降到 384%，")
print("  仍然是额定数倍——不足以救回来。")
print("  臂长缩短 26%（540->400mm）让肩扭矩从 4.79 降到 3.58 N·m，")
print("  但 ST3215 额定只有 0.98 N·m，所以仍然超。")
print()
print("  根因：这条臂的肩关节用 ST3215 直驱，从选型上就不够。")
print("  ST3215 在 0.2m 力臂处额定只能举 0.50kg，")
print("  而整条臂+负载的等效力臂远超 0.2m。")
print("  这不是靠优化姿态/减重能解决的，必须改机构或换关节。")
print("  具体可行区间见 arm_design_limit.py。")

section("参考：各方案的肩扭矩绝对值")
p = dict(BASE); p.update(dict(L1=0.165, L2=0.165, L3=0.07,
                              m_upper=0.50, m_fore=0.32, m_grip=0.18))
ts = shoulder_torque(p["L1"], p["L2"], p["L3"],
                     p["m_upper"], p["m_fore"], p["m_grip"], p["payload"])
te = elbow_torque(p["L2"], p["L3"], p["m_fore"], p["m_grip"], p["payload"])
total_arm_mass = p["m_upper"] + p["m_fore"] + p["m_grip"] + 0.9
print("最优组合（缩短+减重）尚需肩 %.2f N·m / 肘 %.2f N·m" % (ts, te))
print("ST3215 额定 %.2f N·m，堵转 %.2f N·m" % (RATED_ST3215, STALL_ST3215))
print("=> 即使用缩短+减重，肩仍为额定的 %.0f%%、堵转的 %.0f%%"
      % (ts / RATED_ST3215 * 100, ts / STALL_ST3215 * 100))
print()
print("  ★ 这是整套方案最关键的一个数字：")
print("    肩需要 %.2f N·m，ST3215 堵转 %.2f N·m —— 已用掉堵转能力的 %.0f%%，"
      % (ts, STALL_ST3215, ts / STALL_ST3215 * 100))
print("    仅剩 %.0f%% 余量。" % ((1 - ts / STALL_ST3215) * 100))
print("    意思是：舵机要拼尽全力才勉强举住，一旦有加减速、")
print("    机身晃动或抓取冲击，就会瞬间堵转 -> 过流 -> 温升 -> 掉力。")
print("    这不是「能不能装」的问题，是「装了能不能稳」的问题。")
print()
print("  可行的两条路：")
print("    1) 断续作业 + 姿态限位：只在收拢/半伸展姿态取放，")
print("       单次持续 <10s，动作间隙回位散热。能演示，但不能连续跑。")
print("    2) 肩关节换型：ST3025(40kg·cm) 肩降到 %.0f%% 额定，"
      % (ts / RATED_ST3025 * 100))
print("       可连续工作，代价是改安装孔位 + 成本。")
print("    推荐先按 1) 做出来验证整套链路，再决定是否换型。")
print("机械臂总重约 %.1f kg，GO2 额外负载 %.1f kg / 额定 8kg（%.0f%%）"
      % (total_arm_mass, total_arm_mass + p["payload"],
         (total_arm_mass + p["payload"]) / 8 * 100))
