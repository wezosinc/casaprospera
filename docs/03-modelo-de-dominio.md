# 3. Modelo de Domínio e Arquitetura

## Hierarquia de Classificação (Flexível)

Em vez de uma árvore rígida que mistura pessoa, tipo de conta e categoria, o sistema separa **classificação do gasto/receita** de **contexto/propriedade**:

- **Árvore de Classificação:** `Dimensão (Receita / Despesa)` → `Grupo` (ex.: Moradia) → `Categoria` (ex.: Energia elétrica) → `Lançamento`.
- **Contexto do Lançamento:** `Universo` (Pessoal / Familiar / Compartilhado), `Conta` e `Responsável` são atributos do lançamento (ou herdados da conta), permitindo que uma transferência ocorra entre uma conta pessoal e uma conta familiar sem quebrar a árvore.

### Rateio (Split)
Um único lançamento pode ser dividido:
- **Por categoria:** uma compra de supermercado dividida entre *Alimentação* e *Limpeza*;
- **Por responsável/universo:** uma despesa compartilhada rateada em 60% para Pessoa A e 40% para Pessoa B.

## Dimensões Transversais

Atributos ortogonais aplicáveis aos lançamentos (preenchidos por padrão via herança e editáveis quando necessário):

| Atributo | Exemplos |
| :--- | :--- |
| **Responsável** | Pessoa A, Pessoa B, Compartilhado |
| **Beneficiário** | Família, Pessoa específica |
| **Natureza** | Fixo, Variável, Eventual |
| **Prioridade** | Essencial, Importante, Supérfluo |
| **Recorrência** | Diário, Semanal, Mensal, Anual |
| **Temporalidade** | Curto, Médio, Longo prazo |
| **Situação** | Previsto, Pendente, Pago/Recebido, Atrasado |
| **Forma de pagamento** | Pix, Débito, Crédito, Dinheiro, Boleto |
| **Origem/Meio** | Conta corrente, Cartão, Carteira |
| **Projeto** | Reforma, Viagem, Educação |

## Arquitetura em 3 Camadas

1. **Camada 1 — Estrutura e Organização:** Pessoas, família/governança, contas, cartões, grupos, categorias, regras de herança e classificações.
2. **Camada 2 — Operação Financeira:** Lançamentos, transferências, faturas, parcelamentos, dívidas, ativos, conciliação e movimentações.
3. **Camada 3 — Gestão e Inteligência:** Orçamentos, previsto × realizado, indicadores, projeções de fluxo, metas e apoio à decisão.

## As 6 Visões Gerenciais

| # | Visão | Pergunta que responde |
| :--- | :--- | :--- |
| **01** | **Visão de Caixa** | Quanto dinheiro está disponível agora? |
| **02** | **Visão de Fluxo Financeiro** | Quanto entra e sai em cada período? |
| **03** | **Visão Orçamentária** | Quanto planejamos gastar e quanto efetivamente gastamos? |
| **04** | **Visão Patrimonial** | Quanto temos de ativos, passivos e patrimônio líquido? |
| **05** | **Visão de Compromissos** | Quanto do dinheiro futuro já está comprometido (parcelas, dívidas, fixos)? |
| **06** | **Visão Estratégica** | Estamos construindo a vida financeira e os objetivos que planejamos? |
