# 8. Plano de Privacidade e LGPD (Pseudonimização e Anonimização)

No **CasaPróspera**, dados financeiros têm **integridade contábil** (apagar transações quebraria saldos históricos de núcleos compartilhados). Por isso, o tratamento de dados pessoais (**PII**) segue duas estratégias complementares:

---

## 1. Pseudonimização (Reversível sob controle — Dia a dia)

**Objetivo:** proteger a identidade dos usuários em operações cotidianas, logs, exportações e acessos de terceiros (`/gestor/` e `/plataforma/`), mantendo a capacidade de reversão para quem tem permissão.

### Estratégia
- **Desacoplamento por UUID opaco (já ativo):** os módulos `accounts`, `ledger`, `planning` e `wealth` referenciam membros apenas por `UUID` (`owner_member_id`, `responsible_member_id`, `created_by_member_id`), nunca por nome ou e-mail.
- **Mascaramento em telas de terceiros e logs:**
  - Logs e relatórios de suporte nunca registram e-mail, nome completo ou descrição sensível em texto claro.
  - No Portal do Gestor (`/gestor/`), dados de identificação podem ser exibidos mascarados (`R*** S***`, `r***@***.com`) quando o consultor não tiver permissão explícita de visualização completa.
- **Criptografia reversível em repouso (futuro):** campos sensíveis adicionais (ex.: CPF, telefone) armazenados cifrados com chave gerenciada (Fernet/KMS), descriptografados apenas em memória para o titular.

---

## 2. Anonimização (Irreversível — Exclusão LGPD / Fim de Retenção)

**Objetivo:** atender pedidos de exclusão de conta (Art. 18 da LGPD) ou expiração de retenção, removendo irreversivelmente qualquer vínculo com a pessoa física **sem corromper o razão contábil** do núcleo familiar.

### Fluxo `anonymize_user(user_id)` (em `transaction.atomic()`)
1. **`auth.User`:**
   - `is_active = False`
   - `username = f"anon_{uuid4().hex[:12]}"`
   - `email = ""`
   - `first_name = "Usuário"`
   - `last_name = "Anonimizado"`
   - `set_unusable_password()`
2. **`governance.FamilyMember`:**
   - `display_name = "Membro Anonimizado"`
3. **`governance.FamilyInvitation`:**
   - Exclui os convites pendentes enviados pelo usuário ou recebidos por ele.
   - Nos convites que ele já aceitou, substitui `email` por `"anonimizado@invalid.example"`.
4. **Preservação Contábil (`ledger`, `accounts`, `planning`, `wealth`):**
   - `Transaction`, `TransactionEntry` e `TransactionSplit` permanecem intactos com seus valores e categorias, vinculados apenas ao `UUID` opaco do membro agora anonimizado.
5. **Auditoria sem PII:**
   - Registra `AnonymizationLog` contendo apenas `target_user_id`, `executed_at` e `reason` (`USER_REQUEST` | `RETENTION_POLICY`).
6. **Tentativas de login (`governance.LoginAttempt`):**
   - Guarda por 15 minutos a contagem de senhas erradas e por 1 hora a de pedidos de senha nova, com um HMAC no lugar do usuário e do IP. Os registros vencidos são apagados nas tentativas seguintes.
7. **Aniversários e presentes (`gifts`):**
   - Guarda dados de outras pessoas: só nome, dia e mês; ano, relação e anotações são opcionais. Não aparecem em logs nem na API.
   - Apaga as datas que eram só do usuário e as preferências dele. As datas da família ficam com ela.
