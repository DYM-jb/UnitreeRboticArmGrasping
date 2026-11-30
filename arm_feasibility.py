# -*- coding: utf-8 -*-
"""GO2 + 研学机械臂 加装可行性量化计算。

用真实参数算清楚三件事，避免凭感觉决策：
  1. 静稳裕度 —— 机械臂伸出后重心是否还在支撑多边形内、离边缘多远
  2. 舵机负载 —— 各关节实际需要的扭矩 vs ST3215 的额定/堵转扭矩
  3. 供电预算 —— 同时动 6 个舵机的峰值电流 vs 从 GO2 取电是否安全

数据来源：
  ST3215 Servo（Waveshare 官方文档）
    堵转扭矩 30kg.cm@12V / 19.5kg.cm@7.4V，额定负载 10kg.cm@12V
    堵转电流 2.7A@12V / 2.5A@7.4V，空载电流 0.18~0.2A
    重量 69g，尺寸 45.22 x 35 x 24.72 mm
  GO2（宇树官方）
    整机约 15kg（含电池），额定负载约 8kg，极限 10~12kg
    站立尺寸 70 x 31 x 40 cm，供电 28~33.6V
"""
import math

G = 9.81

# ---------------- 实测输入（按你手上这台改）----------------
# 机械臂自重：底座壳 + 3D 打印件 + 碳管 + 舵机 + 扩展板 + 树莓派 + 小屏 + 喇叭
ARM_MASS_TOTAL = 2.6      # kg，整台机械臂（含底座内所有元器件）
ARM_MASS_SERVO = 0.069    # kg，单台 ST3215

# 臂段几何（按图片比例估，碳管约 30cm 一段）
L1 = 0.22                 # 大臂长 m（底座旋转中心 -> 肘关节）
L2 = 0.22                 # 小臂长 m（肘关节 -> 腕关节）
L3 = 0.10                 # 腕到夹爪指尖 m

# 各段质量分布（含舵机、碳管、夹爪）
M_UPPER = 0.75            # kg，大臂段（含肘部舵机）
M_FORE = 0.45             # kg，小臂段（含腕部舵机）
M_GRIP = 0.25             # kg，腕+夹爪总成
PAYLOAD = 0.25            # kg，设计抓取重量（研学场景：小物件）

# GO2 参数
GO2_MASS = 15.0           # kg
GO2_WHEELBASE = 0.31      # m，机身宽度（左右支撑间距）
GO2_BODY_LEN = 0.70       # m，机身长度（前后支撑间距）
GO2_PAYLOAD_RATED = 8.0   # kg 额定
GO2_PAYLOAD_MAX = 12.0    # kg 极限
GO2_STAND_HEIGHT = 0.32   # m，站立时机身离地高度

# ST3215
SERVO_STALL_TORQUE_12V = 30 * 0.0980665   # kg.cm -> N.m  ≈ 2.94 N.m
SERVO_RATED_TORQUE_12V = 10 * 0.0980665   # ≈ 0.98 N.m
SERVO_STALL_CURRENT = 2.7                 # A
SERVO_IDLE_CURRENT = 0.18                 # A


def nm(kg_cm):
    return kg_cm * 0.0980665


def section(title):
    print("\n" + "=" * 66)
    print(title)
    print("=" * 66)


def calc_torque(mass, lever, gravity_comp=True):
    """需要的静态扭矩：质量 x 力臂 x g（考虑重力补偿时按 100% 计）"""
    return mass * G * lever


def main():
    section("1. 负载总量核算")
    arm_wo_gripper = ARM_MASS_TOTAL
    total_payload = arm_wo_gripper + PAYLOAD
    print("机械臂总重（含底座内树莓派/扩展板/屏幕/喇叭）  : %.2f kg" % arm_wo_gripper)
    print("设计抓取重量                                    : %.2f kg" % PAYLOAD)
    print("GO2 需要额外承载                                : %.2f kg" % total_payload)
    print("GO2 额定负载 / 极限负载                         : %.1f kg / %.1f kg"
          % (GO2_PAYLOAD_RATED, GO2_PAYLOAD_MAX))
    ratio = total_payload / GO2_PAYLOAD_RATED
    print("占额定负载比                                    : %.0f%%" % (ratio * 100))
    verdict = "安全" if ratio <= 0.6 else ("临界" if ratio <= 0.85 else "超限")
    print("结论                                            : %s" % verdict)

    section("2. 静稳裕度（重心是否还在支撑多边形内）")
    # 机身支撑近似为矩形：前后 ±BODY_LEN/2，左右 ±WHEELBASE/2
    half_len = GO2_BODY_LEN / 2
    half_wid = GO2_WHEELBASE / 2

    print("支撑多边形：前后 ±%.3f m，左右 ±%.3f m" % (half_len, half_wid))
    print()
    print("机械臂装在背部中心时，臂完全前伸：")
    # 各段重心相对底座旋转轴的水平距离
    d_upper = L1 / 2
    d_fore = L1 + L2 / 2
    d_grip = L1 + L2 + L3 / 2
    d_pay = L1 + L2 + L3

    arm_moment = (M_UPPER * d_upper + M_FORE * d_fore
                  + M_GRIP * d_grip + PAYLOAD * d_pay)
    print("  各段力臂: 大臂 %.3f, 小臂 %.3f, 腕夹 %.3f, 负载 %.3f m"
          % (d_upper, d_fore, d_grip, d_pay))
    print("  机械臂前伸力矩合计                          : %.2f N·m"
          % (arm_moment * G))

    # 组合重心偏移：GO2 重心在几何中心
    # 用「偏移量 = 力矩 / 总重」近似
    total_mass = GO2_MASS + total_payload
    shift = (arm_moment) / total_mass     # 已含质量，单位 m
    print("  组合重心前移                                : %.1f mm" % (shift * 1000))
    margin_front = half_len - shift
    print("  到前支撑边距离（裕度）                      : %.1f mm" % (margin_front * 1000))
    print("  静态倾覆安全系数                            : %.2f"
          % (half_len / shift if shift else 99))
    print()
    if shift < half_len * 0.5:
        print("  结论: 静态安全，可以前伸作业")
    elif shift < half_len * 0.8:
        print("  结论: 临界，前伸时建议降低机身高度/放慢动作")
    else:
        print("  结论: 危险，全伸会前翻，必须缩短臂长或加重尾部配重")

    section("3. 各关节舵机负载核算")
    joints = [
        ("底座旋转", "承受垂直压力+旋转摩擦，扭矩需求小", 0.5),
        ("肩(大臂抬升)", "举整条臂+负载，最吃力", None),
        ("肘(小臂弯折)", "举小臂+腕+负载", None),
        ("腕(夹爪俯仰)", "只举夹爪+负载", None),
    ]
    # 肩关节：大臂中点 + 小臂 + 腕 + 负载 全部挂在 L1 处
    t_shoulder = (M_UPPER * d_upper + (M_FORE + M_GRIP + PAYLOAD) * L1) * G
    # 肘关节：小臂中点 + 腕 + 负载挂在 L1 之后再算
    t_elbow = (M_FORE * (L2 / 2) + (M_GRIP + PAYLOAD) * L2) * G
    # 腕关节
    t_wrist = (M_GRIP * (L3 / 2) + PAYLOAD * L3) * G

    rows = [
        ("肩(大臂抬升)", t_shoulder),
        ("肘(小臂弯折)", t_elbow),
        ("腕(夹爪俯仰)", t_wrist),
        ("夹爪开合", 0.3),          # 开合只需克服夹持力，很小
    ]
    print("%-16s %10s %10s %10s %8s" %
          ("关节", "需求N·m", "额定N·m", "堵转N·m", "占额定"))
    print("-" * 60)
    worst = 0
    for name, t in rows:
        pct = t / SERVO_RATED_TORQUE_12V * 100
        worst = max(worst, pct)
        flag = "" if pct <= 100 else "  <-- 超额定"
        print("%-16s %10.2f %10.2f %10.2f %7.0f%%%s" %
              (name, t, SERVO_RATED_TORQUE_12V, SERVO_STALL_TORQUE_12V, pct, flag))
    print()
    print("  ST3215 额定 10kg·cm = %.2f N·m，堵转 30kg·cm = %.2f N·m"
          % (SERVO_RATED_TORQUE_12V, SERVO_STALL_TORQUE_12V))
    print("  最大占用率 %.0f%%，对应 %s 关节" %
          (worst, "肩" if worst == t_shoulder / SERVO_RATED_TORQUE_12V * 100 else "见上表"))
    over = worst > 100
    print("  结论: %s" % ("超出额定，必须减重/缩短臂长，或改用减速比更大的方案"
                          if over else "在额定范围内，可长期工作"))
    print("  注: 上表为静态水平伸展的最坏情况；实际动作有加减速，")
    print("      建议再加 30~50%% 动态余量，即工作负载控制在额定的 60~70%%。")

    section("4. 供电预算")
    n_servo = 6
    peak_all = n_servo * SERVO_STALL_CURRENT
    typical = n_servo * (SERVO_IDLE_CURRENT + 0.35)   # 典型带载估算
    pi_current = 1.5      # 树莓派4B 峰值约 1.2~1.5A @5V，折算到 12V 约 0.6A
    screen = 0.3
    print("舵机数量                                        : %d" % n_servo)
    print("全堵转最坏情况                                  : %.1f A @12V (%.0f W)"
          % (peak_all, peak_all * 12))
    print("典型作业电流（含带载）                          : %.1f A @12V (%.0f W)"
          % (typical, typical * 12))
    print("树莓派+屏幕（折算到12V）                        : %.1f A" % (pi_current + screen))
    print()
    print("GO2 电池: 28~33.6V, 8000mAh(约 268Wh)")
    print("  GO2 自身续航约 1~2h，平均功耗约 150~250W")
    print("  追加 %.0f W 典型负载 => 续航下降约 %.0f%%"
          % ((typical + pi_current + screen) * 12,
             (typical + pi_current + screen) * 12 / 200 * 100))
    print()
    print("  关键结论: 全堵转 %.1fA 会瞬间拉低母线，导致 GO2 掉压甚至宕机。"
          % peak_all)
    print("  必须: 独立 DC-DC + 大电容缓冲 + 舵机电流限幅，且不要与 GO2 共用同一路。")

    section("5. 建议的臂长上限（以静稳裕度反推）")
    # 要求重心不超过前支撑边的一半
    max_shift = half_len * 0.5
    # 简化：臂长等比缩放，力矩随之变化，解出 L 使 shift = max_shift
    # 用比例法：当前 shift 对应的“等效臂长” L_cur
    L_cur = L1 + L2 + L3
    scale = max_shift / shift
    L_max = L_cur * math.sqrt(scale)   # 力矩 ~ L，质量分布也随之，近似平方根
    print("当前等效臂长（底座轴到指尖）                    : %.0f mm" % (L_cur * 1000))
    print("按重心偏移不超过支撑边长 50%% 反推               : <= %.0f mm" % (L_max * 1000))
    print("  即：若保持 %.1f kg 自重，臂长应控制在 %.0f mm 以内"
          % (ARM_MASS_TOTAL, L_max * 1000))
    print("  若臂长必须更长，则需要：")
    print("    1) 后端配重（会进一步吃负载余量）")
    print("    2) 降低机身高度、放慢动作速度")
    print("    3) 限制作业时的伸展姿态（不允许水平全伸）")

    section("汇总")
    print("负载 %5.2f kg / 额定 %.0f kg   -> %s" % (total_payload, GO2_PAYLOAD_RATED, verdict))
    print("静稳裕度 %.0f mm（安全系数 %.2f）" % (margin_front * 1000,
                                                half_len / shift if shift else 99))
    print("舵机最大占用 %.0f%% 额定扭矩" % worst)
    print("峰值电流 %.1f A（必须限幅+独立供电）" % peak_all)


if __name__ == "__main__":
    main()
