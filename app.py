"""ASGI entry point for Vercel and other hosts that expect ``app`` at the repo root."""

from risk_intel.api import create_app

app = create_app()