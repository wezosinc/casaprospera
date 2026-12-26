# 7. Infraestrutura e Deploy

## Ambientes e Arquivos de Configuração

Há um arquivo por branch, sempre com o nome `.env.<branch>.casaprospera`:

| Arquivo | Ambiente |
| :--- | :--- |
| `.env.develop.casaprospera` | Desenvolvimento. |
| `.env.homolog.casaprospera` | Homologação. |
| `.env.main.casaprospera` | Produção. |
| `.env.demo.casaprospera` | Demonstração pública. |

Esses arquivos contêm senhas e **não entram no Git**. O repositório guarda apenas os modelos, com `.example` no fim. O sistema não usa um arquivo chamado só `.env`. O `docker compose` lê esse nome sozinho quando não recebe `--env-file`, por isso informe sempre o arquivo do ambiente. O sistema e o deploy avisam quando encontram um nome fora do padrão, e não o usam.

### Variáveis da aplicação

| Variável | Uso |
| :--- | :--- |
| `SECRET_KEY` | **Obrigatória** com `DEBUG` desligado. Gere com `python -c "import secrets; print(secrets.token_urlsafe(50))"`. |
| `PSEUDONYMIZATION_KEY` | **Obrigatória** com `DEBUG` e `DEMO` desligados: 32 caracteres ou mais, diferente da `SECRET_KEY`. Também há `PSEUDONYMIZATION_KEY_VERSION` (padrão 1) e `PSEUDONYMIZATION_OLD_KEYS`. Como trocar: [docs/08](08-privacidade-lgpd.md). |
| `DEBUG` | Desligado por padrão. Use `DEBUG=1` só em desenvolvimento. |
| `POSTGRES_PASSWORD` | Senha do administrador do banco. **Obrigatória** com PostgreSQL. |
| `ALLOWED_HOSTS` | **Obrigatória** no `docker compose`. Endereços aceitos, separados por vírgula. |
| `CSRF_TRUSTED_ORIGINS` | Origens HTTPS aceitas, por exemplo `https://seu-dominio.com.br`. |
| `HTTPS` | `1` somente atrás de um proxy HTTPS que define `X-Forwarded-Proto`. |
| `PORT` | Porta em que o container escuta. Padrão: `8000`. |
| `DEMO` | `1` liga a demonstração pública, com banco temporário. **Nunca use no servidor da família.** Veja [Demonstração no Cloud Run](09-demonstracao-cloud-run.md). |
| `APP_DB_USER` e `APP_DB_PASSWORD` | Usuário do banco usado pelo sistema, sem poderes de administrador. Criados por `scripts/proteger_banco.sh`. |
| `EMAIL_HOST` | Servidor SMTP. **Sem ele, nenhum e-mail é enviado:** o link de confirmação de cadastro aparece só no log do container. |
| `EMAIL_PORT` | Porta SMTP. Padrão: `587`. |
| `EMAIL_HOST_USER` e `EMAIL_HOST_PASSWORD` | Usuário e senha do SMTP. |
| `EMAIL_USE_TLS` | STARTTLS, ligado por padrão. Use `0` para desligar. |
| `EMAIL_USE_SSL` | `1` para SSL direto, em geral na porta `465`. Desliga o TLS. |
| `DEFAULT_FROM_EMAIL` | Remetente das mensagens, por exemplo `CasaPróspera <nao-responda@seu-dominio.com.br>`. |

No servidor de homologação, o deploy lê essas variáveis de `~/.config/casaprospera/.env.homolog.casaprospera`, do usuário que executa o runner, com permissão só para ele (`chmod 600`). O arquivo fica fora da pasta do projeto porque ela muda se o repositório mudar de nome. O `docker-compose.yml` não tem senhas nem endereços padrão: `SECRET_KEY`, `POSTGRES_PASSWORD` e `ALLOWED_HOSTS` são obrigatórios. Se faltar algum, o deploy para com um aviso e os containers em execução não são trocados.

Antes de subir os containers, o deploy executa `scripts/preparar_deploy.sh`, que:
- copia para esse arquivo, uma única vez, as configurações do nome antigo (`~/.config/wefinanceiro/homolog.env`), se elas existirem. O arquivo antigo fica como estava;
- cria esse arquivo com uma `SECRET_KEY` nova, se ele ainda não existir;
- acrescenta uma `PSEUDONYMIZATION_KEY` nova, se ela faltar, sem mostrá-la;
- acrescenta `POSTGRES_PASSWORD` e `ALLOWED_HOSTS`, se faltarem, com os valores em uso nos containers atuais. Na primeira instalação, gera a senha do banco e pede que você defina `ALLOWED_HOSTS`. O que já está no arquivo nunca é alterado;
- copia o banco para `~/backups/wefinanceiro/wefinanceiro-<data>-<hora>.dump` e confere se a cópia pode ser lida.

Se algo falhar, o deploy para e a versão atual continua no ar. As cópias antigas não são apagadas: remova à mão as que não precisar.

Para usar o `docker compose` à mão no servidor, informe o mesmo arquivo: `docker compose --env-file ~/.config/casaprospera/.env.homolog.casaprospera ...`.

**Desenvolvimento local:** `uv run --env-file .env.develop.casaprospera python manage.py runserver`

**Testes:** `uv run --env-file .env.develop.casaprospera python manage.py test`

## Docker e PostgreSQL

Em container, a aplicação roda com Gunicorn, e o WhiteNoise serve os arquivos estáticos. O nome de cada um leva um código do conteúdo (por exemplo, `suite-dark.<código>.css`), para o navegador não usar o estilo de uma versão anterior. O processo usa o usuário `app` (UID 10001), sem privilégios e sem permissão para alterar o código.


O projeto utiliza `Dockerfile` + `docker-compose.yml` com:
- **Porta externa da aplicação:** **`8050`** (mapeada para a porta interna `8000` do container Django).
- **Reinício automático:** ambos os serviços (`web` e `db`) usam `restart: always`, garantindo que voltem automaticamente caso o servidor seja desligado ou reiniciado.
- **Persistência do PostgreSQL:** os dados do banco ficam fora do container e fora do workspace do runner, montados em `/opt/wefinanceiro/postgres_data:/var/lib/postgresql/data`.

## Segurança do banco

O repositório é público. Por isso, nenhuma proteção pode depender de o código ser secreto: senhas, chaves e cópias do banco ficam só no servidor ou com quem cuida dele.

**Rede:** o PostgreSQL não publica porta. Só o container `web` o acessa. Para conferir no servidor, `docker port wefinanceiro-db` não deve mostrar nada.

**Usuário sem poderes de administrador:** depois do primeiro deploy, execute no servidor, com o usuário do runner:

```bash
bash "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' wefinanceiro-web)/scripts/proteger_banco.sh"
```

O script copia o banco, cria o usuário `casaprospera_app`, troca também a senha do administrador, grava as duas em `.env.homolog.casaprospera` e reinicia o sistema. O site fica cerca de 10 segundos fora do ar. Depois da confirmação e da cópia, Ctrl-C ou a queda da conexão não interrompem a troca. Se algo falhar, volta sozinho ao estado anterior, insistindo até o banco responder. Pode ser repetido para trocar as senhas. Sem ele, o sistema continua funcionando com o administrador, como antes. O administrador fica para manutenção e para as cópias, só de dentro do container do banco.

### Cópias criptografadas

As cópias são criptografadas com o [`age`](https://github.com/FiloSottile/age) quando o servidor tem uma chave pública. Ele consegue criar as cópias, mas não abri-las.

1. **No seu computador**, instale o `age` (`sudo apt install age`) e crie a chave. Guarde o arquivo também em um pendrive ou gerenciador de senhas: **sem ele, as cópias não podem ser abertas**. Nunca o envie ao servidor.

   ```bash
   age-keygen -o ~/chave-copias-casaprospera.txt
   ```

2. **No servidor**, instale o `age` e grave a chave pública, a que começa com `age1`, em `~/.config/casaprospera/backup.pub`. Com a chave gravada e sem o `age`, o deploy para antes de trocar a versão.

3. **Leve as cópias para fora do servidor** de tempos em tempos, a partir do seu computador:

   ```bash
   rsync -av --ignore-existing USUARIO@ENDERECO-DO-SERVIDOR:backups/wefinanceiro/ ~/copias-casaprospera/
   ```

As cópias feitas antes da chave continuam sem criptografia. Nenhuma cópia é apagada sozinha: acima de 30, o deploy só avisa.

### Restaurar uma cópia

Teste de vez em quando, no seu computador, em um banco descartável:

```bash
docker run -d --name teste-restauracao -e POSTGRES_PASSWORD=descartavel postgres:16-alpine
sleep 10
age -d -i ~/chave-copias-casaprospera.txt ARQUIVO.dump.age | docker exec -i teste-restauracao pg_restore -U postgres -d postgres --no-owner --no-acl --exit-on-error -1
docker exec teste-restauracao psql -U postgres -c 'SELECT count(*) FROM ledger_transaction'
docker rm -f -v teste-restauracao
```

Para restaurar no servidor, **substituindo os dados atuais**, a partir do seu computador:

```bash
ssh USUARIO@ENDERECO-DO-SERVIDOR docker stop wefinanceiro-web
age -d -i ~/chave-copias-casaprospera.txt ARQUIVO.dump.age | ssh USUARIO@ENDERECO-DO-SERVIDOR 'docker exec -i wefinanceiro-db sh -c "pg_restore -U \$POSTGRES_USER -d \$POSTGRES_DB --clean --if-exists --no-owner --no-acl --role=casaprospera_app --exit-on-error -1"'
ssh USUARIO@ENDERECO-DO-SERVIDOR docker start wefinanceiro-web
```

A restauração é feita por inteiro ou não é feita. Use uma cópia da mesma versão do sistema.

### URLs em Homologação
- **Dashboard:** `http://ENDERECO-DO-SERVIDOR:8050/`
- **API Docs (Swagger):** `http://ENDERECO-DO-SERVIDOR:8050/api/docs` (só para a equipe, com login do Admin)
- **Admin:** `http://ENDERECO-DO-SERVIDOR:8050/admin/`

## Esteira CI/CD (GitHub Actions)

Definida em `.github/workflows/ci-cd.yml`:
1. **`test`:** executa `manage.py check` e `manage.py test` em todo `push` ou `pull_request` para `homolog` e `main`.
2. **`deploy-homolog`:** em `push` para `homolog`, roda no runner self-hosted do servidor executando `docker compose --env-file "$HOME/.config/casaprospera/.env.homolog.casaprospera" up -d --build`.

### Segurança do runner

O workflow usa permissão só de leitura, actions fixadas por commit e um deploy por vez. **Isso não impede que um pull request de fora altere o próprio workflow** e tente rodar comandos no runner self-hosted. O repositório é público, então exija aprovação para **todos** os colaboradores externos em *Settings → Actions → General* e nunca aprove a execução de um pull request de fora que altere `.github/`, `scripts/`, `Dockerfile` ou `docker-compose.yml`. O GitHub [não recomenda runners próprios em repositórios públicos](https://docs.github.com/en/actions/reference/security/secure-use).
