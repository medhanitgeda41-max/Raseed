"""AI second reader for invoices (Groq / Gemini via llm_client), used only when the rules can't finish.

The AI never has the last word. Its answer is accepted only when:
  * every amount it gives actually appears in the document text (no invented numbers),
  * net + VAT = total and VAT is 5% of net (or 0 for zero-rated / exempt),
  * the invoice number it gives appears in the document,
  * the company has not switched on "Local AI only".
TRNs and IBANs are masked by llm_client before the text leaves the server.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

from ingest.invoice_reader import _NUM, parse_date, to_number

_PROMPT = (
    "You read UAE tax invoices. From the invoice text below, return ONLY a JSON object with these keys:\n"
    '{"invoice_number": str|null, "date": "YYYY-MM-DD"|null, "supplier_name": str|null, '
    '"net": number|null, "vat": number|null, "total": number|null}\n'
    "Rules: net = amount before VAT for the WHOLE invoice (not one line item); vat = total VAT; total = amount "
    "including VAT. If the invoice shows a discount, net is after the discount. Ignore 'paid' and 'balance due'. "
    "Dates on UAE invoices are day-first (05/07/2026 = 5 July 2026). Copy numbers exactly as printed. "
    "Use null when a value is not on the invoice. No explanation, JSON only.\n\nINVOICE TEXT:\n"
)


def _amounts_in(text: str) -> set:
    out = set()
    for raw in re.findall(_NUM, text or ""):
        v = to_number(raw)
        if v is not None:
            out.add(round(abs(v), 2))
    return out


def _json_from(reply: str) -> Optional[Dict[str, Any]]:
    m = re.search(r"\{.*\}", reply or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def ai_read_invoice(text: str, local_ai_only: bool = False, timeout_s: float = 20.0) -> Optional[Dict[str, Any]]:
    """Ask the cloud AI for the invoice fields and return them only if they pass every check."""
    if local_ai_only or not (text or "").strip():
        return None
    import concurrent.futures as _cf
    from llm_client import ask
    pool = _cf.ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(ask, [{"role": "user", "content": _PROMPT + text[:6000]}],
                          None, "You extract data from documents and answer with JSON only.")
        resp = fut.result(timeout=timeout_s)          # never let an upload hang on a slow AI
    except Exception:
        return None
    finally:
        pool.shutdown(wait=False)
    if getattr(resp, "is_offline_fallback", False):
        return None
    data = _json_from(getattr(resp, "content", "") or "")
    if not data:
        return None
    net, vat, tot = (to_number(data.get(k)) for k in ("net", "vat", "total"))
    if None in (net, vat, tot) or tot <= 0:
        return None
    net, vat, tot = round(abs(net), 2), round(abs(vat), 2), round(abs(tot), 2)
    on_page = _amounts_in(text)
    if not all(any(abs(x - y) <= 0.02 for y in on_page) for x in (net, tot) + ((vat,) if vat else ())):
        return None                                    # a number that isn't on the invoice: reject
    if abs(net + vat - tot) > max(1.0, 0.005 * tot):
        return None
    if vat and net and not (0.045 <= vat / net <= 0.055):
        return None
    num = data.get("invoice_number")
    if num and re.sub(r"\W", "", str(num)).lower() not in re.sub(r"\W", "", text).lower():
        num = None                                     # not printed on the invoice: don't trust it
    d = parse_date(str(data.get("date") or "")) if data.get("date") else None
    return {"invoice_number": num, "date": d, "supplier_name": data.get("supplier_name"),
            "taxable_amount": net, "vat_amount": vat, "total": tot,
            "provider": getattr(resp, "provider", "cloud AI")}
