"""Fast, cached interface detection. Private LAN + opt-in Tailscale, never public WAN."""
import ipaddress
import threading
import time
from core.discovery import enumerate_interfaces
LAN_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))
TAILNET = ipaddress.ip_network("100.64.0.0/10")
_LOCK = threading.Lock()
_cache = (0.0, [])
def lan_ip(ip):
    try: return any(ipaddress.ip_address(ip) in n for n in LAN_NETS)
    except ValueError: return False
def tail_ip(ip):
    try: return ipaddress.ip_address(ip) in TAILNET
    except ValueError: return False
def interfaces(force=False):
    global _cache
    t=time.monotonic()
    if not force and _cache[0] and t-_cache[0]<5: return _cache[1]
    with _LOCK:
        if not force and _cache[0] and time.monotonic()-_cache[0]<5:return _cache[1]
        items=enumerate_interfaces()
        _cache=(time.monotonic(),items)
        return items
def candidates(internet=True):
    items=interfaces()
    real=[x["ip"] for x in items if not x["virtual"] and lan_ip(x["ip"])]
    ts=[x["ip"] for x in items if "tailscale" in x["name"].lower() and tail_ip(x["ip"])] if internet else []
    return list(dict.fromkeys(real[:3]+ts[:1])), ts[:1]
def allowed_peer(ip,internet=True):
    try: a=ipaddress.ip_address(ip)
    except ValueError:return False
    if a.is_loopback:return True
    items=interfaces()
    if tail_ip(ip):
        return internet and any("tailscale" in x["name"].lower() and tail_ip(x["ip"]) for x in items)
    if not lan_ip(ip):return False
    for i in items:
        if not i["virtual"] and lan_ip(i["ip"]):
            try:
                if a in ipaddress.ip_interface(i["ip"]+"/"+i["netmask"]).network: return True
            except ValueError:pass
    return False
