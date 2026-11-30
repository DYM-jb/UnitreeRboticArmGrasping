"""DDS 连通性测试：订阅 rt/lowstate，判断接口名是否正确。用法: python dds_test.py "以太网" """
import sys
import time

from unitree_sdk2py.core.channel import ChannelSubscriber, ChannelFactoryInitialize
from unitree_sdk2py.idl.unitree_go.msg.dds_ import LowState_

iface = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] != "auto" else None

ChannelFactoryInitialize(0, iface)

cnt = {"n": 0}
last = {}


def handler(msg):
    cnt["n"] += 1
    last["msg"] = msg


sub = ChannelSubscriber("rt/lowstate", LowState_)
sub.Init(handler, 10)

t0 = time.time()
while time.time() - t0 < 5:
    time.sleep(0.2)

print(f"接口={iface!r} 收到 {cnt['n']} 条 lowstate")
m = last.get("msg")
if m is not None:
    print("电量:", m.power_soc if hasattr(m, "power_soc") else "?",
          "| bms soc:", getattr(getattr(m, "bms_state", None), "soc", "?"))
    print("IMU rpy:", [round(v, 3) for v in m.imu_state.rpy])
sub.Close()
