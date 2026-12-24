"""Renew ChatGPT sign-ins before they end, off the event loop.

``resolve_runtime_credentials`` is synchronous and is called from ``async``
code all over the app. If it renewed the sign-in itself, a slow OpenAI sign-in
server would stop every request. This loop renews early instead, so that those
calls find a valid access token.
"""
from __future__ import annotations

import asyncio
import logging

from src import chatgpt_subscription as subscription
from src.provider_wait import provider_wait

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60


async def renew_due_sign_ins() -> None:
    """Renew every stored sign-in that ends soon."""
    for auth_id, owner in await asyncio.to_thread(subscription.sign_ins_due_for_renewal):
        try:
            await provider_wait(
                subscription.resolve_runtime_credentials, auth_id, owner=owner, renew_early=True)
        except Exception as exc:
            logger.warning("ChatGPT sign-in renewal failed, will retry: %s", type(exc).__name__)


async def renewal_loop() -> None:
    while True:
        try:
            await renew_due_sign_ins()
        except Exception:
            logger.exception("ChatGPT sign-in renewal check failed")
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
