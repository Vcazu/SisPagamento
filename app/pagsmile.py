"""Integração com a Pagsmile (sandbox). Docs: https://docs.pagsmile.com/reference/payin"""
import base64
import hashlib
import hmac
import time
from datetime import datetime, timezone

import httpx

from app.config import get_settings


class GatewayError(Exception):
    """Falha ao falar com a Pagsmile. status_code já é o HTTP que devolvemos ao cliente."""

    def __init__(self, message: str, status_code: int = 502, recusado: bool = False):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.recusado = recusado  # True = o gateway entendeu o pedido e disse "não"


def create_checkout(payment_id: str, amount, description: str, name: str, email: str, cpf: str) -> dict:
    """Cria o pedido Pix na Pagsmile e devolve {'trade_no': ..., 'web_url': ...}."""
    s = get_settings()
    body = {
        "app_id": s.pagsmile_app_id,
        "out_trade_no": payment_id,  # nosso id = identificador do pedido na Pagsmile
        "method": "PIX",
        "order_currency": "BRL",
        "order_amount": f"{amount:.2f}",
        "subject": description,
        "content": description,
        "trade_type": "WEB",
        "timeout_express": "1d",
        "notify_url": f"{s.public_base_url.rstrip('/')}/webhooks/pagsmile",
        "buyer_id": "buyer_" + hashlib.sha256(cpf.encode()).hexdigest()[:16],
        "regions": ["BRA"],
        "customer": {"name": name, "email": email, "identify": {"type": "CPF", "number": cpf}},
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    }
    token = base64.b64encode(f"{s.pagsmile_app_id}:{s.pagsmile_security_key}".encode()).decode()
    try:
        resp = httpx.post(
            f"{s.pagsmile_base_url}/trade/create", json=body, timeout=10,
            headers={"Authorization": f"Basic {token}"},
        )
    except httpx.TimeoutException:
        raise GatewayError("O gateway demorou para responder", 504)
    except httpx.HTTPError:
        raise GatewayError("Não foi possível falar com o gateway", 502)

    if resp.status_code >= 500:
        raise GatewayError("Gateway indisponível", 502)
    try:
        data = resp.json()
    except ValueError:
        raise GatewayError("Resposta inválida do gateway", 502)
    if data.get("code") != "10000":  # 10000 = sucesso na Pagsmile
        raise GatewayError("O gateway recusou o pagamento", 502, recusado=True)
    return data


def assinatura_valida(raw_body: bytes, header: str | None) -> bool:
    """Confere o header Pagsmile-Signature: 't=<timestamp>,v2=<hmac sha256 do corpo>'."""
    if not header:
        return False
    partes = dict(item.strip().split("=", 1) for item in header.split(",") if "=" in item)
    if "t" not in partes or "v2" not in partes:
        return False
    chave = get_settings().pagsmile_security_key.encode()
    esperado = hmac.new(chave, raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(esperado, partes["v2"]):
        return False
    try:  # rejeita notificações muito antigas (15 min)
        return abs(time.time() - int(partes["t"])) <= 900
    except ValueError:
        return False
