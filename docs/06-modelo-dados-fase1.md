# 6. Modelo de Dados — Fase 1 (Núcleo Operacional)

Este documento define as entidades e relacionamentos dos quatro módulos da **Fase 1** (`governance`, `catalog`, `accounts` e `ledger`), já preparados para o modelo **híbrido** (pessoal + familiar), **partidas dobradas invisíveis**, **competência × caixa** e **baixa fricção por herança**.

---

## 1. Módulo `governance` (Estrutura e Governança)

Define quem participa da gestão e o contexto (pessoal ou familiar).

- **`Family`**
  - `id` (UUID)
  - `name` (str) — Ex.: "Família Silva" ou "Finanças Pessoais"
  - `created_at` (datetime)
- **`FamilyMember`**
  - `id` (UUID)
  - `family` (FK → `Family`)
  - `user_id` (FK → `auth.User`)
  - `role` (`ADMIN` | `MEMBER` | `VIEWER`)
  - `display_name` (str)

---

## 2. Módulo `catalog` (Classificação e Herança)

Árvore de classificação de receitas e despesas com valores padrão para preenchimento automático.

- **`CategoryGroup`**
  - `id` (UUID)
  - `family_id` (UUID)
  - `name` (str) — Ex.: "Moradia", "Alimentação", "Salários"
  - `dimension` (`INCOME` | `EXPENSE`)
- **`Category`**
  - `id` (UUID)
  - `group` (FK → `CategoryGroup`)
  - `name` (str) — Ex.: "Energia elétrica", "Supermercado"
  - `default_nature` (`FIXED` | `VARIABLE` | `EVENTUAL`) — *herdado no lançamento*
  - `default_priority` (`ESSENTIAL` | `IMPORTANT` | `SUPERFLUOUS`) — *herdado no lançamento*
  - `is_active` (bool)

---

## 3. Módulo `accounts` (Contas e Meios Financeiros)

Onde o dinheiro fica guardado ou por onde é movimentado.

- **`Account`**
  - `id` (UUID)
  - `family_id` (UUID)
  - `owner_member_id` (UUID, nullable) — *Se `null`, é conta compartilhada da família; se preenchido, é conta individual.*
  - `name` (str) — Ex.: "Nubank Conta", "Carteira", "Cartão Itaú"
  - `type` (`CHECKING` | `SAVINGS` | `WALLET` | `CREDIT_CARD`)
  - `initial_balance` (Decimal)
  - `is_active` (bool)
- **`CreditCardConfig`** *(1:1 com `Account` quando `type = CREDIT_CARD`)*
  - `account` (OneToOne → `Account`)
  - `closing_day` (int, 1..31)
  - `due_day` (int, 1..31)
  - `limit_amount` (Decimal)

---

## 4. Módulo `ledger` (Núcleo Contábil)

Registra os fatos financeiros garantindo consistência matemática entre **Caixa**, **Competência**, **Transferências** e **Rateios**.

- **`Transaction`** *(O fato financeiro)*
  - `id` (UUID)
  - `family_id` (UUID)
  - `type` (`INCOME` | `EXPENSE` | `TRANSFER`)
  - `description` (str)
  - `total_amount` (Decimal, > 0)
  - `competence_date` (date) — *Data do fato econômico (usada no orçamento).*
  - `cash_date` (date, nullable) — *Data efetiva de entrada/saída de caixa.*
  - `status` (`PLANNED` | `PENDING` | `SETTLED` | `OVERDUE`)
  - `payment_method` (`PIX` | `DEBIT` | `CREDIT` | `CASH` | `BOLETO` | `TRANSFER`)
  - `installment_plan` (FK → `InstallmentPlan`, nullable)
  - `statement` (FK → `CreditCardStatement`, nullable)
  - `import_key` (str) — *Identifica a linha do extrato, mesmo depois de uma edição.*
  - `import_id` (UUID, opcional) — *Importação de extrato ou fatura que criou o lançamento; permite desfazê-la. Uma compra importada fica na fatura escolhida, mesmo que a data dela leve a outra.*
  - `version` (int) — *Aumenta a cada mudança; evita que uma edição desfaça outra.*
  - `created_by_member_id` (UUID)

- **`TransactionChange`** *(Histórico de edições)*
  - `id` (UUID)
  - `transaction` (FK → `Transaction`)
  - `member_id` (UUID) — *Só o identificador, sem nome.*
  - `items` (JSON) — *Campo, valor anterior e valor novo.*
  - `created_at` (datetime)

- **`TransactionEntry`** *(Partidas dobradas invisíveis)*
  - `id` (UUID)
  - `transaction` (FK → `Transaction`)
  - `account_id` (UUID → referência lógica a `accounts.Account`)
  - `amount` (Decimal) — *Positivo = entra na conta; Negativo = sai da conta.*
  - *Regra:* Em `TRANSFER`, a soma dos `amount` das entries deve ser obrigatoriamente `0`.

- **`TransactionSplit`** *(Rateio por categoria e/ou responsável)*
  - `id` (UUID)
  - `transaction` (FK → `Transaction`)
  - `category_id` (UUID → referência lógica a `catalog.Category`)
  - `responsible_member_id` (UUID, nullable) — *`null` = compartilhado.*
  - `amount` (Decimal, > 0)
  - `nature` (`FIXED` | `VARIABLE` | `EVENTUAL`)
  - `priority` (`ESSENTIAL` | `IMPORTANT` | `SUPERFLUOUS`)
  - *Regra:* Para `INCOME` e `EXPENSE`, a soma dos `amount` dos splits deve igualar `Transaction.total_amount`.

- **`InstallmentPlan`** *(Parcelamentos)*
  - `id` (UUID)
  - `family_id` (UUID)
  - `description` (str)
  - `total_installments` (int)
  - `total_amount` (Decimal)

- **`CreditCardStatement`** *(Faturas de cartão)*
  - `id` (UUID)
  - `account_id` (UUID)
  - `reference_month` (date — primeiro dia do mês de referência)
  - `closing_date` (date)
  - `due_date` (date)
  - `status` (`OPEN` | `CLOSED` | `PAID`)
  - *Regra:* O pagamento da fatura cria uma `Transaction` do tipo `TRANSFER` saindo da conta corrente (`-valor`) e entrando na conta do cartão (`+valor`), zerando o saldo devedor da fatura sem duplicar despesa.
