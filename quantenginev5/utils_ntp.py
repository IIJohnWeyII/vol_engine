from __future__ import annotations

import asyncio
import socket
import struct
import time


async def check_ntp_time_sync(host: str = "pool.ntp.org", timeout_s: float = 2.0) -> float | None:
    """检查本机与 NTP 的时间偏移（秒）；失败返回 None。"""

    def _query() -> float | None:
        try:
            addr = (host, 123)
            msg = b"\x1b" + 47 * b"\0"
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(timeout_s)
                t0 = time.time()
                s.sendto(msg, addr)
                data, _ = s.recvfrom(1024)
                t3 = time.time()
            if len(data) < 48:
                return None
            transmit_ts = struct.unpack("!12I", data)[10]
            ntp_time = transmit_ts - 2208988800
            server_time = float(ntp_time)
            local_mid = (t0 + t3) / 2.0
            return server_time - local_mid
        except Exception:
            return None

    return await asyncio.to_thread(_query)

