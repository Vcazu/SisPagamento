"""Rotas da API de pagamentos Pix (Pagsmile sandbox)."""
import hmac
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import APIKeyHeader
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import pagsmile
from app.config import get_settings
from app.db import Base, Payment, engine, get_db
from app.schemas import PaymentCreate, PaymentList, PaymentOut, erro_exemplo

logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","msg":"%(message)s"}')
log = logging.getLogger("payments")

# ---- Estados do pagamento: de qual estado para quais é permitido ir ----------
FINAIS = {"PAID", "FAILED", "CANCELED", "EXPIRED"}
TRANSICOES = {"PENDING": {"PROCESSING"} | FINAIS, "PROCESSING": FINAIS}
# status da Pagsmile -> status nosso
STATUS_PAGSMILE = {"PROCESSING": "PROCESSING", "SUCCESS": "PAID", "REFUSED": "FAILED",
                   "CANCEL": "CANCELED", "EXPIRED": "EXPIRED"}


def mudar_status(payment: Payment, novo: str) -> None:
    """Só muda se a transição for permitida (ex.: PAID nunca volta para outro estado)."""
    if novo == payment.status:
        return
    if novo not in TRANSICOES.get(payment.status, set()):
        log.warning("transição ignorada %s -> %s (pagamento %s)", payment.status, novo, payment.id)
        return
    payment.status = novo


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(
    title="API de Pagamentos Pix (Pagsmile)",
    version="1.0.0",
    description="Cria e consulta pagamentos Pix no sandbox da Pagsmile. Clique em **Authorize** e informe a API_KEY.",
    lifespan=lifespan,
)

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

CODIGOS = {400: "invalid_payload", 401: "unauthorized", 404: "not_found", 502: "gateway_error", 504: "gateway_timeout"}


def resposta_erro(status: int, code: str, message: str, details=None) -> JSONResponse:
    """Toda resposta de erro da API tem o mesmo formato: {"error": {code, message, details}}."""
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "details": details}})


@app.exception_handler(HTTPException)
async def tratar_http(_: Request, exc: HTTPException):
    return resposta_erro(exc.status_code, CODIGOS.get(exc.status_code, "http_error"), str(exc.detail))


@app.exception_handler(RequestValidationError)
async def tratar_validacao(_: Request, exc: RequestValidationError):
    detalhes = [{"campo": ".".join(str(p) for p in e["loc"] if p != "body"), "erro": e["msg"]} for e in exc.errors()]
    return resposta_erro(422, "validation_error", "Dados inválidos", detalhes)



def exigir_api_key(key: str | None = Depends(api_key_header)) -> None:
    if not key or not hmac.compare_digest(key, get_settings().api_key):
        raise HTTPException(401, "Chave de API ausente ou inválida")


ERROS = {
    401: erro_exemplo("unauthorized", "Chave de API ausente ou inválida"),
    422: erro_exemplo("validation_error", "Dados inválidos", [{"campo": "amount", "erro": "Input should be greater than 0"}]),
}


def buscar_por_chave(db: Session, chave: str) -> Payment | None:
    return db.scalar(select(Payment).where(Payment.idempotency_key == chave))


@app.get("/health", tags=["Health"], summary="API no ar?")
def health():
    return {"status": "ok"}


@app.post(
    "/payments", tags=["Payments"], status_code=201, response_model=PaymentOut,
    dependencies=[Depends(exigir_api_key)], summary="Cria um pagamento Pix",
    description="Envie `Idempotency-Key` para evitar cobrança duplicada: repetir a mesma chave devolve o pagamento original (200).",
    responses={200: {"model": PaymentOut, "description": "Pagamento já existente (mesma Idempotency-Key)"}, **ERROS,
               502: erro_exemplo("gateway_error", "O gateway recusou o pagamento"),
               504: erro_exemplo("gateway_timeout", "O gateway demorou para responder")},
)
def criar_pagamento(
    body: PaymentCreate, response: Response, db: Session = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(min_length=8, max_length=128)] = None,
):
    if idempotency_key:
        existente = buscar_por_chave(db, idempotency_key)
        if existente:
            response.status_code = 200
            return existente

    # 1) grava como PENDING antes de falar com o gateway
    payment = Payment(
        idempotency_key=idempotency_key, status="PENDING", amount=body.amount, description=body.description,
        customer_name=body.customer.name, customer_email=str(body.customer.email),
        document_masked="*" * 9 + body.customer.cpf[-2:],
    )
    db.add(payment)
    try:
        db.commit()
    except IntegrityError:
        # Duas requisições simultâneas com a mesma chave: o banco barrou a segunda.
        db.rollback()
        existente = buscar_por_chave(db, idempotency_key) if idempotency_key else None
        if not existente:
            raise
        response.status_code = 200
        return existente

    # 2) pede o link de pagamento à Pagsmile
    try:
        data = pagsmile.create_checkout(
            payment.id, body.amount, body.description, body.customer.name,
            str(body.customer.email), body.customer.cpf,
        )
    except pagsmile.GatewayError as erro:
        if erro.recusado:
            payment.status = "FAILED"  # gateway disse não: pagamento falhou
            db.commit()
        raise HTTPException(erro.status_code, erro.message)

    # 3) guarda o retorno e marca como PROCESSING
    payment.gateway_trade_no = data.get("trade_no")
    payment.checkout_url = data.get("web_url")
    mudar_status(payment, "PROCESSING")
    db.commit()
    return payment


@app.get("/payments", tags=["Payments"], response_model=PaymentList, dependencies=[Depends(exigir_api_key)],
         summary="Lista pagamentos (filtros e paginação)", responses=ERROS)
def listar_pagamentos(
    db: Session = Depends(get_db),
    status: Annotated[str | None, Query(pattern="^(PENDING|PROCESSING|PAID|FAILED|CANCELED|EXPIRED)$")] = None,
    created_from: datetime | None = None, created_to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20, offset: Annotated[int, Query(ge=0)] = 0,
):
    query = select(Payment)
    if status:
        query = query.where(Payment.status == status)
    if created_from:
        query = query.where(Payment.created_at >= created_from)
    if created_to:
        query = query.where(Payment.created_at <= created_to)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.scalars(query.order_by(Payment.created_at.desc()).limit(limit).offset(offset)).all()
    return {"items": items, "total": total}


@app.get("/payments/{payment_id}", tags=["Payments"], response_model=PaymentOut,
         dependencies=[Depends(exigir_api_key)], summary="Consulta um pagamento",
         responses={**ERROS, 404: erro_exemplo("not_found", "Pagamento não encontrado")})
def consultar_pagamento(payment_id: str, db: Session = Depends(get_db)):
    payment = db.get(Payment, payment_id)
    if not payment:
        raise HTTPException(404, "Pagamento não encontrado")
    return payment


@app.post("/webhooks/pagsmile", tags=["Webhooks"], response_class=PlainTextResponse,
          summary="Recebe avisos da Pagsmile",
          description="Valida o header `Pagsmile-Signature` e atualiza o status. Reenvios são seguros: repetir o mesmo status não altera nada.",
          responses={200: {"content": {"text/plain": {"example": "success"}}, "description": "Aviso aceito"},
                     400: erro_exemplo("invalid_payload", "Corpo inválido"),
                     401: erro_exemplo("unauthorized", "Assinatura inválida")})
async def webhook_pagsmile(request: Request, db: Session = Depends(get_db),
                           pagsmile_signature: Annotated[str | None, Header()] = None):
    raw = await request.body()  # corpo original: a assinatura é calculada sobre ele
    if not pagsmile.assinatura_valida(raw, pagsmile_signature):
        raise HTTPException(401, "Assinatura inválida")
    try:
        dados = json.loads(raw)
        payment_id, status_gateway = dados["out_trade_no"], dados["trade_status"]
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Corpo inválido")

    payment = db.get(Payment, payment_id)
    novo = STATUS_PAGSMILE.get(status_gateway)
    if payment and novo:
        if not payment.gateway_trade_no:
            payment.gateway_trade_no = dados.get("trade_no")
        mudar_status(payment, novo)
        db.commit()
    return PlainTextResponse("success")  # a Pagsmile exige "success" para parar de reenviar
