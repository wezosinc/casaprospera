from django.apps import AppConfig


class GovernanceConfig(AppConfig):
    name = "apps.governance"

    def ready(self) -> None:
        from django.contrib.admin.models import LogEntry
        from django.contrib.auth import get_user_model

        from .pseudonyms import describe_user

        # O Admin escreve o usuário em muitos lugares (títulos, listas de escolha,
        # histórico, exclusão). Aqui, todos passam a mostrar o código. As telas da
        # família usam os campos, e não este texto.
        get_user_model().__str__ = describe_user
        # Aparece ao excluir um usuário, com o nome do que ele tinha alterado.
        LogEntry.__str__ = lambda entry: f"Registro {entry.pk} do histórico"
