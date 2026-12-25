from pathlib import Path

from django.conf import settings
from django.core.management import BaseCommand, CommandError, call_command
from django.db import connection
from django.utils import timezone

from apps.web.demo_data import create_demo_data


class Command(BaseCommand):
    help = "Recria, do zero, o banco temporário da demonstração (só com DEMO=1)."
    # As verificações abrem o banco, que ainda não existe.
    requires_system_checks = []

    def handle(self, *args, **options):
        if not settings.DEMO:
            raise CommandError("Este comando só funciona com DEMO=1.")
        path = Path(settings.DATABASES["default"]["NAME"])
        connection.close()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm", "-journal"):
            path.with_name(path.name + suffix).unlink(missing_ok=True)
        call_command("migrate", interactive=False, verbosity=0)
        create_demo_data(timezone.localdate())
        self.stdout.write("Demonstração pronta, com os dados iniciais.")
