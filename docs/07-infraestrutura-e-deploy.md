# 7. Infraestrutura e Deploy

## Ambientes e Arquivos de Configuração

- `env.develop.wefinanceiro` — Ambiente de desenvolvimento local.
- `env.homolog.wefinanceiro` — Ambiente de homologação (`192.168.0.59`).
- `env.prod.wefinanceiro` — Ambiente de produção.

Esses arquivos contêm senhas e **não entram no Git**. O repositório guarda apenas os modelos `env.<ambiente>.wefinanceiro.example`. Tokens e senhas de servidor ficam somente no `.env` local, também ignorado.

## Docker e PostgreSQL

O projeto utiliza `Dockerfile` + `docker-compose.yml` com:
- **Porta externa da aplicação:** **`8050`** (mapeada para a porta interna `8000` do container Django).
- **Reinício automático:** ambos os serviços (`web` e `db`) usam `restart: always`, garantindo que voltem automaticamente caso o servidor seja desligado ou reiniciado.
- **Persistência do PostgreSQL:** os dados do banco ficam fora do container e fora do workspace do runner, montados em `/opt/wefinanceiro/postgres_data:/var/lib/postgresql/data`.

### URLs em Homologação (`192.168.0.59`)
- **Dashboard:** `http://192.168.0.59:8050/`
- **API Docs (Swagger):** `http://192.168.0.59:8050/api/docs`
- **Admin:** `http://192.168.0.59:8050/admin/`

## Esteira CI/CD (GitHub Actions)

Definida em `.github/workflows/ci-cd.yml`:
1. **`test`:** executa `manage.py check` e `manage.py test` em todo `push` ou `pull_request` para `homolog` e `main`.
2. **`deploy-homolog`:** em `push` para `homolog`, roda no runner self-hosted `actions-runner-wefinanceiro` (`192.168.0.59`) executando `docker compose up -d --build`.
