"""出站 URL 安全校验：协议白名单 + 全解析 IP 段拦截 + 禁重定向。
收编 rag/answering.py 既有防御语义并扩展（B16 遗产不回退）。"""
from __future__ import annotations
import ipaddress, socket
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def safe_opener():
    return build_opener(RejectRedirects())


def _ip_blocked(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return (address.is_private or address.is_loopback or address.is_link_local
            or address.is_reserved or address.is_multicast or address.is_unspecified
            or address in ipaddress.ip_network("100.64.0.0/10")
            or address == ipaddress.ip_address("169.254.169.254"))


def validate_outbound_url(url: str, *, allow_loopback: bool = False,
                          allow_local_ollama: bool | None = None) -> str:
    """校验通过返回规范化 url（rstrip('/')）；失败抛 ValueError（调用方转 4xx/503）。
    B3 修复版：
    - 显式读 parts.port 于 try/except（urlsplit 本身不抛端口错——实测 :bad/99999 都放行到 .port 才抛）；
      端口 0/空串（'host:'）/越界/非数字一律拒；
    - scheme 仅 https；allow_loopback=True 且 host 解析后**全部地址均为 loopback** 时允许 http
      （识别 127.0.0.1/::1/localhost/::ffff:127.0.0.1/0:0:0:0:0:0:0:1/127.0.0.2 等，
      用 ipaddress 统一判定不认字面量）；
    - **allow_loopback 对 loopback 目标同时放宽 http 与 https**（代码 :218-225 事实）：
      默认模式 loopback 一律拒（http 因 https required、https 因 _ip_blocked）；
      allow_loopback=True 时 loopback 的 http 与 https 都放行（本机网关场景）。
      b2 对照子例：默认 https://127.0.0.1 拒、allow_loopback https://127.0.0.1 放行；
    - **IPv4-mapped 一律先映射再判**：mapped 公网（::ffff:8.8.8.8）在 http 下因
      all_loopback 不成立被 https required 拒（allow_loopback 与否相同）；
      **https 下 mapped 公网按公网放行**（公网 https 本就合法；allow_loopback 只影响
      loopback 目标的判定，不改变公网地址的 https 行为）；
    - 域名 getaddrinfo 全解析逐 IP 判段，任一命中即拒；解析失败即拒；
    - allow_local_ollama 为 allow_loopback 别名（总方案 §3.2 参数名兼容；同传冲突抛 ValueError）。
    """
    if allow_local_ollama is not None:
        if allow_loopback and not allow_local_ollama:
            raise ValueError("conflicting flags")
        allow_loopback = allow_local_ollama
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if not host or parts.scheme.lower() not in {"http", "https"}:
        raise ValueError("scheme/host invalid")
    if parts.username or parts.password:
        raise ValueError("userinfo not allowed")
    try:
        port = parts.port  # 显式触发端口解析：bad/99999 在此抛 ValueError
    except ValueError:
        raise ValueError("bad port") from None
    if port is not None and port == 0:
        raise ValueError("port zero")
    # V2-3：空端口用 netloc 判定（覆盖 host:/x 与 host:?q——实测 rstrip 字符串法漏这两种）
    netloc = parts.netloc.rsplit("@", 1)[-1]
    if netloc.endswith(":"):
        raise ValueError("empty port")
    # 解析 host 为地址集合（字面量/localhost/DNS）
    if host == "localhost":
        addresses = [ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")]
    else:
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            try:
                infos = socket.getaddrinfo(host, None)
            except OSError:
                raise ValueError("dns resolution failed") from None
            addresses = []
            for info in infos:
                try:
                    addresses.append(ipaddress.ip_address(info[4][0]))
                except ValueError:
                    raise ValueError("bad dns record") from None
            if not addresses:
                raise ValueError("empty dns")
    def effective(addr):
        mapped = getattr(addr, "ipv4_mapped", None)
        return mapped if mapped is not None else addr
    all_loopback = all(effective(a).is_loopback for a in addresses)
    if parts.scheme.lower() != "https" and not (allow_loopback and all_loopback):
        raise ValueError("https required")
    for address in addresses:
        eff = effective(address)
        if allow_loopback and eff.is_loopback:
            continue
        if _ip_blocked(eff):
            raise ValueError("blocked address")
    return url.strip().rstrip("/")
