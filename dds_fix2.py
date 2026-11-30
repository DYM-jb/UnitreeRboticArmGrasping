"""DDS 兼容实验（排除已知会崩的 IgnoreTypeInformation）。用法: python dds_fix2.py <组号>"""
import os
import sys
import time

G = int(sys.argv[1])
CFG = {
    0: dict(peers=False, pidx=False, cdrv0=False),
    1: dict(peers=False, pidx=False, cdrv0=True),
    2: dict(peers=True,  pidx=False, cdrv0=True),
    3: dict(peers=True,  pidx=True,  cdrv0=True),
    4: dict(peers=False, pidx=True,  cdrv0=False),
    5: dict(peers=True,  pidx=True,  cdrv0=False),
}[G]

peers = '<Peers><Peer address="192.168.123.161"/></Peers>' if CFG["peers"] else ""
pidx = '<ParticipantIndex>auto</ParticipantIndex>' if CFG["pidx"] else ""
XML = ('<?xml version="1.0" encoding="UTF-8" ?>'
       '<CycloneDDS><Domain Id="any">'
       '<General><Interfaces><NetworkInterface address="192.168.123.100" /></Interfaces></General>'
       f'<Discovery>{peers}{pidx}</Discovery>'
       '<Tracing><Verbosity>warning</Verbosity><OutputFile>dds_fix2.log</OutputFile></Tracing>'
       '</Domain></CycloneDDS>')
os.environ["CYCLONEDDS_URI"] = XML
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)

from cyclonedds.domain import DomainParticipant
from cyclonedds.topic import Topic
from cyclonedds.sub import DataReader
from unitree_sdk2py.idl.unitree_go.msg.dds_ import LowState_

if CFG["cdrv0"]:
    from cyclonedds.idl.annotations import cdrv0
    try:
        cdrv0(LowState_)
    except Exception as e:
        print(f"[G{G}] cdrv0 失败 {e}", flush=True)

p = DomainParticipant(0)
t = Topic(p, "rt/lowstate", LowState_)
r = DataReader(p, t)
n, soc = 0, "?"
end = time.time() + 4
while time.time() < end:
    try:
        msgs = r.take(N=10)
    except Exception as e:
        print(f"[G{G}] take 异常 {e}", flush=True)
        break
    n += len(msgs)
    if msgs:
        soc = getattr(msgs[0].bms_state, "soc", "?")
    time.sleep(0.1)
print(f"[G{G}] peers={CFG['peers']} pidx={CFG['pidx']} cdrv0={CFG['cdrv0']} "
      f"=> lowstate {n} 条, 电量 {soc}", flush=True)
