import socket, struct, time
MCAST = "239.255.0.1"
PORT = 7400
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("", PORT))
mreq = struct.pack("4s4s", socket.inet_aton(MCAST), socket.inet_aton("192.168.123.100"))
s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
s.settimeout(6)
print("监听 DDS 发现报文 6 秒 ...")
srcs = {}
t0 = time.time()
while time.time() - t0 < 6:
    try:
        data, addr = s.recvfrom(65535)
    except socket.timeout:
        break
    srcs[addr] = srcs.get(addr, 0) + 1
print("来源:", srcs if srcs else "无 DDS 报文")
print("示例长度:", [len(d) for d in []])
