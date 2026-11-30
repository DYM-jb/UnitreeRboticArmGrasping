"""纯 cyclonedds 订阅 rt/lowstate，绕过 SDK ChannelFactory 封装。"""
import os
import time

XML = ('<?xml version="1.0" encoding="UTF-8" ?>'
       '<CycloneDDS><Domain Id="any"><General><Interfaces>'
       '<NetworkInterface address="192.168.123.100" />'
       '</Interfaces></General>'
       '<Tracing><Verbosity>finest</Verbosity><OutputFile>dds_trace.log</OutputFile></Tracing>'
       '</Domain></CycloneDDS>')
os.environ["CYCLONEDDS_URI"] = XML
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)

from cyclonedds.domain import DomainParticipant
from cyclonedds.topic import Topic
from cyclonedds.sub import DataReader
from unitree_sdk2py.idl.unitree_go.msg.dds_ import LowState_

p = DomainParticipant(0)
print("[*] participant 创建成功", flush=True)
t = Topic(p, "rt/lowstate", LowState_)
r = DataReader(p, t)
print("[*] reader 创建成功，监听 5 秒 ...", flush=True)

n = 0
end = time.time() + 5
while time.time() < end:
    try:
        msgs = r.take(N=10)
    except Exception as e:
        print("take 异常:", type(e).__name__, e, flush=True)
        break
    n += len(msgs)
    if msgs:
        m = msgs[0]
        print("  收到:", len(msgs), "条 | 电量", getattr(m.bms_state, "soc", "?"), flush=True)
    time.sleep(0.1)
print("总计:", n, "条", flush=True)
