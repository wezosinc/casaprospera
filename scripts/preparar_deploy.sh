#!/usr/bin/env bash
# Prepara o servidor antes do deploy: completa o arquivo de ambiente e copia o banco.
# Qualquer falha interrompe o deploy com a versão atual ainda no ar.
# Os logs do GitHub Actions podem ser públicos: não mostre valores nem dados.
set -euo pipefail
umask 077

# Um arquivo por branch: .env.<branch>.casaprospera
BRANCH="${GITHUB_REF_NAME:-homolog}"
ENV_FILE="${ENV_FILE:-$HOME/.config/casaprospera/.env.$BRANCH.casaprospera}"
# Nome usado até a edição 27; serve só para a primeira passagem ao nome novo.
OLD_ENV_FILE="${OLD_ENV_FILE:-$HOME/.config/wefinanceiro/$BRANCH.env}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups/wefinanceiro}"
DB_CONTAINER="${DB_CONTAINER:-wefinanceiro-db}"
WEB_CONTAINER="${WEB_CONTAINER:-wefinanceiro-web}"
DATA_DIR="${DATA_DIR:-/opt/wefinanceiro/postgres_data}"
# Com a chave pública do age neste arquivo, as cópias são criptografadas. Este
# servidor só consegue criá-las: a chave que abre fica fora dele.
BACKUP_KEY="${BACKUP_KEY:-$HOME/.config/casaprospera/backup.pub}"

fail() {
  echo "ERRO: $1" >&2
  exit 1
}

adopt_old_file() {
  [[ -f "$OLD_ENV_FILE" ]] || return 0
  if [[ -e "$ENV_FILE" ]]; then
    echo "Usando o arquivo de ambiente com o nome novo; o antigo é ignorado."
    return 0
  fi
  mkdir -p "$(dirname "$ENV_FILE")"
  # Copia com outro nome e só então renomeia, para nunca deixar um arquivo pela metade.
  cp "$OLD_ENV_FILE" "$ENV_FILE.novo"
  mv "$ENV_FILE.novo" "$ENV_FILE"
  echo "Configurações copiadas para o arquivo com o nome novo."
}

# Um nome incompleto não é usado, mas alguém pode contar com ele por engano.
warn_wrong_names() {
  local folder file
  for folder in "$(dirname "$ENV_FILE")" "$(dirname "${BASH_SOURCE[0]}")/.."; do
    for file in "$folder"/.env* "$folder"/env.*; do
      [[ -e "$file" ]] || continue
      [[ "$(basename "$file")" =~ ^\.env\.(develop|homolog|main|demo)\.casaprospera(\.example)?$ ]] ||
        echo "AVISO: $(basename "$file") não é usado. O nome certo é .env.<branch>.casaprospera."
    done
  done
}

prepare_key() {
  if [[ ! -e "$ENV_FILE" ]]; then
    local key
    key="$(head -c 48 /dev/urandom | base64 -w0 | tr '+/' '-_')"
    mkdir -p "$(dirname "$ENV_FILE")"
    printf 'SECRET_KEY=%s\n' "$key" > "$ENV_FILE"
    echo "Arquivo de ambiente criado com uma SECRET_KEY nova."
  fi
  grep -Eq '^SECRET_KEY=.{50,}$' "$ENV_FILE" ||
    fail "o arquivo de ambiente não tem uma SECRET_KEY com 50 caracteres ou mais."
  echo "SECRET_KEY conferida."
}

has_setting() {
  grep -Eq "^[[:space:]]*(export[[:space:]]+)?$1=.+" "$ENV_FILE"
}

add_setting() {
  # Só acrescenta: o que já está no arquivo nunca é alterado.
  [[ -z "$(tail -c 1 "$ENV_FILE")" ]] || printf '\n' >> "$ENV_FILE"
  printf '%s=%s\n' "$1" "$2" >> "$ENV_FILE"
}

# O docker-compose.yml não tem mais valores padrão para estas duas configurações. Em
# uma instalação que contava com eles, guarda os valores que estão em uso agora.
complete_settings() {
  local containers name value
  containers="$(docker ps -a --format '{{.Names}}')" || fail "o Docker não respondeu."
  for name in POSTGRES_PASSWORD ALLOWED_HOSTS; do
    has_setting "$name" && continue
    value=""
    if grep -Fxq "$WEB_CONTAINER" <<< "$containers"; then
      value="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$WEB_CONTAINER" |
        sed -n "s/^$name=//p")"
    elif [[ "$name" == POSTGRES_PASSWORD ]] &&
      ! grep -Fxq "$DB_CONTAINER" <<< "$containers" && is_first_install; then
      value="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    fi
    [[ "$value" =~ ^[A-Za-z0-9._,:@%+=/*-]+$ ]] ||
      fail "defina $name no arquivo de ambiente do servidor."
    add_setting "$name" "$value"
    echo "$name acrescentada ao arquivo de ambiente."
  done
}

read_setting() {
  sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$1=//p" "$ENV_FILE" | tail -n 1
}

# Chave dos códigos usados no lugar de nomes e e-mails. Nunca é trocada aqui.
prepare_pseudonym_key() {
  if ! has_setting PSEUDONYMIZATION_KEY; then
    # Uma chave nova com um número antigo misturaria códigos de chaves diferentes.
    if has_setting PSEUDONYMIZATION_KEY_VERSION || has_setting PSEUDONYMIZATION_OLD_KEYS; then
      fail "falta PSEUDONYMIZATION_KEY, mas há uma versão dela. Devolva a chave (docs/08)."
    fi
    add_setting PSEUDONYMIZATION_KEY "$(head -c 48 /dev/urandom | base64 -w0 | tr '+/' '-_')"
    echo "PSEUDONYMIZATION_KEY nova acrescentada ao arquivo de ambiente."
  fi
  local key
  key="$(read_setting PSEUDONYMIZATION_KEY)"
  ((${#key} >= 32)) || fail "a PSEUDONYMIZATION_KEY precisa ter 32 caracteres ou mais."
  [[ "$key" != "$(read_setting SECRET_KEY)" ]] ||
    fail "a PSEUDONYMIZATION_KEY não pode ser igual à SECRET_KEY."
  echo "PSEUDONYMIZATION_KEY conferida."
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
  local target partial is_encrypted=0
  target="$BACKUP_DIR/wefinanceiro-$(date +%Y%m%d-%H%M%S).dump"
  partial="$target.incompleta"
  if [[ -e "$BACKUP_KEY" ]]; then
    is_encrypted=1
    command -v age > /dev/null || fail "há uma chave para as cópias, mas falta o programa age."
    target="$target.age"
    # Fica na memória até ser criptografada, e não no disco.
    partial="$(mktemp -p /dev/shm)" || fail "não foi possível usar a memória para a cópia."
    # shellcheck disable=SC2064  # O nome do arquivo é fixado agora.
    trap "rm -f '$partial' '$target.incompleta'" EXIT
  fi
  [[ ! -e "$target" ]] || fail "já existe uma cópia com este nome."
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
  if [[ "$is_encrypted" == 1 ]]; then
    age -R "$BACKUP_KEY" -o "$target.incompleta" "$partial" ||
      fail "não foi possível criptografar a cópia."
    rm -f "$partial"
    partial="$target.incompleta"
  fi
  mv "$partial" "$target"
  echo "Banco copiado: $(basename "$target") ($(stat -c %s "$target") bytes)."
  count_backups
}

count_backups() {
  # Só avisa: apagar cópias é uma decisão de quem cuida do servidor.
  local total
  total="$(find "$BACKUP_DIR" -maxdepth 1 -name 'wefinanceiro-*.dump*' | wc -l)"
  if ((total > 30)); then
    echo "AVISO: há $total cópias do banco. Avalie apagar as mais antigas."
  fi
}

warn_wrong_names
adopt_old_file
prepare_key
complete_settings
prepare_pseudonym_key
backup_database
