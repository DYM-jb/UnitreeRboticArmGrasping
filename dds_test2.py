"""用显式地址绑定网卡的 DDS 配置测试 lowstate。"""
import sys
import time

import unitree_sdk2py.core.channel as ch

IFACE_ADDR = "192.168.123.100"
ch.ChannelConfigAutoDetermine = f'''<?xml version="1.0" encoding="UTF-8" ?>
<CycloneDDS><Domain Id="any"><General>
  <Interfaces><NetworkInterface address="{IFACE_ADDR}" priority="default" multicast="default" /></Interfaces>
  <AllowMulticast>spdp</AllowMulticast>
</General></Domain></CycloneDDS>'''

from unitree_sdk2py.core.channel import ChannelSubscriber, ChannelFactoryInitialize
from unitree_sdk2py.idl.unitree_go.msg.dds_ import LowState_

ChannelFactoryInitialize(0, None)

cnt = {"n": 0}
last = {}


def handler(msg):
    cnt["n"] += 1
    last["msg"] = msg


sub = ChannelSubscriber("rt/lowstate", LowState_)
sub.Init(handler, 10)

t0 = time.time()
while time.time() - t0 < 6:
    time.sleep(0.2)

print("收到 lowstate:", cnt["n"], "条")
m = last.get("msg")
if m is not None:
    print("电量:", getattr(m.bms_state, "soc", "?"), "| IMU rpy:",
          [round(float(v), 3) for v in m.imu_state.rpy])
    print("电机数:", len(m.motor_state))
else:
    print("未收到数据")
sub.Close()
