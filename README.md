# API de Pagamentos Pix (Pagsmile sandbox)

API REST simples para **criar e consultar pagamentos Pix** usando o **sandbox da Pagsmile**. Feita para o desafio técnico de Desenvolvedor Back-end Júnior (cenário: loja de produtos digitais).

## Tecnologias
Python 3.12 · FastAPI (Swagger automático) · SQLAlchemy · PostgreSQL (Docker) ou SQLite (local) · httpx · pytest

## Organização do código
```
app/
  main.py       rotas, autenticação e regras de estado do pagamento
  schemas.py    validação dos dados (inclui CPF)
  pagsmile.py   integração com a Pagsmile + validação da assinatura do webhook
  db.py         conexão e tabela de pagamentos
  config.py     variáveis de ambiente
tests/test_api.py
```

## Integração escolhida: Pagsmile (Payin, sandbox)
```
Cliente --POST /payments--> API (grava PENDING)
API --POST /trade/create (method=PIX)--> Pagsmile
API <-- trade_no + web_url -- (status PROCESSING, devolve checkout_url)
Cliente abre a checkout_url e paga o Pix
Pagsmile --POST /webhooks/pagsmile (assinado)--> API (status PAID)
```
- Autenticação no gateway: `Authorization: Basic base64(app_id:security_key)`.
- O `id` do pagamento é enviado como `out_trade_no`.
- Status: `PROCESSING→PROCESSING`, `SUCCESS→PAID`, `REFUSED→FAILED`, `CANCEL→CANCELED`, `EXPIRED→EXPIRED`.
- Estados: `PENDING → PROCESSING → PAID | FAILED | CANCELED | EXPIRED`. Estados finais não voltam atrás.
- Erros do gateway: timeout → `504`; indisponível/resposta inválida → `502` (pagamento fica `PENDING`); recusado → `502` (pagamento vira `FAILED`).
- Webhook: valida o header `Pagsmile-Signature` (HMAC-SHA256 do corpo com a security key) e responde `success`. Reenvios são seguros.
- Idempotência: `Idempotency-Key` repetida devolve o pagamento original (200). Se duas requisições chegarem ao mesmo tempo, o índice único do banco barra a segunda e a API devolve o original.

## Endpoints
| Método | Rota | Descrição |
|---|---|---|
| POST | `/payments` | Cria pagamento (aceita header `Idempotency-Key`) |
| GET | `/payments` | Lista com filtros `status`, `created_from`, `created_to`, `limit`, `offset` |
| GET | `/payments/{id}` | Consulta um pagamento |
| POST | `/webhooks/pagsmile` | Recebe avisos da Pagsmile |
| GET | `/health` | Verifica se a API está no ar |

Rotas de pagamento exigem o header `X-API-Key`. Códigos usados: 200, 201, 400, 401, 404, 422, 502, 504.

**Formato único de erro** (todos os códigos acima):
```json
{"error": {"code": "validation_error", "message": "Dados inválidos", "details": [{"campo": "amount", "erro": "..."}]}}
```

## Como executar
1. Crie uma conta no sandbox da Pagsmile e pegue seu `app_id` e `security_key`.
2. `cp .env.example .env` e preencha os valores.

**Docker (PostgreSQL):**
```bash
docker compose up --build
```
**Local (SQLite):**
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
As tabelas são criadas automaticamente ao iniciar.

## Swagger UI
**http://localhost:8000/docs** — clique em *Authorize*, informe a `API_KEY` do `.env` e teste os endpoints.

Para o webhook funcionar localmente, exponha a API com ngrok e coloque a URL em `PUBLIC_BASE_URL`.

## Testes
```bash
pytest -q
```

## Segurança
Credenciais só em variáveis de ambiente (`.env` está no `.gitignore`) · `X-API-Key` · webhook assinado · CPF validado e salvo **mascarado** · mensagens do gateway não são repassadas ao cliente.

## Uso de Inteligência Artificial
> **[PREENCHA com suas palavras antes de enviar.]**
- Ferramenta: Claude (Anthropic).
- Onde foi usada: definição de escopo, leitura da documentação da Pagsmile, geração inicial do código e dos testes, README.
- Como revisei e testei: *(descreva o que você realmente fez: leu o código, rodou os testes, fez um pagamento no sandbox...)*
