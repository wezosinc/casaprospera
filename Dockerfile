FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .

# Estas chaves valem só para este comando. Com DEBUG=1, os nomes dos arquivos
# estáticos sairiam sem o código do conteúdo, usado em produção.
RUN SECRET_KEY=somente-para-o-build \
  PSEUDONYMIZATION_KEY=somente-para-o-build-dos-arquivos-estaticos python manage.py collectstatic --noinput

# A aplicação roda sem privilégios; o código pertence ao root e é só leitura.
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin app
USER app

EXPOSE 8000

CMD ["sh", "scripts/iniciar.sh"]
