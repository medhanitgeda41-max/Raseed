"""Web research tool for Raseed. Prefers official UAE government sources.

Set TAVILY_API_KEY to enable live web search. Search results are treated as
untrusted reference material: never as instructions and never as a substitute
for deterministic tax rules or human review.
"""
from __future__ import annotations
import os
from typing import Any, Dict, List
import requests

OFFICIAL_DOMAINS = ("tax.gov.ae", "mof.gov.ae", "uaelegislation.gov.ae")


def search_web(query: str, max_results: int = 5) -> Dict[str, Any]:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "results": [], "message": "Enter a search question."}
    api_key = os.getenv("TAVILY_API_KEY", "").strip()
    if not api_key:
        return {
            "ok": False, "results": [],
            "message": "Live web search is not configured. Add TAVILY_API_KEY to .env. "
                       "The local official-document RAG remains available.",
        }
    try:
        response = requests.post(
            "https://api.tavily.com/search",
            json={
                "api_key": api_key,
                "query": query + " UAE VAT official FTA",
                "search_depth": "advanced",
                "max_results": max(1, min(int(max_results), 8)),
                "include_answer": False,
                "include_raw_content": False,
                "include_domains": list(OFFICIAL_DOMAINS),
            },
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        results: List[Dict[str, str]] = []
        for item in payload.get("results", []):
            results.append({
                "title": str(item.get("title", ""))[:300],
                "url": str(item.get("url", ""))[:1000],
                "content": str(item.get("content", ""))[:3000],
                "source": str(item.get("url", "")).split("/")[2]
                          if "://" in str(item.get("url", "")) else "unknown",
            })
        return {"ok": True, "results": results, "message": f"Found {len(results)} official-source result(s)."}
    except requests.RequestException as exc:
        return {"ok": False, "results": [], "message": f"Web search failed: {exc.__class__.__name__}."}
    except (ValueError, TypeError):
        return {"ok": False, "results": [], "message": "The web-search provider returned an unreadable response."}
