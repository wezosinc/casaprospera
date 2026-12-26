# 8. Plano de Privacidade e LGPD (Pseudonimização e Anonimização)

No **CasaPróspera**, dados financeiros têm **integridade contábil** (apagar transações quebraria saldos históricos de núcleos compartilhados). Por isso, o tratamento de dados pessoais (**PII**) segue duas estratégias complementares:

---

## 1. Pseudonimização (Reversível sob controle — Dia a dia)

**Objetivo:** proteger a identidade dos usuários em operações cotidianas, logs, exportações e acessos de terceiros (`/gestor/` e `/plataforma/`), mantendo a capacidade de reversão para quem tem permissão.

### O que o sistema faz
- **UUID opaco:** `accounts`, `ledger`, `planning` e `wealth` referenciam membros só por `UUID`, nunca por nome ou e-mail.
- **Código no lugar da pessoa** (`apps/governance/pseudonyms.py`): `tipo_kVERSÃO_16 caracteres`, como `membro_k1_a1b2c3d4e5f60718`. São os primeiros 16 caracteres de um HMAC-SHA256 de `tipo:id`, com a chave `PSEUDONYMIZATION_KEY`. O mesmo registro tem sempre o mesmo código enquanto a chave não muda. Tipos: `usuario`, `membro` e `familia`.
- **Admin (`/admin/`):** listas, páginas, escolhas, busca, exclusão e histórico mostram o código e a máscara (`R*** S***`, `r***@e***`), também nos registros antigos do histórico. A busca aceita nome, e-mail ou código. Quem está conectado vê o próprio nome no alto da página.
- **Correção no Admin:** só um superusuário corrige nome e e-mail, em campos separados e vazios ("E-mail novo", "Nome novo"). Vazio mantém o atual, e textos com `***` são recusados; assim a máscara nunca é gravada. Se a pessoa entra com o e-mail, o login muda junto.
- **Registros técnicos:** com `DEBUG` desligado, e-mails, códigos dos links (convite, confirmação e senha), consultas dos endereços (`?...`) e textos dos erros são retirados. Ficam o local do erro, o tipo e, no PostgreSQL, a regra violada. O log do banco não mostra comandos nem valores.

### O que ainda não faz
- Quem tem a chave e a lista de contas consegue ligar o código à pessoa. Os dados continuam sendo pessoais, e a chave precisa do mesmo cuidado que uma senha.
- Quem procura no Admin confirma que um nome ou e-mail existe, embora o resultado apareça mascarado.
- Textos livres (descrições de lançamentos, nomes de contas, bens e metas, nome do arquivo importado) aparecem por extenso no Admin.
- Sem `EMAIL_HOST`, as mensagens inteiras, com endereço e link, saem no log do container: é o único jeito de recebê-las. Defina `EMAIL_HOST` em produção.
- O portal do gestor (`/gestor/`) mostra o nome das famílias de que a própria pessoa participa.
- Os campos do banco não são criptografados.

### Chave dos códigos
- Com `DEBUG` e `DEMO` desligados, o sistema não inicia sem `PSEUDONYMIZATION_KEY`, com menos de 32 caracteres ou se ela for igual à `SECRET_KEY`. Em desenvolvimento, nos testes e na demonstração, vale um valor local.
- Em homologação, o deploy cria a chave uma vez no arquivo de ambiente do servidor, sem mostrá-la. **Guarde uma cópia fora do servidor:** sem ela, os códigos já gravados não podem mais ser reconhecidos.

**Como trocar a chave** (no arquivo de ambiente do servidor, guardando antes uma cópia dele):
1. Coloque a chave atual, com o número dela, em `PSEUDONYMIZATION_OLD_KEYS=1:chave-atual`. Se já houver outras, separe com vírgula: `1:chave,2:chave`.
2. Coloque a chave nova em `PSEUDONYMIZATION_KEY`. Para gerar: `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
3. Aumente o número em `PSEUDONYMIZATION_KEY_VERSION=2` (sem esta linha, o número é 1).
4. Confira antes de reiniciar, na pasta do projeto: `docker compose --env-file ARQUIVO run --rm --no-deps web python manage.py check`. Se algo estiver errado, a mensagem diz o quê, sem mostrar as chaves, e a versão no ar não muda.
5. Reinicie: `docker compose --env-file ARQUIVO up -d`.

As chaves antigas servem só para comparar com códigos já gravados; os novos usam sempre a atual. Uma versão repetida, mais nova que a atual ou que não seja um número impede o início. Tire uma chave antiga só quando não houver mais códigos dela.

---

## 2. Anonimização (Irreversível — Exclusão LGPD / Fim de Retenção)

> **Ainda incompleta:** só existe pela API (`POST /me/anonymize`) e deixa itens "só eu" (sonhos, Cofrinhos, Zona de combate, momento e perfil de vida), nomes escritos em textos livres, o histórico do Admin e as cópias do banco.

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
   - Registra `AnonymizationLog` com o código da conta (`target_token`), `executed_at` e `reason` (`USER_REQUEST` | `RETENTION_POLICY`). Registros anteriores ao código têm o número da conta em `target_user_id`.
6. **Tentativas de login (`governance.LoginAttempt`):**
   - Guarda por 15 minutos a contagem de senhas erradas e por 1 hora a de pedidos de senha nova, com um HMAC no lugar do usuário e do IP. Os registros vencidos são apagados nas tentativas seguintes.
7. **Aniversários e presentes (`gifts`):**
   - Guarda dados de outras pessoas: só nome, dia e mês; ano, relação e anotações são opcionais. Não aparecem em logs nem na API.
   - Apaga as datas que eram só do usuário e as preferências dele. As datas da família ficam com ela.
