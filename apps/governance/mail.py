"""Envio de mensagens sem servidor SMTP."""

from django.core.mail.backends.console import EmailBackend


class ReadableConsoleBackend(EmailBackend):
    """Imprime a mensagem sem codificação, para o link poder ser copiado do log.

    O backend padrão do Django quebra linhas longas no formato quoted-printable.
    """

    def write_message(self, message):
        self.stream.write(
            f"Para: {', '.join(message.to)}\nAssunto: {message.subject}\n\n"
            f"{message.body}\n{'-' * 79}\n"
        )
