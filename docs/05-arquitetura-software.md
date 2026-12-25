# 5. Arquitetura de Software

## Estilo Arquitetural: Monólito Modular

O **weFinanceiro** será construído em **Django** seguindo o padrão de **Monólito Modular**.

Isso significa que a aplicação roda como um único processo e banco de dados (simplicidade de deploy, transações ACID e baixo custo operacional), mas o código é organizado em **módulos desacoplados** com fronteiras bem definidas, evitando o acoplamento comum em projetos Django tradicionais.

## Pilha Tecnológica Base

- **Linguagem / Framework:** Python + Django
- **Banco de Dados:** PostgreSQL (integridade transacional, `NUMERIC`/`Decimal` para valores monetários, constraints rígidas)
- **Camada de Apresentação:** Desacoplada da regra de negócio (os módulos expõem serviços puros, permitindo servir tanto uma API REST/JSON via Django Ninja/DRF quanto interfaces server-side/HTMX).

---

## Organização dos Módulos (Apps)

Os módulos refletem as **3 Camadas** da arquitetura conceitual:

| Módulo | Camada | Responsabilidade |
| :--- | :--- | :--- |
| `governance` | Camada 1 (Estrutura) | Usuários, famílias, membros, papéis, permissões e universo (Pessoal × Familiar). |
| `catalog` | Camada 1 (Estrutura) | Grupos, categorias, dimensões transversais padrão e regras de herança. |
| `accounts` | Camada 1/2 (Estrutura/Op.) | Contas correntes, carteiras, cartões de crédito (fechamento/vencimento) e meios financeiros. |
| `ledger` | Camada 2 (Operação) | Núcleo contábil: lançamentos, transferências, partidas dobradas invisíveis, rateio (split), faturas e parcelamentos. |
| `integrations` | Camada 2 (Operação) | Importação de extratos (OFX/CSV), conciliação bancária e regras de classificação automática. |
| `planning` | Camada 3 (Inteligência) | Orçamentos, previsto × realizado, projeção de compromissos futuros e metas. |
| `wealth` | Camada 3 (Inteligência) | Ativos, passivos estruturados (financiamentos), investimentos e proteção (seguros/apólices). |

---

## Regras de Desacoplamento entre Módulos

Para garantir que os módulos permaneçam independentes mesmo dentro do mesmo projeto Django:

### 1. Comunicação via Serviços (Interface Pública)
- Cada módulo deve expor suas operações por meio de uma camada de **serviços** (`services.py` ou `use_cases/`), recebendo e retornando tipos simples ou DTOs (`dataclasses`).
- **Regra:** Um módulo **não deve** importar `models.py` de outro módulo para fazer escritas diretas ou regras de negócio.

### 2. Separação entre Regra de Negócio e Framework
- As regras contábeis (ex.: validação de partidas dobradas, cálculo de rateio, geração de parcelas) devem viver em **serviços/domínio**, nunca dentro de `views.py`, `serializers.py` ou `admin.py`.
- Operações que alteram saldo ou criam lançamentos devem sempre executar dentro de `transaction.atomic()`.

### 3. Comunicação Reativa por Eventos Internos
- Quando uma ação em um módulo precisa disparar efeitos colaterais em outro sem criar dependência direta, usamos **eventos de domínio internos** (ex.: `LancamentoCriado`, `FaturaFechada`).
- Exemplo: o `ledger` registra uma despesa e emite `LancamentoCriado`; o módulo `planning` escuta esse evento para atualizar o acompanhamento orçamentário, sem que o `ledger` precise conhecer o `planning`.

### 4. Integridade Monetária
- Valores monetários **nunca** usam `float` — apenas `Decimal` com precisão fixa.
- Nenhuma movimentação financeira apaga histórico: correções em períodos fechados devem gerar lançamentos de estorno/ajuste.
