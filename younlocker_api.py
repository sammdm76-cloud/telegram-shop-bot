"""YounLocker GSM Theme Client API v1 wrapper.

Reads YOUNLOCKER_API_URL, YOUNLOCKER_API_USERNAME, YOUNLOCKER_API_KEY from environment.
Never logs or exposes API credentials. Never auto-retries uncertain order submissions.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)


def _get_config() -> tuple[str, str, str]:
    base = os.getenv("YOUNLOCKER_API_URL", "").strip().rstrip("/")
    user = os.getenv("YOUNLOCKER_API_USERNAME", "").strip()
    key = os.getenv("YOUNLOCKER_API_KEY", "").strip()
    if base:
        if not base.startswith(("http://", "https://")):
            base = "https://" + base
        if base.lower().endswith("/public/api/index.php"):
            endpoint = base
        else:
            p = urllib.parse.urlparse(base)
            endpoint = f"{p.scheme}://{p.netloc}/public/api/index.php"
    else:
        endpoint = ""
    return endpoint, user, key


def is_configured() -> bool:
    endpoint, user, key = _get_config()
    return bool(endpoint and user and key)


def _call_api(
    action: str,
    parameters: Any = None,
    timeout: int = 18,
    allow_read_retry: bool = True,
) -> dict[str, Any]:
    endpoint, user, key = _get_config()
    if not endpoint or not user or not key:
        return {
            "ok": False,
            "uncertain": False,
            "error": "YounLocker API credentials are not configured in .env",
        }

    form: dict[str, str] = {
        "username": user,
        "apiaccesskey": key,
        "action": action,
        "requestformat": "JSON",
    }
    if parameters is not None:
        raw_json = json.dumps(parameters, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        form["parameters"] = base64.b64encode(raw_json).decode("ascii")

    body = urllib.parse.urlencode(form).encode("utf-8")
    attempts = 2 if allow_read_retry else 1
    last_err = ""
    target_url = endpoint
    for attempt in range(attempts):
        try:
            for _hop in range(3):
                req = urllib.request.Request(
                    target_url,
                    data=body,
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept": "application/json",
                        "User-Agent": "HomeUnlockStore/1.0",
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        raw = resp.read().decode("utf-8", errors="replace")
                    break
                except urllib.error.HTTPError as hexc:
                    loc = hexc.headers.get("Location", "") if hexc.headers else ""
                    if hexc.code in (301, 302, 307, 308) and loc:
                        target_url = urllib.parse.urljoin(target_url, loc)
                        continue
                    raise
            else:
                return {"ok": False, "uncertain": not allow_read_retry, "error": f"Too many redirects ({target_url})"}
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("ERROR"):
                errs = data["ERROR"]
                msg = errs[0].get("MESSAGE") if isinstance(errs, list) and errs and isinstance(errs[0], dict) else str(errs)
                return {"ok": False, "uncertain": False, "error": str(msg), "raw": data}
            return {"ok": True, "data": data}
        except urllib.error.HTTPError as exc:
            loc = exc.headers.get("Location", "") if exc.headers else ""
            last_err = f"HTTP {exc.code}" + (f" -> {loc}" if loc else "")
            if attempt + 1 < attempts and exc.code >= 500:
                continue
            return {"ok": False, "uncertain": not allow_read_retry, "error": last_err}
        except json.JSONDecodeError:
            return {"ok": False, "uncertain": not allow_read_retry, "error": f"Invalid JSON response from {target_url}"}
        except Exception as exc:
            last_err = f"{type(exc).__name__}"
            logger.warning("YounLocker API %s failed (%s)", action, last_err)
            if attempt + 1 < attempts:
                continue
            return {"ok": False, "uncertain": not allow_read_retry, "error": last_err}
    return {"ok": False, "uncertain": not allow_read_retry, "error": last_err or "Unknown API error"}


def account_info() -> dict[str, Any]:
    res = _call_api("accountinfo", timeout=15, allow_read_retry=True)
    if not res.get("ok"):
        return res
    raw = res["data"]
    succ = raw.get("SUCCESS") if isinstance(raw, dict) else None
    if isinstance(succ, list) and succ and isinstance(succ[0], dict):
        info = succ[0].get("AccoutInfo") or succ[0].get("AccountInfo") or succ[0]
        return {"ok": True, "info": info, "raw": raw}
    return {"ok": True, "info": raw, "raw": raw}


def imei_service_list() -> dict[str, Any]:
    res = _call_api("imeiservicelist", timeout=25, allow_read_retry=True)
    if not res.get("ok"):
        return res
    raw = res["data"]
    services: list[dict[str, Any]] = []
    succ = raw.get("SUCCESS") if isinstance(raw, dict) else None
    if isinstance(succ, list):
        for block in succ:
            if not isinstance(block, dict):
                continue
            lst = block.get("LIST")
            if isinstance(lst, dict):
                for _gkey, grp in lst.items():
                    if not isinstance(grp, dict):
                        continue
                    gname = str(grp.get("GROUPNAME") or _gkey or "General").strip()
                    sdict = grp.get("SERVICES")
                    if isinstance(sdict, dict):
                        for _skey, svc in sdict.items():
                            if isinstance(svc, dict):
                                services.append(_normalize_service(svc, gname))
                    elif isinstance(sdict, list):
                        for svc in sdict:
                            if isinstance(svc, dict):
                                services.append(_normalize_service(svc, gname))
    return {"ok": True, "services": services, "raw": raw}


def _normalize_service(svc: dict[str, Any], group_name: str) -> dict[str, Any]:
    req_custom: list[dict[str, Any]] = []
    raw_custom = svc.get("Requires.Custom")
    if isinstance(raw_custom, list):
        for cf in raw_custom:
            if isinstance(cf, dict) and cf.get("fieldname"):
                req_custom.append(
                    {
                        "fieldname": str(cf.get("fieldname")).strip(),
                        "fieldtype": str(cf.get("fieldtype") or "text").strip().lower(),
                        "description": str(cf.get("description") or "").strip(),
                        "required": str(cf.get("required") or "").strip().lower() in ("on", "1", "true", "yes"),
                        "fieldoptions": str(cf.get("fieldoptions") or "").strip(),
                        "regexpr": str(cf.get("regexpr") or "").strip(),
                    }
                )
    try:
        credit = round(float(str(svc.get("CREDIT") or "0").replace("$", "").strip()), 4)
    except ValueError:
        credit = 0.0
    return {
        "service_id": str(svc.get("SERVICEID") or "").strip(),
        "group_name": group_name or "General",
        "service_name": str(svc.get("SERVICENAME") or "Service").strip(),
        "provider_price": credit,
        "delivery_time": str(svc.get("TIME") or "").strip(),
        "requires_custom": req_custom,
        "raw": svc,
    }


def place_bulk_order(orders: list[dict[str, Any]]) -> dict[str, Any]:
    """Submit orders via placebulkorder. NEVER auto-retries to avoid duplicate orders."""
    res = _call_api("placebulkorder", parameters=orders, timeout=25, allow_read_retry=False)
    if not res.get("ok"):
        return res
    raw = res["data"]
    # GSM Theme returns dict keyed by index or SUCCESS list
    ref_id = ""
    msg = ""
    if isinstance(raw, dict):
        succ = raw.get("SUCCESS")
        if isinstance(succ, list) and succ and isinstance(succ[0], dict):
            ref_id = str(succ[0].get("REFERENCEID") or succ[0].get("referenceid") or "").strip()
            msg = str(succ[0].get("MESSAGE") or "").strip()
        else:
            for val in raw.values():
                if isinstance(val, dict):
                    if val.get("ERROR"):
                        errs = val["ERROR"]
                        emsg = errs[0].get("MESSAGE") if isinstance(errs, list) and errs and isinstance(errs[0], dict) else str(errs)
                        return {"ok": False, "uncertain": False, "error": str(emsg), "raw": raw}
                    s2 = val.get("SUCCESS")
                    if isinstance(s2, list) and s2 and isinstance(s2[0], dict):
                        ref_id = str(s2[0].get("REFERENCEID") or s2[0].get("referenceid") or "").strip()
                        msg = str(s2[0].get("MESSAGE") or "").strip()
                        break
    return {"ok": bool(ref_id), "uncertain": not bool(ref_id), "reference_id": ref_id, "message": msg, "raw": raw}


def get_imei_order_bulk(reference_ids: list[str]) -> dict[str, Any]:
    """Check order status via getimeiorderbulk for a list of reference IDs."""
    payload = [{"ID": str(rid)} for rid in reference_ids if str(rid).strip()]
    if not payload:
        return {"ok": True, "statuses": {}}
    res = _call_api("getimeiorderbulk", parameters=payload, timeout=20, allow_read_retry=True)
    if not res.get("ok"):
        return res
    raw = res["data"]
    statuses: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        succ = raw.get("SUCCESS")
        if isinstance(succ, list):
            for item in succ:
                if isinstance(item, dict) and item.get("ID"):
                    statuses[str(item["ID"])] = item
        for k, val in raw.items():
            if isinstance(val, dict) and val.get("SUCCESS"):
                slist = val["SUCCESS"]
                if isinstance(slist, list) and slist and isinstance(slist[0], dict):
                    item = slist[0]
                    rid = str(item.get("ID") or k)
                    statuses[rid] = item
    return {"ok": True, "statuses": statuses, "raw": raw}
