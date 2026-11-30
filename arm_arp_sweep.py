# -*- coding: utf-8 -*-
"""二层 ARP 扫描：跨网段直接问「谁有这个 IP」，把对端 MAC 问出来。

特点：只发 ARP 请求包，不改动 IP / 路由 / 防火墙 / 网卡任何配置，
      不打开串口、不下发任何舵机指令。
原理：ARP 是二层广播，不受 IP 网段限制；只要对端配了被询问的 IP，
      就会回一个 ARP reply，即使它跟电脑的 192.168.168.100 不同网段。
      SendARP 指定 SrcIP=以太网口 IP，强制从物理以太网发出去。

跑法：python arm_arp_sweep.py
"""
import ctypes
import socket
import struct
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from ctypes import wintypes

SRC_IP = "192.168.168.100"     # 以太网口已有静态 IP，用来锁定出接口

iphlpapi = ctypes.WinDLL("iphlpapi")
_SendARP = iphlpapi.SendARP
_SendARP.argtypes = [wintypes.DWORD, wintypes.DWORD,
                     ctypes.POINTER(ctypes.c_uint64),
                     ctypes.POINTER(wintypes.ULONG)]
_SendARP.restype = wintypes.DWORD


def ip2ulong(ip):
    return struct.unpack("<I", socket.inet_aton(ip))[0]


def arp_who_has(ip):
    dest = ip2ulong(ip)
    src = ip2ulong(SRC_IP)
    mac = ctypes.c_uint64(0)
    maclen = wintypes.ULONG(6)
    try:
        rc = _SendARP(dest, src, ctypes.byref(mac), ctypes.byref(maclen))
    except Exception:
        return None
    if rc == 0 and maclen.value >= 6:
        raw = mac.value.to_bytes(8, "little")[:6]
        return ":".join("%02X" % b for b in raw)
    return None


def build_targets():
    t = []
    # 常见热点 / 静态网段：网关位 + 常用主机位
    bases = [
        "192.168.0", "192.168.1", "192.168.2", "192.168.3", "192.168.4",
        "192.168.5", "192.168.10", "192.168.31", "192.168.50",
        "192.168.100", "192.168.137", "192.168.168", "192.168.123",
        "10.0.0", "10.42.0", "172.16.0", "172.20.10",
    ]
    hosts = [1, 2, 3, 10, 11, 12, 50, 100, 101, 110, 111, 150, 200, 201, 254]
    for b in bases:
        for h in hosts:
            t.append("%s.%d" % (b, h))
    # link-local 常见值（树莓派 DHCP 失败自配时）
    for ip in ["169.254.0.1", "169.254.1.1", "169.254.169.254",
               "169.254.67.230", "169.254.100.1", "169.254.255.1"]:
        t.append(ip)
    # 去重、去掉本机地址
    skip = {SRC_IP, "192.168.123.100"}
    return [x for x in dict.fromkeys(t) if x not in skip]


def main():
    targets = build_targets()
    print("=" * 64)
    print("二层 ARP 扫描（只读，不改 IP/路由，强制走以太网口）")
    print("源 IP = %s ，目标 %d 个" % (SRC_IP, len(targets)))
    print("=" * 64, flush=True)

    found = {}
    with ThreadPoolExecutor(max_workers=48) as ex:
        futs = {ex.submit(arp_who_has, ip): ip for ip in targets}
        for fu in as_completed(futs):
            ip = futs[fu]
            try:
                m = fu.result()
            except Exception:
                m = None
            if m:
                found[ip] = m

    if not found:
        print("\n[结果] 所有候选 IP 都没有 ARP 应答。")
    else:
        print("\n[结果] 发现 %d 个响应：" % len(found))
        for ip in sorted(found, key=lambda s: tuple(int(x) for x in s.split("."))):
            print("  %-20s  %s" % (ip, found[ip]))

    print("\n说明：ARP 应答 = 该 IP 确实被链路对端（或同链路设备）占用。")
    print("      树莓派 MAC 前缀：B8:27:EB / DC:A6:32 / E4:5F:01 / D8:3A:DD / 2C:CF:67")
    return 0


if __name__ == "__main__":
    sys.exit(main())
