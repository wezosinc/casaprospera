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

## Baixar os dados (acesso e portabilidade)

Em **Meus dados**, a pessoa informa a senha e baixa um `.zip` com planilhas (CSV) e um JSON. Ele é montado na hora, e nenhuma cópia fica no servidor.

- **Entra:** o que é só da pessoa e o que ela já vê nas suas famílias.
- **Não entra:** senha, códigos de acesso, códigos de convites, o que é só de outra pessoa e surpresas escondidas dela.
- **Proteções:** o limite de tentativas de senha é o mesmo do login, e textos que uma planilha executaria como fórmula recebem um apóstrofo.

O que entra está em `apps/web/personal_export.py`. Um teste falha quando surge um modelo ou campo que ninguém decidiu.

## 2. Remoção da conta (sem volta — pedido da pessoa / fim de retenção)

**Objetivo:** apagar o que é só da pessoa e deixar com a família o que é da família, sem o nome e **sem mudar os totais**.

> **Como pedir:** no menu com o nome da pessoa, em **Meus dados → Excluir minha conta**. A página mostra o que sai, o que fica e quem passa a administrar. Depois pede a senha e a palavra EXCLUIR. A API (`POST /api/governance/me/anonymize`) pede o mesmo.

### Regras por modelo
Ficam em um só lugar, `apps/governance/personal_data.py`, com o motivo de cada uma. Um teste falha quando surge um modelo, um vínculo com uma pessoa ou um campo de texto sem regra.

| O que acontece | Dados |
| :--- | :--- |
| **Apaga** | O que é "só eu": sonhos e etapas, Cofrinhos, objetivos da Zona de combate e datas de presentes, com tudo o que há dentro. Anotações do momento (mesmo as mostradas à família), ano de nascimento, valor da hora, preferências, avisos e dicas dispensados, cadastro pendente, convites não aceitos e acessos abertos. |
| **Fica, sem o nome** | Contas, lançamentos, orçamentos, bens, dívidas, metas e tudo o que foi marcado como da família. O membro vira "Membro removido", como visualizador. |
| **Limpa** | Conta (sem nome, e-mail, senha e permissões), e-mail nos convites aceitos, nome no histórico do Admin e nas metas "Meta pessoal de…" criadas pelos sonhos dela. |

Tudo acontece em uma transação: se algo falhar, nada muda. Repetir não causa dano e completa remoções feitas por versões anteriores.

**Dinheiro redirecionado** entre um objetivo só da pessoa e um da família (Zona de combate): o lado da família continua, com o mesmo valor, e diz que o outro era "um objetivo de conta removida".

### Famílias
- **Era a única pessoa a administrar:** o membro ativo mais antigo passa a administrar. Visualizadores nunca ganham poderes sozinhos: se só restarem eles, a família fica sem administrador, e a equipe precisa resolver no Admin.
- **Participa de várias famílias:** a regra vale para cada uma.
- **É a última pessoa:** a família inteira é apagada, com contas, lançamentos, histórico, importações e convites. A página mostra as quantidades e pede uma confirmação à parte. Nada de outra família é tocado.
- **Só restam contas desativadas:** como elas podem voltar, os dados ficam guardados, sem ninguém que possa entrar.
- **Algo mudou depois de a página ser aberta** (alguém entrou, saiu ou mudou de papel): nada é apagado, e a pessoa confere de novo.

### O que não é apagado
- **Textos livres da família** (descrições, nomes, anotações, descrições antigas no histórico e nomes de arquivos importados). A página lista os que têm o nome da pessoa, separados por quem escreveu, e ela escolhe: deixar, trocar em todos ou só nos marcados. A troca muda só o nome, por "Membro removido". Nomes com menos de 3 letras não são achados. Presentes escondidos da pessoa ficam fora, para não estragar a surpresa. Pela API, os textos sempre ficam.
- **Quem convive com a pessoa** pode saber quem era o "Membro removido".
- **Registros técnicos e cópias do banco** feitos antes da remoção.

### Aviso por e-mail
Depois da exclusão, o e-mail da pessoa recebe um aviso sem detalhes. Uma falha no envio não desfaz nada. Sem servidor de e-mail configurado, nada é enviado.

### Registro da remoção
`AnonymizationLog` guarda o código da conta, a data, o motivo e quantos registros saíram por modelo. Nenhum nome ou texto. Registros antigos podem ter o número da conta em `target_user_id`.

### Depois de restaurar uma cópia do banco
As pessoas removidas depois daquela cópia **voltam**, e o registro da remoção delas some. Por isso:
1. Antes de restaurar, guarde fora do banco os códigos (`target_token`) dos registros de remoção mais novos que a cópia.
2. Restaure sem abrir o sistema às pessoas.
3. Ache cada conta pelo código, na busca de usuários do Admin (a chave daquela versão precisa estar configurada), e repita a remoção com `anonymize_user`. Para apagar de novo a família em que não resta ninguém, use `delete_empty_families=True`.
4. Só então abra o sistema.

Um comando para o passo 3 está previsto junto com as cópias do banco em produção.

### Outros dados
- **Tentativas de login (`governance.LoginAttempt`):** guarda por 15 minutos a contagem de senhas erradas e por 1 hora a de pedidos de senha nova, com um HMAC no lugar do usuário e do IP. Os registros vencidos são apagados nas tentativas seguintes.
- **Aniversários e presentes (`gifts`):** guarda dados de outras pessoas: só nome, dia e mês; ano, relação e anotações são opcionais. Não aparecem em logs nem na API.
