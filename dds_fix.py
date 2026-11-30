"""DDS 兼容配置矩阵：找能让 cyclonedds 11 与机器人 0.10.2 互通的配置。
用法: python dds_fix.py <组号>
"""
import os
import sys
import time

G = int(sys.argv[1])

PEERS = '<Peers><Peer address="192.168.123.161"/></Peers>' if G in (1, 3, 4, 5, 6) else ""
IGNORE = ('<Compatibility><IgnoreTypeInformation>true</IgnoreTypeInformation>'
          '</Compatibility>') if G in (2, 3, 4, 5, 6) else ""
PIDX = '<ParticipantIndex>auto</ParticipantIndex>' if G in (4, 6) else ""

XML = ('<?xml version="1.0" encoding="UTF-8" ?>'
       '<CycloneDDS><Domain Id="any">'
       '<General><Interfaces><NetworkInterface address="192.168.123.100" />'
       '</Interfaces></General>'
       f'<Discovery>{PEERS}{PIDX}</Discovery>{IGNORE}'
       '<Tracing><Verbosity>warning</Verbosity><OutputFile>dds_fix_trace.log</OutputFile></Tracing>'
       '</Domain></CycloneDDS>')
os.environ["CYCLONEDDS_URI"] = XML
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)

from cyclonedds.domain import DomainParticipant
from cyclonedds.topic import Topic
from cyclonedds.sub import DataReader
from unitree_sdk2py.idl.unitree_go.msg.dds_ import LowState_

if G in (5, 6):
    # 强制 XCDR1（老版本），在 Topic 创建前给类型打注解
    from cyclonedds.idl.annotations import cdrv0
    try:
        cdrv0(LowState_)
        print(f"[G{G}] cdrv0 已应用", flush=True)
    except Exception as e:
        print(f"[G{G}] cdrv0 失败: {e}", flush=True)

p = DomainParticipant(0)
t = Topic(p, "rt/lowstate", LowState_)
r = DataReader(p, t)

n = 0
soc = "?"
end = time.time() + 4
while time.time() < end:
    try:
        msgs = r.take(N=10)
    except Exception as e:
        print(f"[G{G}] take 异常: {e}", flush=True)
        break
    n += len(msgs)
    if msgs:
        soc = getattr(msgs[0].bms_state, "soc", "?")
    time.sleep(0.1)
print(f"[G{G}] peers={bool(PEERS)} ignore={bool(IGNORE)} pidx={bool(PIDX)} "
      f"=> lowstate {n} 条, 电量 {soc}", flush=True)
