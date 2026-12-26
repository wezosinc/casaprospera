#!/usr/bin/env bash
# Dá ao sistema um usuário do banco sem poderes de administrador e troca as senhas.
# Copia o banco antes e volta sozinho ao estado anterior se algo falhar.
# Execute no servidor, com o usuário do runner. Pode ser repetido para trocar as senhas.
set -Eeuo pipefail
umask 077
unset POSTGRES_PASSWORD POSTGRES_USER POSTGRES_DB APP_DB_USER APP_DB_PASSWORD SECRET_KEY
unset PSEUDONYMIZATION_KEY PSEUDONYMIZATION_KEY_VERSION PSEUDONYMIZATION_OLD_KEYS

ENV_FILE="${ENV_FILE:-$HOME/.config/casaprospera/.env.${BRANCH:-homolog}.casaprospera}"
DB="${DB_CONTAINER:-wefinanceiro-db}"
WEB="${WEB_CONTAINER:-wefinanceiro-web}"
URL="${URL:-http://127.0.0.1:8050/app/login/}"
APP_USER="casaprospera_app"
OLD_ENV="$ENV_FILE.antes-da-troca"
changed=0

# Com a janela fechada, a mensagem se perde, mas o trabalho continua.
say() { printf '%s\n' "$*" || true; }

# Fora do grupo do terminal, um Ctrl-C não corta um comando do Docker pela metade.
docker() { setsid -w docker "$@"; }

stop() {
  say "PAROU: $1 Nada foi alterado." >&2
  exit 1
}

# Os comandos vão pela entrada: as senhas não aparecem na lista de processos.
sql() {
  # shellcheck disable=SC2016  # As variáveis são as do container.
  docker exec -i "$DB" sh -c \
    'exec psql -qAtX -1 -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f -' 2>/dev/null
}

# Impede que as senhas apareçam no log do PostgreSQL.
QUIET="SET log_statement = 'none'; SET log_min_error_statement = 'panic';"

role_hash() {
  sql <<< "SELECT rolpassword FROM pg_authid WHERE rolname = $1;"
}

protect_database() {
  sql > /dev/null << SQL
$QUIET
DO \$\$
DECLARE item record;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$APP_USER') THEN
    CREATE ROLE $APP_USER;
  END IF;
  ALTER ROLE $APP_USER LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
  -- O sistema precisa ser dono das tabelas para aplicar as migrações.
  FOR item IN
    SELECT c.oid::regclass AS name, c.relkind AS kind FROM pg_class c
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
      -- A sequência de uma tabela muda de dono junto com ela.
      AND NOT EXISTS (
        SELECT 1 FROM pg_depend d
        WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
          AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')
          AND c.relkind = 'S')
  LOOP
    EXECUTE format('ALTER TABLE %s OWNER TO $APP_USER', item.name);
  END LOOP;
END
\$\$;
GRANT USAGE, CREATE ON SCHEMA public TO $APP_USER;
ALTER ROLE $APP_USER PASSWORD '$1';
ALTER ROLE CURRENT_USER PASSWORD '$2';
SQL
}

restore_database() {
  local undo_app
  if [[ -n "$old_app_hash" ]]; then
    undo_app="ALTER ROLE $APP_USER PASSWORD '$old_app_hash';"
  else
    undo_app="
      DO \$\$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$APP_USER') THEN
          REASSIGN OWNED BY $APP_USER TO CURRENT_USER;
          DROP OWNED BY $APP_USER;
          DROP ROLE $APP_USER;
        END IF;
      END \$\$;"
  fi
  sql <<< "$QUIET $undo_app ALTER ROLE CURRENT_USER PASSWORD '$old_admin_hash';" > /dev/null
}

start_containers() {
  docker compose --env-file "$ENV_FILE" --project-directory "$DIR" -f "$COMPOSE" \
    up -d --no-build --force-recreate > /dev/null 2>&1
}

# A página abre e o sistema lê o banco com o usuário e a senha dele.
is_healthy() {
  local host
  for _ in $(seq 1 30); do
    # O primeiro endereço aceito pelo sistema; 127.0.0.1 pode não estar na lista.
    host="$(docker exec "$WEB" printenv ALLOWED_HOSTS 2> /dev/null | cut -d, -f1)"
    if docker exec "$WEB" python manage.py migrate --check > /dev/null 2>&1 &&
      curl -fsS -o /dev/null --max-time 5 -H "Host: $host" "$URL" 2> /dev/null; then
      return 0
    fi
    sleep 2
  done
  return 1
}

# O banco pode estar parado ou desligando no meio da troca: responder uma vez não
# garante que continue no ar. A volta é uma transação só e pode ser repetida.
restore_with_patience() {
  for _ in $(seq 1 45); do
    # Se o container foi removido pela metade, só o compose consegue recriá-lo.
    docker start "$DB" > /dev/null 2>&1 || start_containers
    restore_database && return 0
    sleep 2
  done
  return 1
}

# O usuário realmente em uso não pode ser administrador nem criar bancos e usuários.
has_least_privilege() {
  local code="
from django.db import connection as c
k = c.cursor()
k.execute('SELECT current_user, rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication '
          'OR rolbypassrls FROM pg_roles WHERE rolname = current_user')
print(*k.fetchone())"
  [[ "$(docker exec "$WEB" python manage.py shell -v0 -c "$code" 2> /dev/null | tail -1)" \
    == "$APP_USER False" ]]
}

go_back() {
  local code=$?
  trap - EXIT
  [[ "$changed" == 1 ]] || exit "$code"
  set +e
  say "Algo falhou. Voltando ao estado anterior..."
  cp -p "$OLD_ENV" "$ENV_FILE" || say "ATENÇÃO: não consegui devolver o arquivo de ambiente."
  restore_with_patience || say "ATENÇÃO: não consegui devolver as senhas dentro do banco."
  start_containers
  if is_healthy; then
    rm -f "$OLD_ENV" "$ENV_FILE.novo"
    say "VOLTOU ao estado anterior, e o sistema está funcionando. Nada foi trocado."
  else
    say "ATENÇÃO: o sistema não voltou sozinho. Não repita: peça ajuda antes de continuar."
    say "O arquivo de ambiente anterior está em $OLD_ENV"
  fi
  exit 1
}

# 1. Conferências, sem alterar nada
type -P docker > /dev/null || stop "o Docker não foi encontrado."
type -P setsid > /dev/null || stop "o programa setsid não foi encontrado."
[[ -f "$ENV_FILE" ]] || stop "não achei o arquivo de ambiente."
[[ ! -e "$OLD_ENV" ]] || stop "há uma troca anterior não terminada ($OLD_ENV)."
for container in "$DB" "$WEB"; do
  [[ "$(docker inspect -f '{{.State.Running}}' "$container" 2> /dev/null)" == true ]] ||
    stop "o container $container não está ligado."
done
label() {
  docker inspect -f "{{index .Config.Labels \"com.docker.compose.project.$1\"}}" "$WEB"
}
DIR="$(label working_dir)"
COMPOSE="$(label config_files)"
[[ -f "$COMPOSE" ]] || stop "não achei o docker-compose.yml usado pelo deploy."
grep -q APP_DB_USER "$COMPOSE" || stop "a versão instalada ainda não aceita o usuário novo."
[[ -f "$DIR/scripts/preparar_deploy.sh" ]] || stop "não achei o script de cópia do banco."
is_healthy || stop "o sistema já não está funcionando agora."
old_admin_hash="$(role_hash current_user)" || true
[[ "$old_admin_hash" == SCRAM-SHA-256* ]] || stop "não consegui guardar a senha atual."
old_app_hash="$(role_hash "'$APP_USER'")" || stop "não consegui consultar o banco."

say "Vou copiar o banco, trocar as senhas e reiniciar o sistema (fora do ar por alguns segundos)."
read -r -p "Digite sim para continuar: " answer || true
[[ "$answer" == sim ]] || stop "você não confirmou."

# 2. Cópia do banco, a mesma do deploy
ENV_FILE="$ENV_FILE" DB_CONTAINER="$DB" WEB_CONTAINER="$WEB" bash "$DIR/scripts/preparar_deploy.sh" ||
  stop "a cópia do banco falhou."

# 3. Troca
new_password() { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
app_password="$(new_password)"
admin_password="$(new_password)"
[[ ${#app_password} == 64 && ${#admin_password} == 64 ]] || stop "não consegui gerar as senhas."

# Daqui até o fim, Ctrl-C ou a queda da conexão não interrompem a troca.
trap '' INT TERM HUP PIPE
say "Trocando as senhas. Aguarde: a partir daqui a troca não pode ser interrompida."
cp -p "$ENV_FILE" "$OLD_ENV" || {
  rm -f "$OLD_ENV"
  stop "não consegui guardar o arquivo de ambiente."
}
trap go_back EXIT
changed=1
{
  grep -Ev '^[[:space:]]*(export[[:space:]]+)?(POSTGRES_PASSWORD|APP_DB_USER|APP_DB_PASSWORD)=' \
    "$OLD_ENV" || true
  printf 'POSTGRES_PASSWORD=%s\nAPP_DB_USER=%s\nAPP_DB_PASSWORD=%s\n' \
    "$admin_password" "$APP_USER" "$app_password"
} > "$ENV_FILE.novo"
chmod 600 "$ENV_FILE.novo"
mv "$ENV_FILE.novo" "$ENV_FILE"
protect_database "$app_password" "$admin_password"
say "Banco alterado. Reiniciando o sistema..."
start_containers
is_healthy
has_least_privilege

# 4. Pronto
changed=0
trap - EXIT
rm -f "$OLD_ENV"
say "PRONTO: o sistema está funcionando, com senhas novas e um usuário sem poderes de administrador."
say "As senhas estão só em $ENV_FILE"
