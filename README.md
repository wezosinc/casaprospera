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

## Ajuda e sugestões

Dúvidas, erros, pedidos e melhorias: [github.com/wezosinc/casaprospera/discussions](https://github.com/wezosinc/casaprospera/discussions).

Não publique senhas nem dados financeiros.
