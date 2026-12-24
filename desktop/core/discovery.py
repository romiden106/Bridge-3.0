"""Hotspot-resilient multi-interface IP discovery + UDP broadcast/unicast beacon responder."""

import ipaddress
import json
import re
import socket
import subprocess
import sys
import time
from typing import Callable

DISCOVERY_PORT = 8766
VIRTUAL_HINTS = (
    "vethernet", "wsl", "hyper-v", "vmware", "virtualbox", "vbox",
    "docker", "tailscale", "zerotier", "wireguard", "hamachi", "nordlynx",
    "loopback", "utun", "bridge0", "awdl", "llw", "virbr", "br-", "tun",
)


def _is_virtual(name: str) -> bool:
    low = (name or "").lower()
    return any(h in low for h in VIRTUAL_HINTS)


def enumerate_interfaces() -> list[dict]:
    """
    Returns active non-loopback IPv4 interfaces with directed broadcast and gateway hint:
    [{"name": str, "ip": str, "netmask": str, "broadcast": str, "gateway": str, "virtual": bool}]
    """
    found: list[dict] = []
    seen_ips: set[str] = set()

    def add(name: str, ip: str, mask: str = "255.255.255.0", gw: str = "") -> None:
        if not ip or ip in seen_ips or ip.startswith(("127.", "169.254.", "0.")):
            return
        try:
            net = ipaddress.IPv4Interface(f"{ip}/{mask}").network
            bcast = str(net.broadcast_address)
        except Exception:
            bcast = ".".join(ip.split(".")[:3] + ["255"])
        seen_ips.add(ip)
        found.append({
            "name": name or "net",
            "ip": ip,
            "netmask": mask,
            "broadcast": bcast,
            "gateway": gw if gw and not gw.startswith("0.") else "",
            "virtual": _is_virtual(name),
        })

    if sys.platform == "win32":
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(["ipconfig"], text=True, errors="ignore", timeout=4, creationflags=flags)
            cur_name, cur_ip, cur_mask, cur_gw = "", "", "255.255.255.0", ""

            def flush():
                if cur_ip:
                    add(cur_name, cur_ip, cur_mask, cur_gw)

            for raw in out.splitlines():
                line = raw.rstrip()
                if line and not line.startswith(" ") and line.endswith(":"):
                    flush()
                    cur_name, cur_ip, cur_mask, cur_gw = line[:-1].strip(), "", "255.255.255.0", ""
                elif "IPv4" in line and ":" in line:
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line.split(":", 1)[1])
                    if m:
                        cur_ip = m.group(1)
                elif "Subnet Mask" in line and ":" in line:
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line.split(":", 1)[1])
                    if m:
                        cur_mask = m.group(1)
                elif "Default Gateway" in line and ":" in line:
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line.split(":", 1)[1])
                    if m:
                        cur_gw = m.group(1)
            flush()
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            out = subprocess.check_output(["ifconfig"], text=True, errors="ignore", timeout=4)
            cur = ""
            for line in out.splitlines():
                if line and not line[0].isspace() and ":" in line:
                    cur = line.split(":", 1)[0]
                elif "\tinet " in line:
                    mi = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", line)
                    mm = re.search(r"netmask 0x([0-9a-fA-F]+)", line)
                    mb = re.search(r"broadcast (\d+\.\d+\.\d+\.\d+)", line)
                    if mi:
                        mask = str(ipaddress.IPv4Address(int(mm.group(1), 16))) if mm else "255.255.255.0"
                        add(cur, mi.group(1), mask)
                        if mb and found:
                            found[-1]["broadcast"] = mb.group(1)
        except Exception:
            pass
    else:
        try:
            out = subprocess.check_output(["ip", "-4", "-o", "addr", "show", "up"], text=True, errors="ignore", timeout=3)
            for line in out.splitlines():
                m = re.search(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", line)
                if m:
                    iface = ipaddress.IPv4Interface(f"{m.group(2)}/{m.group(3)}")
                    add(m.group(1), m.group(2), str(iface.netmask))
        except Exception:
            pass

    # Fallback: primary outbound route IP
    primary_ip = ""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("8.8.8.8", 80))
        primary_ip = s.getsockname()[0]
        s.close()
        add("primary", primary_ip)
    except Exception:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add("host", info[4][0])
    except Exception:
        pass

    def score(it: dict) -> tuple[int, int, int]:
        virt = 1 if it["virtual"] else 0
        has_gw = 0 if it["gateway"] else 1
        is_wifi_name = 0 if any(k in it["name"].lower() for k in ("wi-fi", "wifi", "wlan", "en0", "wireless")) else 1
        is_primary = 0 if it["ip"] == primary_ip else 1
        ip = it["ip"]
        rng = 0 if ip.startswith("192.168.") else (1 if ip.startswith("10.") else 2)
        return (virt, is_primary, is_wifi_name + has_gw + rng)

    found.sort(key=score)
    return found or [{"name": "loopback", "ip": "127.0.0.1", "netmask": "255.255.255.0", "broadcast": "127.0.0.255", "gateway": "", "virtual": False}]


def pick_ip_for_peer(peer_ip: str, ifaces: list[dict], fallback_ip: str) -> str:
    """Chooses the host IP sitting on the same subnet as the requesting peer."""
    try:
        peer = ipaddress.IPv4Address(peer_ip)
        for it in ifaces:
            net = ipaddress.IPv4Interface(f"{it['ip']}/{it['netmask']}").network
            if peer in net:
                return it["ip"]
    except Exception:
        pass
    return fallback_ip


def run_discovery_loop(
    stop_event,
    udp_port: int,
    is_enabled: Callable[[], bool],
    get_interval: Callable[[], float | None],
    build_payload: Callable[[str, list[str]], dict],
    on_tick_diag: Callable[[int], None] | None = None,
) -> None:
    """
    Listens on UDP udp_port for GLASSBRIDGE_DISCOVER probes and sends adaptive beacons
    to directed subnet broadcasts (crucial for Android hotspots!) + gateway unicast + 255.255.255.255.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("0.0.0.0", udp_port))
        sock.settimeout(0.8)
    except OSError:
        sock.close()
        return

    last_beacon = 0.0
    try:
        while not stop_event.is_set():
            interval = get_interval()
            if not is_enabled() or interval is None:
                time.sleep(0.7)
                continue

            now = time.time()
            if now - last_beacon >= interval:
                last_beacon = now
                ifaces = enumerate_interfaces()
                all_ips = [x["ip"] for x in ifaces if not x["virtual"] and x["ip"] != "127.0.0.1"] or [x["ip"] for x in ifaces]
                targets = 0
                for it in ifaces:
                    if it["virtual"] or it["ip"] == "127.0.0.1":
                        continue
                    pkt = json.dumps(build_payload(it["ip"], all_ips)).encode("utf-8")
                    # 1. Directed subnet broadcast from interface-bound socket
                    try:
                        s_out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                        s_out.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        s_out.bind((it["ip"], 0))
                        s_out.sendto(pkt, (it["broadcast"], udp_port))
                        targets += 1
                        # 2. Unicast beacon straight to gateway (on Android Personal Hotspot, gateway IS the phone!)
                        if it["gateway"]:
                            s_out.sendto(pkt, (it["gateway"], udp_port))
                            targets += 1
                        s_out.close()
                    except OSError:
                        pass
                # 3. Fallback limited broadcast
                if all_ips:
                    try:
                        pkt = json.dumps(build_payload(all_ips[0], all_ips)).encode("utf-8")
                        sock.sendto(pkt, ("255.255.255.255", udp_port))
                        targets += 1
                    except OSError:
                        pass
                if on_tick_diag:
                    on_tick_diag(targets)

            try:
                data, addr = sock.recvfrom(1024)
                msg = data.decode("utf-8", "ignore").strip()
                if msg.startswith("GLASSBRIDGE_DISCOVER") or '"discover"' in msg:
                    ifaces = enumerate_interfaces()
                    all_ips = [x["ip"] for x in ifaces if not x["virtual"] and x["ip"] != "127.0.0.1"] or [x["ip"] for x in ifaces]
                    best = pick_ip_for_peer(addr[0], ifaces, all_ips[0])
                    reply = json.dumps(build_payload(best, all_ips)).encode("utf-8")
                    sock.sendto(reply, addr)
            except socket.timeout:
                continue
            except OSError:
                continue
    finally:
        sock.close()
