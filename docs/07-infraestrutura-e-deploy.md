# 7. Infraestrutura e Deploy

## Ambientes e Arquivos de Configuração

- `env.develop.wefinanceiro` — Ambiente de desenvolvimento local.
- `env.homolog.wefinanceiro` — Ambiente de homologação (`192.168.0.59`).
- `env.prod.wefinanceiro` — Ambiente de produção.

Esses arquivos contêm senhas e **não entram no Git**. O repositório guarda apenas os modelos `env.<ambiente>.wefinanceiro.example`. Tokens e senhas de servidor ficam somente no `.env` local, também ignorado.

### Variáveis da aplicação

| Variável | Uso |
| :--- | :--- |
| `SECRET_KEY` | **Obrigatória** com `DEBUG` desligado. Gere com `python -c "import secrets; print(secrets.token_urlsafe(50))"`. |
| `DEBUG` | Desligado por padrão. Use `DEBUG=1` só em desenvolvimento. |
| `ALLOWED_HOSTS` | Endereços aceitos, separados por vírgula. |
| `CSRF_TRUSTED_ORIGINS` | Origens HTTPS aceitas, por exemplo `https://seu-dominio.com.br`. |
| `HTTPS` | `1` somente atrás de um proxy HTTPS que define `X-Forwarded-Proto`. |
| `EMAIL_HOST` | Servidor SMTP. **Sem ele, nenhum e-mail é enviado:** o link de confirmação de cadastro aparece só no log do container. |
| `EMAIL_PORT` | Porta SMTP. Padrão: `587`. |
| `EMAIL_HOST_USER` e `EMAIL_HOST_PASSWORD` | Usuário e senha do SMTP. |
| `EMAIL_USE_TLS` | STARTTLS, ligado por padrão. Use `0` para desligar. |
| `EMAIL_USE_SSL` | `1` para SSL direto, em geral na porta `465`. Desliga o TLS. |
| `DEFAULT_FROM_EMAIL` | Remetente das mensagens, por exemplo `CasaPróspera <nao-responda@seu-dominio.com.br>`. |

No servidor de homologação, o deploy lê essas variáveis de `~/.config/wefinanceiro/homolog.env`, do usuário que executa o runner, com permissão só para ele (`chmod 600`). O arquivo fica fora da pasta do projeto porque ela muda se o repositório mudar de nome. Sem o arquivo ou sem `SECRET_KEY`, o deploy para com um aviso e os containers em execução não são trocados.

Antes de subir os containers, o deploy executa `scripts/preparar_deploy.sh`, que:
- cria esse arquivo com uma `SECRET_KEY` nova, se ele ainda não existir (um arquivo existente nunca é alterado);
- copia o banco para `~/backups/wefinanceiro/wefinanceiro-<data>-<hora>.dump` e confere se a cópia pode ser lida.

Se algo falhar, o deploy para e a versão atual continua no ar. As cópias antigas não são apagadas: remova à mão as que não precisar.

Para usar o `docker compose` à mão no servidor, informe o mesmo arquivo: `docker compose --env-file ~/.config/wefinanceiro/homolog.env ...`.

**Desenvolvimento local:** `DEBUG=1 uv run python manage.py runserver`

**Testes:** `DEBUG=1 uv run python manage.py test`

## Docker e PostgreSQL

Em container, a aplicação roda com Gunicorn, e o WhiteNoise serve os arquivos estáticos. O nome de cada um leva um código do conteúdo (por exemplo, `suite-dark.<código>.css`), para o navegador não usar o estilo de uma versão anterior. O processo usa o usuário `app` (UID 10001), sem privilégios e sem permissão para alterar o código.


O projeto utiliza `Dockerfile` + `docker-compose.yml` com:
- **Porta externa da aplicação:** **`8050`** (mapeada para a porta interna `8000` do container Django).
- **Reinício automático:** ambos os serviços (`web` e `db`) usam `restart: always`, garantindo que voltem automaticamente caso o servidor seja desligado ou reiniciado.
- **Persistência do PostgreSQL:** os dados do banco ficam fora do container e fora do workspace do runner, montados em `/opt/wefinanceiro/postgres_data:/var/lib/postgresql/data`.

### URLs em Homologação (`192.168.0.59`)
- **Dashboard:** `http://192.168.0.59:8050/`
- **API Docs (Swagger):** `http://192.168.0.59:8050/api/docs` (só para a equipe, com login do Admin)
- **Admin:** `http://192.168.0.59:8050/admin/`

## Esteira CI/CD (GitHub Actions)

Definida em `.github/workflows/ci-cd.yml`:
1. **`test`:** executa `manage.py check` e `manage.py test` em todo `push` ou `pull_request` para `homolog` e `main`.
2. **`deploy-homolog`:** em `push` para `homolog`, roda no runner self-hosted `actions-runner-wefinanceiro` (`192.168.0.59`) executando `docker compose --env-file "$HOME/.config/wefinanceiro/homolog.env" up -d --build`.

### Segurança do runner

O workflow usa permissão só de leitura, actions fixadas por commit e um deploy por vez. **Isso não impede que um pull request de fora altere o próprio workflow** e tente rodar comandos no runner self-hosted. Por isso, o repositório precisa ser privado ou, no mínimo, exigir aprovação para todos os colaboradores externos em *Settings → Actions → General*.
