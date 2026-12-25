# weFinanceiro

Sistema de Gestão Financeira Pessoal e Familiar.

O **weFinanceiro** nasce com o objetivo de ir além de uma planilha de receitas e despesas: trata-se de um sistema contábil-gerencial pensado para responder com clareza à situação financeira atual, ao controle do presente e à construção do futuro pessoal e familiar.

## Documentação

1. [Visão Conceitual e Decisões](docs/01-visao-conceitual.md) — Propósito, perguntas-chave, pilares, dimensões do sistema e decisões estruturais.
2. [Princípios e Separações Fundamentais](docs/02-principios-e-separacoes.md) — Regras contábeis e conceituais (Competência × Caixa, Despesa × Transferência, partidas dobradas invisíveis, baixa fricção e conciliação).
3. [Modelo de Domínio e Arquitetura](docs/03-modelo-de-dominio.md) — Hierarquia de classificação, dimensões transversais, rateio (split), camadas da arquitetura e visões gerenciais.
4. [Roadmap em Fases](docs/04-roadmap-fases.md) — Estratégia de entrega incremental sem perder a visão do todo.
5. [Arquitetura de Software](docs/05-arquitetura-software.md) — Monólito modular em Django, módulos desacoplados e regras de fronteira.
6. [Modelo de Dados — Fase 1](docs/06-modelo-dados-fase1.md) — Entidades e relacionamentos de `governance`, `catalog`, `accounts` e `ledger`.
7. [Infraestrutura e Deploy](docs/07-infraestrutura-e-deploy.md) — Docker, PostgreSQL, porta `8050`, ambientes e esteira CI/CD.
8. [Privacidade e LGPD](docs/08-privacidade-lgpd.md) — Plano de Pseudonimização (reversível) e Anonimização (irreversível).
9. [Demonstração no Cloud Run](docs/09-demonstracao-cloud-run.md) — Versão pública com dados inventados.
10. [Pilares do Planejamento](docs/10-pilares-do-planejamento.md) — Planejar, controlar, analisar e investir, e como cada número é calculado.
11. [A fazer](docs/11-a-fazer.md) — O que ficou para depois e o que cada item precisa antes.

## Rodar no seu computador

Você precisa do [Git](https://git-scm.com/) e do [uv](https://docs.astral.sh/uv/getting-started/installation/), que instala o Python e as dependências.

```bash
git clone https://github.com/wezosinc/casaprospera.git
cd casaprospera
uv sync
cp .env.develop.casaprospera.example .env.develop.casaprospera
uv run --env-file .env.develop.casaprospera python manage.py migrate
uv run --env-file .env.develop.casaprospera python manage.py runserver
```

Abra `http://127.0.0.1:8000` e escolha **Criar conta**. Sem servidor de e-mail configurado, o link de confirmação aparece no terminal. Os dados ficam em um arquivo local, `db.sqlite3`, que não vai para o Git.

Para rodar os testes: `uv run --env-file .env.develop.casaprospera python manage.py test`.

Para instalar em um servidor com PostgreSQL ou publicar a demonstração, veja [Infraestrutura e Deploy](docs/07-infraestrutura-e-deploy.md) e [Demonstração no Cloud Run](docs/09-demonstracao-cloud-run.md).

## Ajuda e sugestões

Dúvidas, erros, pedidos e melhorias: [github.com/wezosinc/casaprospera/discussions](https://github.com/wezosinc/casaprospera/discussions).

Não publique senhas nem dados financeiros.
