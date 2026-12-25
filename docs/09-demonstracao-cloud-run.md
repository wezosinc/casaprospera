# 9. Demonstração no Google Cloud Run

Com `DEMO=1`, o sistema vira uma demonstração pública com uma família inventada. O banco é um SQLite temporário, criado de novo a cada início do container. Não há ligação com o servidor de casa nem com o banco dele.

## O que muda com `DEMO=1`

- A entrada é um botão, sem senha. Todos usam a mesma conta, com papel de membro: **o que um visitante escreve, os outros veem** até o próximo reinício.
- Ficam bloqueados no servidor: cadastro, convites, criação de família, senha nova, e-mails, `/admin/`, API, Portal do Gestor e Plataforma. Uma página nova nasce bloqueada até entrar na lista de `apps/web/demo.py`.
- Não é possível enviar arquivos. A importação usa um extrato e uma fatura de exemplo.
- Há um limite de 10.000 registros, porque o banco ocupa a memória do container.
- Todas as páginas mostram o aviso da demonstração e pedem aos buscadores que não as listem.
- O sistema se recusa a iniciar se `DEMO=1` vier com `DEBUG`, com qualquer `POSTGRES_*` ou com curinga em `ALLOWED_HOSTS`.

Só o valor exato `1` liga a demonstração. Sem ele, nada muda.

**Quando os dados voltam ao início:** quando o Google desliga o container por falta de visitas ou publica uma versão nova. Não há horário fixo.

## Ordem dos branches

`develop` → `homolog` → `main` → `demo`. O `demo` sai do `main`. Enviar código para `demo` não publica nada sozinho: a publicação é o comando abaixo.

## Antes de publicar

1. No [console do Google Cloud](https://console.cloud.google.com/), crie um projeto **só para a demonstração** e ative o faturamento nele.
2. Em **Faturamento → Orçamentos e alertas**, crie um alerta de valor baixo. O [alerta só avisa, não interrompe os gastos](https://docs.cloud.google.com/billing/docs/how-to/budgets). Para interromper, crie também um [limite de gastos (*spend cap*)](https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps) para o Cloud Run. Ele não age na hora, e o que passar do limite é cobrado.
3. Instale o [`gcloud`](https://docs.cloud.google.com/sdk/docs/install) ou use o Cloud Shell, no próprio console, e entre com `gcloud auth login`.

## Publicar

Use uma cópia nova do branch `demo`, e não a pasta de trabalho, que tem senhas e bancos locais. O `.gcloudignore` também os exclui, como segunda proteção.

```bash
git clone --branch demo --single-branch https://github.com/wezosinc/casaprospera.git casaprospera-demo
cd casaprospera-demo
```

Defina o projeto e a região:

```bash
PROJETO=id-do-seu-projeto
REGIAO=us-central1
SERVICO=casaprospera-demo
NUMERO=$(gcloud projects describe "$PROJETO" --format='value(projectNumber)')
gcloud config set project "$PROJETO"
```

Só na primeira vez, ative os serviços, crie a conta do container e a chave:

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com iam.googleapis.com

gcloud projects add-iam-policy-binding "$PROJETO" \
  --member="serviceAccount:$NUMERO-compute@developer.gserviceaccount.com" \
  --role=roles/run.builder

gcloud iam service-accounts create demo-container

python3 -c "import secrets; print(secrets.token_urlsafe(50), end='')" |
  gcloud secrets create demo-secret-key --replication-policy=automatic --data-file=-

gcloud secrets add-iam-policy-binding demo-secret-key \
  --member="serviceAccount:demo-container@$PROJETO.iam.gserviceaccount.com" \
  --role=roles/secretmanager.secretAccessor
```

A permissão `roles/run.builder` pode levar uns dois minutos para valer: espere antes de publicar. A conta `demo-container` só lê a chave criada. A chave não aparece na tela e não deve ser a mesma do servidor de casa.

Publique, agora e a cada versão nova:

```bash
gcloud run deploy "$SERVICO" \
  --source . \
  --region "$REGIAO" \
  --allow-unauthenticated \
  --service-account "demo-container@$PROJETO.iam.gserviceaccount.com" \
  --min-instances 0 \
  --max-instances 1 \
  --concurrency 20 \
  --cpu 1 \
  --memory 512Mi \
  --set-env-vars "DEMO=1,ALLOWED_HOSTS=$SERVICO-$NUMERO.$REGIAO.run.app" \
  --set-secrets "SECRET_KEY=demo-secret-key:1"
```

O endereço é `https://casaprospera-demo-NUMERO.REGIAO.run.app`. O Google mostra também um segundo endereço, que responde com erro 400 porque não está em `ALLOWED_HOSTS`: divulgue só o primeiro.

**Uma instância por vez** é necessário porque cada uma tem o seu banco. Em picos, o Google pode abrir outra por pouco tempo, e um visitante pode ver dados diferentes nesse momento.

Para tirar do ar:

```bash
gcloud run services delete "$SERVICO" --region "$REGIAO"
```

## O que pode custar dinheiro

Valores conferidos em 24/12/2026. Confirme na [página de preços](https://cloud.google.com/run/pricing) antes de publicar.

| Serviço | Uso gratuito por mês | O que passa disso |
| :--- | :--- | :--- |
| Cloud Run | 180.000 vCPU-segundos, 360.000 GiB-segundos e 2 milhões de acessos | US$ 0,000024 por vCPU-segundo, US$ 0,0000025 por GiB-segundo e US$ 0,40 por milhão de acessos (tabela padrão) |
| Cloud Build (monta a imagem) | 2.500 minutos | US$ 0,006 por minuto |
| Artifact Registry (guarda as imagens) | 0,5 GB | Cobrado por GB. Apague as imagens antigas. |
| Secret Manager | 6 versões ativas e 10.000 leituras | Cobrado por versão e por leitura |

O uso gratuito é somado entre todos os projetos da mesma conta de faturamento. O tráfego de saída também pode ser cobrado.

**Região:** `us-central1` está na faixa 1, a mais barata, e é a base do uso gratuito. `southamerica-east1` (São Paulo) responde mais rápido no Brasil, mas está na faixa 2, mais cara. Para uma demonstração, a sugestão é `us-central1`.

## Publicação automática (não configurada)

O GitHub Actions pode publicar a cada envio ao `demo`, sem guardar uma chave do Google no GitHub, com [Workload Identity Federation](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines). Se um dia for feito, restrinja o acesso ao repositório `wezosinc/casaprospera` **e** ao branch `demo`. Como o repositório é público, sem essa condição outra pessoa poderia publicar no projeto.

## Testar neste computador

Sem Docker, na pasta do projeto (Ctrl+C encerra). O banco é temporário e fica fora da pasta:

```bash
env -u DEBUG DEMO=1 SECRET_KEY=so-para-ver-neste-computador sh -c '.venv/bin/python manage.py prepare_demo && .venv/bin/python manage.py runserver --noreload --insecure 127.0.0.1:8090'
```

Como no Cloud Run, com Docker:

```bash
docker build -t casaprospera-demo .
docker run --rm -p 8090:8080 -e PORT=8080 -e DEMO=1 -e SECRET_KEY=somente-para-teste casaprospera-demo
```

Nos dois casos, abra `http://localhost:8090`. Os cookies exigem HTTPS, mas o Chrome e o Firefox os aceitam em `localhost`.
