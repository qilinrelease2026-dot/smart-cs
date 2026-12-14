"""访客 IP → 国家/地区识别（尽力而为，绝不阻塞咨询）。

设计原则：
1. 免费无 Key 的公开服务，失败就留空，不影响客服主流程。
2. 进程内缓存：同一 IP 只查一次，避免每句话都打外部 API。
3. 严格超时（2 秒），且只在首次建会话时调用一次；查不到显示"未知"。
4. 私有/保留地址直接跳过，不浪费请求。
"""
import ipaddress
import logging

import httpx

logger = logging.getLogger(__name__)

_cache = {}          # ip -> country（含空串，表示查不到也缓存，避免反复打）
_GEO_API = "https://ipwho.is/{ip}?lang=zh-CN"
_TIMEOUT = 2.0


def country_of(ip: str) -> str:
    """返回国家/地区名；查不到返回空串。线程安全由 GIL + 幂等写入保证。"""
    ip = (ip or "").strip()
    if not ip:
        return ""
    # X-Forwarded-For 可能带多个，取第一个
    if "," in ip:
        ip = ip.split(",", 1)[0].strip()
    try:
        addr = ipaddress.ip_address(ip)
        if addr.is_private or addr.is_loopback or addr.is_reserved or addr.is_link_local:
            return ""  # 内网/本地不查
    except ValueError:
        return ""
    if ip in _cache:
        return _cache[ip]
    country = ""
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            r = client.get(_GEO_API.format(ip=ip))
            if r.status_code == 200:
                data = r.json()
                if data.get("success"):
                    country = data.get("country") or ""
    except Exception as exc:
        logger.warning("IP 归属地查询失败：%s", type(exc).__name__)
    _cache[ip] = country  # 空串也缓存，失败不重复打
    return country
