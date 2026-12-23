# 2. Princípios e Separações Fundamentais

A maior parte dos erros em relatórios financeiros pessoais acontece quando conceitos contábeis distintos são misturados. O **weFinanceiro** adota separações rígidas no motor do sistema, mantendo a experiência de uso simples.

## As Separações Fundamentais

| Separação | O que representa |
| :--- | :--- |
| **Pessoa × Família** | Dinheiro individual versus recursos e compromissos compartilhados. |
| **Receita × Despesa** | Entradas efetivas de valor versus consumo de recursos. |
| **Despesa × Transferência** | Gastar dinheiro não é o mesmo que movê-lo entre contas ou aplicações. |
| **Competência × Caixa** | Quando o fato econômico aconteceu (ex.: compra no cartão em março) versus quando o dinheiro sai da conta (pagamento da fatura em abril). |
| **Fluxo × Patrimônio** | Movimentação financeira em um período versus riqueza acumulada em um instante. |
| **Ativo × Passivo** | O que se possui (bens, direitos, saldos) versus o que se deve (dívidas, faturas, financiamentos). |
| **Realizado × Previsto** | O que já aconteceu versus o que está planejado ou comprometido. |
| **Fixo × Variável** | Comportamento recorrente previsível versus variação conforme o consumo. |
| **Essencial × Não essencial** | Prioridade de consumo e margem de corte. |
| **Recorrente × Eventual** | Frequência esperada dos acontecimentos. |
| **Curto × Médio × Longo prazo** | Horizonte financeiro de compromissos e objetivos. |

### Exemplos Práticos

1. **Aplicação financeira:** transferir R\$ 2.000 da conta corrente para um CDB **não é despesa** e **não é nova receita**. É uma transferência entre contas/ativos; o patrimônio líquido permanece igual, apenas mudou de composição.
2. **Compra parcelada no cartão de crédito:** uma compra de R\$ 600 em 3x feita em março:
   - Na **visão orçamentária (competência)**, impacta março (ou conforme regra de competência adotada).
   - Na **visão de compromissos**, gera 3 parcelas futuras de R\$ 200.
   - Na **visão de caixa**, o dinheiro só sai da conta corrente no pagamento de cada fatura — e o pagamento da fatura em si é uma **transferência** da conta corrente para o cartão, não uma nova despesa.

## Princípios de Engenharia e Produto

### 1. Partidas Dobradas "Invisíveis"
O usuário não precisa entender débito e crédito contábil na interface, mas o motor interno deve operar com partidas dobradas (toda movimentação tem origem e destino). Isso garante consistência matemática automática para:
- Transferências entre contas;
- Pagamento de fatura de cartão;
- Amortização de financiamento (parte reduz o passivo, parte é despesa de juros);
- Valorização ou desvalorização de ativos.

### 2. Baixa Fricção por Herança e Automação
Um sistema rico em atributos falha se exigir preenchimento manual excessivo no dia a dia. Por princípio:
- Atributos transversais (responsável, universo, forma de pagamento, natureza, prioridade) devem ser **herdados automaticamente** da conta, da categoria ou de regras aprendidas;
- O usuário só interage para **sobrescrever exceções**.

### 3. Conciliação como Fonte de Verdade
Sem conciliação com a realidade (extratos bancários, OFX, faturas de cartão, Open Finance), a Visão de Caixa e a Visão Patrimonial perdem confiança rapidamente. O sistema deve prever fluxos de importação, conferência de saldo e fechamento de período.
