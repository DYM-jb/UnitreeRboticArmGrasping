# -*- coding: utf-8 -*-
"""纯网络只读探测：在不修改任何配置的前提下，用 mDNS / LLMNR 组播
发现以太网直连对端（树莓派）的主机名与 IP。

不打开串口、不下发任何舵机指令、不改动 IP / 路由 / 防火墙 / 网卡设置。
跑法：python arm_net_probe.py
"""
import re
import socket
import struct
import sys
import time

ETH_IP = "192.168.168.100"     # 以太网口上已有的静态 IP：把组播钉在以太网接口
MDNS_GRP, MDNS_PORT = "224.0.0.251", 5353
LLMNR_GRP, LLMNR_PORT = "224.0.0.252", 5355
DURATION = 10.0

LOCAL_IPS = {"127.0.0.1", "192.168.168.100", "192.168.123.100",
             "192.168.20.179", "0.0.0.0"}


def qname(name):
    out = b""
    for label in name.split("."):
        raw = label.encode("utf-8")
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def dns_query(name, qtype=1, qclass=1, txid=0):
    return (struct.pack("!HHHHHH", txid, 0, 1, 0, 0, 0)
            + qname(name) + struct.pack("!HH", qtype, qclass))


def recv_socket(group, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("", port))
        bound = port
    except OSError:
        s.bind(("", 0))
        bound = s.getsockname()[1]
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                     socket.inet_aton(group) + socket.inet_aton(ETH_IP))
    except OSError as e:
        print("[warn] 加入组播 %s 失败: %s" % (group, e))
    s.settimeout(0.35)
    return s, bound


def send_socket():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                     socket.inet_aton(ETH_IP))
    except OSError as e:
        print("[warn] 指定组播出接口失败: %s" % e)
    return s


def printable(data):
    chunks = re.findall(rb"[ -~]{4,}", data)
    return " | ".join(c.decode("ascii", "ignore") for c in chunks[:6])


def main():
    print("=" * 64)
    print("以太网直连对端发现（只读：mDNS / LLMNR 组播，不改任何配置）")
    print("=" * 64)
    print("组播出接口: %s（以太网）\n" % ETH_IP)

    mdns, p1 = recv_socket(MDNS_GRP, MDNS_PORT)
    llmnr, p2 = recv_socket(LLMNR_GRP, LLMNR_PORT)
    print("监听: mDNS :%d , LLMNR :%d" % (p1, p2))

    tx = send_socket()
    mdns_q = [
        dns_query("raspberrypi.local", 1),
        dns_query("raspberrypi.local", 255),
        dns_query("_services._dns-sd._udp.local", 12),
        dns_query("_ssh._tcp.local", 12),
        dns_query("_http._tcp.local", 12),
        dns_query("_workstation._tcp.local", 12),
    ]
    llmnr_q = [
        dns_query("raspberrypi", 1, 1, 0x4E31),
        dns_query("raspberrypi", 28, 1, 0x4E32),
    ]

    seen = {}

    def drain(s, tag):
        while True:
            try:
                data, addr = s.recvfrom(9000)
            except (socket.timeout, OSError):
                return
            ip = addr[0]
            rec = seen.setdefault(ip, {"cnt": 0, "tags": set(), "sample": ""})
            rec["cnt"] += 1
            rec["tags"].add(tag)
            if not rec["sample"]:
                rec["sample"] = printable(data)[:160]

    start = time.time()
    rounds = 0
    while time.time() - start < DURATION:
        rounds += 1
        for q in mdns_q:
            try:
                tx.sendto(q, (MDNS_GRP, MDNS_PORT))
            except OSError:
                pass
        for q in llmnr_q:
            try:
                tx.sendto(q, (LLMNR_GRP, LLMNR_PORT))
            except OSError:
                pass
        t_end = time.time() + 1.0
        while time.time() < t_end:
            drain(mdns, "mDNS")
            drain(llmnr, "LLMNR")
            time.sleep(0.02)

    drain(mdns, "mDNS")
    drain(llmnr, "LLMNR")

    peers = {ip: r for ip, r in seen.items() if ip not in LOCAL_IPS}
    print("\n查询 %d 轮，监听 %.1fs" % (rounds, time.time() - start))
    if not peers:
        print("\n[结果] 组播没有任何外部主机应答。")
        print("含义：对端可能未运行 avahi/mDNS、防火墙拦了组播，")
        print("      或对端是交换机/扩展坞这类不发组播的设备。")
    else:
        print("\n[结果] 发现 %d 个应答主机：" % len(peers))
        for ip, r in sorted(peers.items()):
            print("  %-18s 包数=%-3d 类型=%-10s %s" %
                  (ip, r["cnt"], ",".join(sorted(r["tags"])), r["sample"]))

    mdns.close()
    llmnr.close()
    tx.close()
    print("\n拿到 IP 后用 arp -a 查 MAC，按前缀判断树莓派：")
    print("  B8:27:EB / DC:A6:32 / E4:5F:01 / D8:3A:DD / 2C:CF:67")
    return 0


if __name__ == "__main__":
    sys.exit(main())
