import hashlib
import hmac
import json
import os
import time

os.environ.update(DATABASE_URL="sqlite://", API_KEY="chave-teste", PAGSMILE_SECURITY_KEY="segredo")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import pagsmile
from app.db import Base, get_db
from app.main import app

AUTH = {"X-API-Key": "chave-teste"}
PEDIDO = {"amount": "49.90", "description": "Curso de Python",
          "customer": {"name": "Maria Silva", "email": "maria@example.com", "cpf": "11032341882"}}


@pytest.fixture
def client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    def db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = db
    # Gateway falso: devolve sucesso sem chamar a internet
    monkeypatch.setattr(pagsmile, "create_checkout", lambda *a, **k: {"trade_no": "TN1", "web_url": "https://pay.test/1"})
    yield TestClient(app)
    app.dependency_overrides.clear()


def criar(client, **headers):
    return client.post("/payments", json=PEDIDO, headers={**AUTH, **headers})


def webhook(client, payment_id, status="SUCCESS", assinar=True):
    body = json.dumps({"out_trade_no": payment_id, "trade_no": "TN1", "trade_status": status}).encode()
    headers = {}
    if assinar:
        sig = hmac.new(b"segredo", body, hashlib.sha256).hexdigest()
        headers["Pagsmile-Signature"] = f"t={int(time.time())},v2={sig}"
    return client.post("/webhooks/pagsmile", content=body, headers=headers)


def test_criar_e_consultar(client):
    r = criar(client)
    assert r.status_code == 201
    dados = r.json()
    assert dados["status"] == "PROCESSING" and dados["checkout_url"] == "https://pay.test/1"
    assert dados["document_masked"] == "*********82"
    assert client.get(f"/payments/{dados['id']}", headers=AUTH).json()["id"] == dados["id"]


def test_sem_api_key_401(client):
    assert client.post("/payments", json=PEDIDO).status_code == 401


def test_validacoes_422(client):
    ruim = {**PEDIDO, "amount": "-1"}
    assert client.post("/payments", json=ruim, headers=AUTH).status_code == 422
    ruim = {**PEDIDO, "customer": {**PEDIDO["customer"], "cpf": "11111111111"}}
    assert client.post("/payments", json=ruim, headers=AUTH).status_code == 422


def test_404(client):
    assert client.get("/payments/nao-existe", headers=AUTH).status_code == 404


def test_idempotencia(client):
    a = criar(client, **{"Idempotency-Key": "chave-12345"})
    b = criar(client, **{"Idempotency-Key": "chave-12345"})
    assert (a.status_code, b.status_code) == (201, 200)
    assert a.json()["id"] == b.json()["id"]


def test_gateway_timeout_504_e_fica_pending(client, monkeypatch):
    def falha(*a, **k):
        raise pagsmile.GatewayError("demorou", 504)
    monkeypatch.setattr(pagsmile, "create_checkout", falha)
    assert criar(client).status_code == 504
    assert client.get("/payments?status=PENDING", headers=AUTH).json()["total"] == 1


def test_gateway_recusa_vira_failed(client, monkeypatch):
    def recusa(*a, **k):
        raise pagsmile.GatewayError("recusou", 502, recusado=True)
    monkeypatch.setattr(pagsmile, "create_checkout", recusa)
    assert criar(client).status_code == 502
    assert client.get("/payments?status=FAILED", headers=AUTH).json()["total"] == 1


def test_webhook_marca_pago_e_aceita_reenvio(client):
    pid = criar(client).json()["id"]
    assert webhook(client, pid).text == "success"
    assert webhook(client, pid).text == "success"  # reenvio
    assert client.get(f"/payments/{pid}", headers=AUTH).json()["status"] == "PAID"


def test_webhook_assinatura_invalida(client):
    pid = criar(client).json()["id"]
    assert webhook(client, pid, assinar=False).status_code == 401
    assert client.get(f"/payments/{pid}", headers=AUTH).json()["status"] == "PROCESSING"


def test_pago_nao_volta_atras(client):
    pid = criar(client).json()["id"]
    webhook(client, pid, "SUCCESS")
    webhook(client, pid, "EXPIRED")  # aviso atrasado
    assert client.get(f"/payments/{pid}", headers=AUTH).json()["status"] == "PAID"


def test_listagem_com_filtro(client):
    for _ in range(3):
        criar(client)
    pid = criar(client).json()["id"]
    webhook(client, pid)
    assert client.get("/payments", headers=AUTH).json()["total"] == 4
    assert client.get("/payments?status=PAID", headers=AUTH).json()["total"] == 1
    assert len(client.get("/payments?limit=2", headers=AUTH).json()["items"]) == 2
    assert client.get("/payments?status=XYZ", headers=AUTH).status_code == 422


def test_formato_unico_de_erro(client):
    # 401, 404 e 422 seguem {"error": {"code", "message", "details"}}
    r401 = client.post("/payments", json=PEDIDO)
    r404 = client.get("/payments/nao-existe", headers=AUTH)
    r422 = client.post("/payments", json={**PEDIDO, "amount": "-1"}, headers=AUTH)
    for r, codigo in [(r401, "unauthorized"), (r404, "not_found"), (r422, "validation_error")]:
        assert set(r.json()) == {"error"}
        assert r.json()["error"]["code"] == codigo
    assert r422.json()["error"]["details"][0]["campo"] == "amount"


def test_corrida_da_idempotency_key(client, monkeypatch):
    """Simula duas requisições simultâneas: a checagem inicial não acha nada, mas o banco barra a duplicada."""
    import app.main as main

    original = main.buscar_por_chave
    primeira_chamada = {"feita": False}

    def busca_atrasada(db, chave):
        if not primeira_chamada["feita"]:
            primeira_chamada["feita"] = True
            return None  # "ainda não existia" quando a segunda requisição olhou
        return original(db, chave)

    a = criar(client, **{"Idempotency-Key": "chave-corrida"})
    assert a.status_code == 201
    monkeypatch.setattr(main, "buscar_por_chave", busca_atrasada)
    b = criar(client, **{"Idempotency-Key": "chave-corrida"})
    assert b.status_code == 200 and b.json()["id"] == a.json()["id"]


def test_swagger_tem_exemplos(client):
    spec = client.get("/openapi.json").json()
    post = spec["paths"]["/payments"]["post"]
    assert post["responses"]["502"]["content"]["application/json"]["example"]["error"]["code"] == "gateway_error"
    assert "examples" in spec["components"]["schemas"]["PaymentCreate"]
    assert "examples" in spec["components"]["schemas"]["PaymentOut"]
