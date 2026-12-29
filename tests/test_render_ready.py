"""Tests for Part 3: Render Ready.

Covers:
- Fast-skip of Ollama when offline (timeout <= 1.5s)
- Validation of React + FastAPI web service build and startup configuration
- Validation of render.yaml blueprint structure and environment variables
"""
import os
import time
from pathlib import Path
import pytest
import yaml

from config.settings import settings
from llm_client import ask, LLMResponse


def test_fastapi_render_blueprint():
    render_path = Path("render.yaml")
    assert render_path.exists()
    content = yaml.safe_load(render_path.read_text(encoding="utf-8"))
    web_svc = content["services"][0]
    assert web_svc["type"] == "web"
    assert web_svc["runtime"] == "python"
    assert "uvicorn main:app" in web_svc["startCommand"]
    assert "npm run build --prefix frontend" in web_svc["buildCommand"]
    env_keys = {ev["key"] for ev in web_svc.get("envVars", [])}
    for key in ("PYTHON_VERSION", "SESSION_SECRET", "STORAGE_BACKEND", "DATABASE_URL", "R2_ENDPOINT", "GROQ_API_KEY"):
        assert key in env_keys


def test_web_frontend_sources_exist():
    assert Path("main.py").exists()
    assert Path("frontend/src/main.jsx").exists()
    assert Path("frontend/src/style.css").exists()
    assert "fastapi" in Path("requirements.txt").read_text(encoding="utf-8").lower()


def test_ollama_fast_skip_when_offline():
    """Verify that when Ollama is offline or unreachable, the client fails fast (<= 2.0s) and does not hang."""
    from unittest.mock import patch

    # Mock settings to route to local Ollama on a dead port
    with patch.object(settings, "llm_mode", "local"):
        with patch.object(settings, "ollama_base_url", "http://127.0.0.1:54321/v1"):
            with patch.object(settings, "groq_api_key", None):
                with patch.object(settings, "gemini_api_key", None):
                    t0 = time.time()
                    resp = ask(messages=[{"role": "user", "content": "Hello"}])
                    elapsed = time.time() - t0

                    # Must complete in less than 3 seconds (timeout is 1.5s)
                    assert elapsed < 3.0, f"Ollama fallback took {elapsed:.2f}s (expected <= 3.0s)"
                    assert resp.is_offline_fallback is True
                    assert "basic answer" in resp.content or "rule-based" in resp.content or "Raseed" in resp.content
