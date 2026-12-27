"""本机只读请求与客户端可空字段的解析。"""

import math
import warnings

import requests
from urllib3.exceptions import InsecureRequestWarning


def local_session() -> requests.Session:
    session = requests.Session()
    # 客户端凭据仅用于本机接口，忽略环境代理与外部认证配置。
    session.trust_env = False
    return session


def get_json(session: requests.Session, port: int, path: str, timeout: float,
             auth: tuple[str, str] | None = None) -> tuple[int, object]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", InsecureRequestWarning)
            response = session.get(
                f"https://127.0.0.1:{port}{path}", auth=auth, verify=False,
                timeout=timeout, allow_redirects=False,
            )
        if response.status_code != 200:
            return response.status_code, None
        return 200, response.json()
    except (requests.RequestException, OSError, ValueError):
        return 0, None


def rows(values: object) -> list[dict]:
    return [row for row in values if isinstance(row, dict)] if isinstance(values, list) else []


def integer(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return default


def optional_seconds(value: object) -> float | None:
    """缺失或无效的计时与明确的零秒有不同含义。"""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def seconds(value: object) -> float:
    return optional_seconds(value) or 0.0


def read_ids(values: object, key: str) -> tuple[int, ...]:
    if not isinstance(values, list):
        return ()
    result = []
    for value in values:
        if isinstance(value, dict):
            value = value.get(key, value.get("id"))
        if (ident := integer(value)) > 0:
            result.append(ident)
    return tuple(result)
