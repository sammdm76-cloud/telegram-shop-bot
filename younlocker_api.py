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
    custom_items: list[Any] = []
    if isinstance(raw_custom, list):
        custom_items = raw_custom
    elif isinstance(raw_custom, dict):
        if raw_custom.get("fieldname"):
            custom_items = [raw_custom]
        else:
            custom_items = [v for v in raw_custom.values() if isinstance(v, dict)]
    for cf in custom_items:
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
        credit = round(float(str(svc.get("CREDIT") or "0").replace("$", "").replace(",", "").strip()), 4)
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


def _extract_ref_or_err(node: Any) -> tuple[str, str, str]:
    """Recursively find (reference_id, message, error_message) in GSM Theme JSON."""
    if isinstance(node, dict):
        if node.get("ERROR"):
            errs = node["ERROR"]
            emsg = errs[0].get("MESSAGE") if isinstance(errs, list) and errs and isinstance(errs[0], dict) else str(errs)
            return "", "", str(emsg)
        for k in ("REFERENCEID", "referenceid", "ReferenceID", "ORDERID", "orderid"):
            if node.get(k):
                return str(node[k]).strip(), str(node.get("MESSAGE") or node.get("message") or "").strip(), ""
        for v in node.values():
            r, m, e = _extract_ref_or_err(v)
            if r or e:
                return r, m, e
    elif isinstance(node, list):
        for item in node:
            r, m, e = _extract_ref_or_err(item)
            if r or e:
                return r, m, e
    return "", "", ""


def place_bulk_order(orders: list[dict[str, Any]]) -> dict[str, Any]:
    """Submit orders via placebulkorder. NEVER auto-retries to avoid duplicate orders."""
    res = _call_api("placebulkorder", parameters=orders, timeout=25, allow_read_retry=False)
    if not res.get("ok"):
        return res
    raw = res["data"]
    ref_id, msg, err_msg = _extract_ref_or_err(raw)
    if err_msg:
        return {"ok": False, "uncertain": False, "error": err_msg, "raw": raw}
    if not ref_id:
        snippet = json.dumps(raw, ensure_ascii=False)[:320] if raw is not None else "empty"
        return {"ok": False, "uncertain": True, "reference_id": "", "message": msg, "error": f"No REFERENCEID in response: {snippet}", "raw": raw}
    return {"ok": True, "uncertain": False, "reference_id": ref_id, "message": msg, "raw": raw}


def get_imei_order_bulk(reference_ids: list[str]) -> dict[str, Any]:
    """Check order status via getimeiorderbulk for a list of reference IDs."""
    clean_ids = [str(rid).strip() for rid in reference_ids if str(rid).strip()]
    if not clean_ids:
        return {"ok": True, "statuses": {}}
    payload = [{"ID": rid} for rid in clean_ids]
    res = _call_api("getimeiorderbulk", parameters=payload, timeout=20, allow_read_retry=True)
    statuses: dict[str, dict[str, Any]] = {}
    raw = res.get("data") if res.get("ok") else None
    if isinstance(raw, dict):
        succ = raw.get("SUCCESS")
        if isinstance(succ, list):
            for idx, item in enumerate(succ):
                if isinstance(item, dict):
                    rid = str(item.get("ID") or item.get("REFERENCEID") or item.get("referenceid") or (clean_ids[idx] if idx < len(clean_ids) else "")).strip()
                    if rid and ("STATUS" in item or "status" in item or "CODE" in item or "code" in item):
                        statuses[rid] = item
        for k, val in raw.items():
            if isinstance(val, dict):
                if val.get("SUCCESS"):
                    slist = val["SUCCESS"]
                    if isinstance(slist, list) and slist and isinstance(slist[0], dict):
                        item = slist[0]
                        fallback_id = clean_ids[int(k)] if (str(k).isdigit() and int(k) < len(clean_ids)) else str(k)
                        rid = str(item.get("ID") or item.get("REFERENCEID") or item.get("referenceid") or fallback_id).strip()
                        if rid:
                            statuses[rid] = item
                elif str(k) in clean_ids and ("STATUS" in val or "status" in val):
                    statuses[str(k)] = val
    missing_ids = [rid for rid in clean_ids if rid not in statuses]
    if missing_ids:
        for rid in missing_ids[:5]:
            res_single = _call_api("getimeiorder", parameters={"ID": rid}, timeout=15, allow_read_retry=True)
            if res_single.get("ok") and isinstance(res_single.get("data"), dict):
                s_succ = res_single["data"].get("SUCCESS")
                if isinstance(s_succ, list) and s_succ and isinstance(s_succ[0], dict):
                    statuses[rid] = s_succ[0]
    if not res.get("ok") and not statuses:
        return res
    return {"ok": True, "statuses": statuses, "raw": raw}
