#!/usr/bin/env bash
# Prepara o servidor antes do deploy: garante a SECRET_KEY e copia o banco.
# Qualquer falha interrompe o deploy com a versão atual ainda no ar.
# Os logs do GitHub Actions podem ser públicos: não mostre valores nem dados.
set -euo pipefail
umask 077

ENV_FILE="${ENV_FILE:-$HOME/.config/wefinanceiro/homolog.env}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups/wefinanceiro}"
DB_CONTAINER="${DB_CONTAINER:-wefinanceiro-db}"
DATA_DIR="${DATA_DIR:-/opt/wefinanceiro/postgres_data}"

fail() {
  echo "ERRO: $1" >&2
  exit 1
}

prepare_key() {
  if [[ ! -e "$ENV_FILE" ]]; then
    local key
    key="$(head -c 48 /dev/urandom | base64 -w0 | tr '+/' '-_')"
    mkdir -p "$(dirname "$ENV_FILE")"
    printf 'SECRET_KEY=%s\n' "$key" > "$ENV_FILE"
    echo "Arquivo de ambiente criado com uma SECRET_KEY nova."
  fi
  # Um arquivo que já existe nunca é alterado aqui.
  grep -Eq '^SECRET_KEY=.{50,}$' "$ENV_FILE" ||
    fail "o arquivo de ambiente não tem uma SECRET_KEY com 50 caracteres ou mais."
  echo "SECRET_KEY conferida."
}

is_first_install() {
  # Sem permissão para listar a pasta, considera que ela tem dados.
  [[ ! -e "$DATA_DIR" ]] && return 0
  local content
  content="$(ls -A "$DATA_DIR" 2>/dev/null)" && [[ -z "$content" ]]
}

backup_database() {
  local containers running
  # Se o Docker não responder, para aqui em vez de supor que não há banco.
  containers="$(docker ps -a --format '{{.Names}}')" || fail "o Docker não respondeu."
  if ! grep -Fxq "$DB_CONTAINER" <<< "$containers"; then
    is_first_install || fail "há dados do banco, mas o container dele não existe."
    echo "Primeira instalação: não há banco para copiar."
    return
  fi
  running="$(docker inspect -f '{{.State.Running}}' "$DB_CONTAINER")"
  [[ "$running" == "true" ]] || fail "o container do banco está parado."

  mkdir -p "$BACKUP_DIR"
  local target partial
  target="$BACKUP_DIR/wefinanceiro-$(date +%Y%m%d-%H%M%S).dump"
  [[ ! -e "$target" ]] || fail "já existe uma cópia com este nome."
  partial="$target.incompleta"
  # shellcheck disable=SC2016  # As variáveis são as do container.
  if ! docker exec "$DB_CONTAINER" \
    sh -c 'exec pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$partial"; then
    rm -f "$partial"
    fail "não foi possível copiar o banco."
  fi
  if [[ ! -s "$partial" ]] ||
    ! docker exec -i "$DB_CONTAINER" pg_restore --list < "$partial" > /dev/null; then
    rm -f "$partial"
    fail "a cópia do banco não pôde ser lida."
  fi
  mv "$partial" "$target"
  echo "Banco copiado: $(basename "$target") ($(stat -c %s "$target") bytes)."
}

prepare_key
backup_database
