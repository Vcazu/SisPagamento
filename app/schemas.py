"""Formato dos dados que entram e saem da API (validação)."""
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


def cpf_valido(cpf: str) -> bool:
    if len(cpf) != 11 or len(set(cpf)) == 1:
        return False
    for n in (9, 10):
        soma = sum(int(cpf[i]) * (n + 1 - i) for i in range(n))
        if (soma * 10 % 11) % 10 != int(cpf[n]):
            return False
    return True


class Customer(BaseModel):
    name: str = Field(min_length=2, max_length=120, examples=["Maria Silva"])
    email: EmailStr = Field(examples=["maria@example.com"])
    cpf: str = Field(description="11 dígitos (pontuação é removida)", examples=["11032341882"])

    @model_validator(mode="after")
    def check_cpf(self):
        self.cpf = "".join(c for c in self.cpf if c.isdigit())
        if not cpf_valido(self.cpf):
            raise ValueError("CPF inválido")
        return self


class PaymentCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "amount": "49.90", "description": "Curso de Python",
        "customer": {"name": "Maria Silva", "email": "maria@example.com", "cpf": "11032341882"},
    }]})

    amount: Decimal = Field(gt=0, le=50000, max_digits=8, decimal_places=2, examples=["49.90"])
    description: str = Field(min_length=3, max_length=128, examples=["Curso de Python"])
    customer: Customer


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, json_schema_extra={"examples": [{
        "id": "3f2b8c1e9d4a4b7f8a1c2d3e4f5a6b7c", "status": "PROCESSING", "amount": "49.90",
        "description": "Curso de Python", "customer_name": "Maria Silva",
        "customer_email": "maria@example.com", "document_masked": "*********82",
        "gateway_trade_no": "2026120310293900083",
        "checkout_url": "https://checkout-testv2.pagsmile.com?prepay_id=123456",
        "created_at": "2026-12-03T14:30:00Z", "updated_at": "2026-12-03T14:30:01Z",
    }]})

    id: str
    status: Literal["PENDING", "PROCESSING", "PAID", "FAILED", "CANCELED", "EXPIRED"]
    amount: Decimal
    description: str
    customer_name: str
    customer_email: str
    document_masked: str
    gateway_trade_no: str | None
    checkout_url: str | None
    created_at: datetime
    updated_at: datetime


class PaymentList(BaseModel):
    items: list[PaymentOut]
    total: int


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list | None = None


class ErrorResponse(BaseModel):
    """Formato único de erro de toda a API."""
    error: ErrorBody


def erro_exemplo(code: str, message: str, details=None) -> dict:
    return {"model": ErrorResponse, "content": {"application/json": {
        "example": {"error": {"code": code, "message": message, "details": details}}}}}
