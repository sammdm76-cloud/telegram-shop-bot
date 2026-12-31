"""SICKW.COM Web API (GET) client wrapper.

Reads SICKW_API_KEY from environment.
Never logs or exposes API credentials.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

SICKW_BASE_URL = "https://sickw.com/api.php"


def _get_api_key() -> str:
    return os.getenv("SICKW_API_KEY", "").strip()


def is_configured() -> bool:
    return bool(_get_api_key())


def _clean_html_result(raw_html: str) -> str:
    """Convert SICKW HTML result into clean readable plain text."""
    if not raw_html:
        return ""
    text = str(raw_html)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</?(p|div|li|tr|h[1-6])[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [ln.strip() for ln in text.splitlines()]
    cleaned = "\n".join(ln for ln in lines if ln)
    return cleaned.strip()


def _http_get(params: dict[str, str], timeout: int = 25) -> dict[str, Any]:
    key = _get_api_key()
    if not key:
        return {"ok": False, "error": "SICKW_API_KEY is not configured in .env"}

    query_params = {"key": key}
    query_params.update(params)
    url = f"{SICKW_BASE_URL}?{urllib.parse.urlencode(query_params)}"

    try:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json, text/plain, */*",
                "User-Agent": "HomeUnlockStore/1.0",
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"HTTP {exc.code}: {exc.reason}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    try:
        data = json.loads(raw)
        return {"ok": True, "data": data, "raw": raw}
    except Exception:
        return {"ok": True, "data": raw, "raw": raw}


def get_balance(timeout: int = 15) -> dict[str, Any]:
    """Query SICKW account balance."""
    res = _http_get({"action": "balance", "format": "json"}, timeout=timeout)
    if not res.get("ok"):
        return res
    data = res.get("data")
    if isinstance(data, dict):
        if str(data.get("status", "")).lower() == "error" or data.get("error"):
            return {"ok": False, "error": str(data.get("result") or data.get("error") or data.get("message") or "API Error")}
        bal = data.get("balance") or data.get("result") or data.get("credits") or "0"
        return {"ok": True, "balance": str(bal), "raw": data}
    return {"ok": True, "balance": str(data), "raw": data}


def get_services(timeout: int = 25) -> dict[str, Any]:
    """Fetch SICKW services & prices list."""
    res = _http_get({"action": "services", "format": "json"}, timeout=timeout)
    if not res.get("ok"):
        return res
    data = res.get("data")
    if isinstance(data, dict) and (str(data.get("status", "")).lower() == "error" or data.get("error")):
        return {"ok": False, "error": str(data.get("result") or data.get("error") or "API Error")}

    items: list[dict[str, Any]] = []
    raw_list: Any = data
    if isinstance(data, dict):
        raw_list = None
        for k in ("Service List", "service list", "services", "result", "data"):
            if k in data and data[k] is not None:
                raw_list = data[k]
                break
        if raw_list is None:
            # Case-insensitive fallback or first list value in dict
            lower_map = {str(k).lower(): v for k, v in data.items()}
            for k in ("service list", "services", "result", "data"):
                if k in lower_map and lower_map[k] is not None:
                    raw_list = lower_map[k]
                    break
        if raw_list is None:
            vals = [v for v in data.values() if isinstance(v, list)]
            raw_list = vals[0] if len(vals) == 1 else data

    if isinstance(raw_list, list):
        for row in raw_list:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("service") or row.get("id") or row.get("service_id") or "").strip()
            name = str(row.get("name") or row.get("service_name") or row.get("title") or "").strip()
            if not sid or not name:
                continue
            try:
                price = float(str(row.get("price") or row.get("cost") or "0").replace("$", "").strip() or 0)
            except Exception:
                price = 0.0
            items.append({
                "service_id": sid,
                "service_name": name,
                "provider_price": price,
            })
    elif isinstance(raw_list, dict):
        for sid, row in raw_list.items():
            if isinstance(row, dict):
                name = str(row.get("name") or row.get("service_name") or "").strip()
                try:
                    price = float(str(row.get("price") or "0").replace("$", "").strip() or 0)
                except Exception:
                    price = 0.0
            else:
                name = str(row)
                price = 0.0
            if sid and name:
                items.append({
                    "service_id": str(sid).strip(),
                    "service_name": name,
                    "provider_price": price,
                })

    return {"ok": True, "services": items, "count": len(items)}


def check_imei(imei: str, service_id: str, timeout: int = 35) -> dict[str, Any]:
    """Run an IMEI/Serial check via SICKW Web API (GET)."""
    clean_imei = re.sub(r"\s+", "", str(imei or "").strip())
    if not clean_imei or len(clean_imei) < 5 or len(clean_imei) > 50:
        return {"ok": False, "error": "Invalid IMEI or Serial number"}

    res = _http_get(
        {
            "format": "json",
            "imei": clean_imei,
            "service": str(service_id).strip(),
        },
        timeout=timeout,
    )
    if not res.get("ok"):
        return res

    data = res.get("data")
    if isinstance(data, dict):
        status = str(data.get("status") or "").strip().lower()
        raw_result = str(data.get("result") or data.get("message") or data.get("error") or "")
        clean_text = _clean_html_result(raw_result)
        if status == "error" or (not status and data.get("error")):
            return {
                "ok": False,
                "error": clean_text or str(data.get("error") or "SICKW check failed"),
                "raw": data,
            }
        return {
            "ok": True,
            "status": status or "success",
            "result_text": clean_text or str(raw_result),
            "result_html": raw_result,
            "sickw_id": str(data.get("id") or ""),
            "price": str(data.get("price") or ""),
            "imei": str(data.get("imei") or clean_imei),
            "raw": data,
        }

    text = _clean_html_result(str(data or ""))
    if text.lower().startswith("error"):
        return {"ok": False, "error": text}
    return {
        "ok": True,
        "status": "success",
        "result_text": text,
        "result_html": str(data or ""),
        "sickw_id": "",
        "price": "",
        "imei": clean_imei,
    }
