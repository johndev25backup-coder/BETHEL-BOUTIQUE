
"""
SMS delivery for Bethel Boutique.

Primary provider: Africa's Talking (widely used in Uganda/East Africa).
Credentials are read from app config / environment variables only.
Never hardcode API keys.

Required env (production):
  AT_USERNAME      – Africa's Talking username (or "sandbox")
  AT_API_KEY       – API key from the AT dashboard
  AT_ENVIRONMENT   – "sandbox" | "production"
Optional:
  AT_SENDER_ID     – approved short code / sender name (production)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import requests
from flask import current_app

logger = logging.getLogger(__name__)


@dataclass
class SmsResult:
    success: bool
    provider: str = "africastalking"
    message_id: Optional[str] = None
    status: Optional[str] = None
    error: Optional[str] = None
    raw: Optional[dict] = None


def is_sms_configured() -> bool:
    """True when AT credentials are present and non-empty."""
    username = (current_app.config.get("AT_USERNAME") or "").strip()
    api_key = (current_app.config.get("AT_API_KEY") or "").strip()
    return bool(username and api_key)


def _at_base_url() -> str:
    env = (current_app.config.get("AT_ENVIRONMENT") or "sandbox").strip().lower()
    if env == "production":
        return "https://api.africastalking.com"
    return "https://api.sandbox.africastalking.com"


def send_sms(to_phone: str, message: str) -> SmsResult:
    """
    Send an SMS via Africa's Talking.

    `to_phone` must be digits only in international form without leading +,
    e.g. 256700999888. The function prefixes +.
    """
    if not is_sms_configured():
        return SmsResult(
            success=False,
            error="SMS is not configured. Set AT_USERNAME, AT_API_KEY, and AT_ENVIRONMENT.",
        )

    username = current_app.config["AT_USERNAME"].strip()
    api_key = current_app.config["AT_API_KEY"].strip()
    sender_id = (current_app.config.get("AT_SENDER_ID") or "").strip()

    phone = (to_phone or "").strip().lstrip("+")
    if not phone.isdigit() or len(phone) < 10:
        return SmsResult(success=False, error="invalid phone number")

    payload = {
        "username": username,
        "to": f"+{phone}",
        "message": message,
    }
    if sender_id:
        payload["from"] = sender_id

    url = f"{_at_base_url()}/version1/messaging"
    headers = {
        "apiKey": api_key,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }

    try:
        resp = requests.post(url, data=payload, headers=headers, timeout=15)
    except requests.RequestException as exc:
        logger.exception("Africa's Talking request failed")
        return SmsResult(success=False, error=f"network error: {exc}")

    try:
        body = resp.json()
    except ValueError:
        body = {"raw_text": resp.text}

    if resp.status_code not in (200, 201):
        err = (
            body.get("errorMessage")
            or body.get("message")
            or body.get("raw_text")
            or f"HTTP {resp.status_code}"
        )
        logger.warning("Africa's Talking error: %s", err)
        return SmsResult(success=False, error=str(err), raw=body if isinstance(body, dict) else None)

    # AT success shape: { "SMSMessageData": { "Recipients": [ { "statusCode": 101, "messageId": "...", "status": "Success" } ] } }
    message_id = None
    status = None
    try:
        recipients = (body.get("SMSMessageData") or {}).get("Recipients") or []
        if recipients:
            first = recipients[0]
            message_id = first.get("messageId")
            status = first.get("status")
            status_code = first.get("statusCode")
            # 100–199 generally mean accepted / queued
            if status_code is not None and int(status_code) >= 400:
                return SmsResult(
                    success=False,
                    error=first.get("status") or f"statusCode {status_code}",
                    message_id=message_id,
                    status=status,
                    raw=body,
                )
    except (TypeError, ValueError, KeyError):
        pass

    return SmsResult(
        success=True,
        message_id=message_id,
        status=status or "Success",
        raw=body if isinstance(body, dict) else None,
    )


def send_otp_sms(phone: str, code: str, ttl_minutes: int = 5) -> SmsResult:
    """Send a verification OTP SMS."""
    message = (
        f"Your Bethel Boutique verification code is {code}. "
        f"Valid for {ttl_minutes} minutes. Do not share this code."
    )
    return send_sms(phone, message)


def send_order_notification(phone: str, order_id: int, total: float, currency: str = "UGX") -> SmsResult:
    """Notify customer that an order was placed / paid."""
    message = (
        f"Bethel Boutique: Order #{order_id} confirmed. "
        f"Total {currency} {total:,.0f}. Thank you for shopping with us."
    )
    return send_sms(phone, message)
