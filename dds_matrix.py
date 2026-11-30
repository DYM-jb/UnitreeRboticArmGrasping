"""DDS 网卡绑定矩阵测试：每种配置独立进程，看哪个能收到 rt/lowstate。
用法: python dds_matrix.py <配置序号>
"""
import os
import sys
import time

IDX = int(sys.argv[1])

# cyclonedds 的日志，config 级别会打印选用的网卡
TRACE = "<Tracing><Verbosity>config</Verbosity><OutputFile>stderr</OutputFile></Tracing>"

CONFIGS = [
    ('autodetermine', '<NetworkInterface autodetermine="true" />'),
    ('name=以太网', '<NetworkInterface name="以太网" />'),
    ('name=Ethernet', '<NetworkInterface name="Ethernet" />'),
    ('address=192.168.123.100', '<NetworkInterface address="192.168.123.100" />'),
    ('name=以太网+multicast', '<NetworkInterface name="以太网" multicast="true" />'),
    ('address+multicast', '<NetworkInterface address="192.168.123.100" multicast="true" />'),
]
label, iface_xml = CONFIGS[IDX]

# 用环境变量提供配置（在 cyclonedds 加载前设置）
os.environ["CYCLONEDDS_URI"] = (
    f'<?xml version="1.0" encoding="UTF-8" ?>'
    f'<CycloneDDS><Domain Id="any"><General><Interfaces>{iface_xml}</Interfaces>'
    f'</General>{TRACE}</Domain></CycloneDDS>'
)
# 清代理，避免干扰
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)

import unitree_sdk2py.core.channel as ch
# 让 SDK 的 Domain(id, None) 采用上面的 CYCLONEDDS_URI，而不是它自带的 autodetermine XML
ch.ChannelConfigAutoDetermine = None

from unitree_sdk2py.core.channel import ChannelSubscriber, ChannelFactoryInitialize
from unitree_sdk2py.idl.unitree_go.msg.dds_ import LowState_

try:
    ChannelFactoryInitialize(0, None)
except Exception as e:
    print(f"[{label}] init 失败: {e}")
    sys.exit(0)

cnt = {"n": 0}
last = {}
sub = ChannelSubscriber("rt/lowstate", LowState_)
sub.Init(lambda m: (cnt.__setitem__("n", cnt["n"] + 1), last.__setitem__("m", m)), 10)

t0 = time.time()
while time.time() - t0 < 4:
    time.sleep(0.2)

print(f"[{label}] lowstate = {cnt['n']} 条", flush=True)
m = last.get("m")
if m is not None:
    print(f"[{label}] 电量 = {getattr(m.bms_state, 'soc', '?')} | 电机 = {len(m.motor_state)}", flush=True)
sub.Close()
