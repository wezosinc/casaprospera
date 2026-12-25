"""Avisa sobre arquivos de ambiente com nome fora do padrão."""

import re
from pathlib import Path

from django.conf import settings
from django.core import checks

BRANCHES = "develop|homolog|main|demo"
VALID_NAME = re.compile(rf"\.env\.({BRANCHES})\.casaprospera(\.example)?")


def find_wrong_env_files(folder: Path) -> list[str]:
    names = {path.name for pattern in (".env*", "env.*") for path in folder.glob(pattern)}
    return sorted(name for name in names if not VALID_NAME.fullmatch(name))


@checks.register
def check_env_files(app_configs, **kwargs):
    """O sistema nunca lê esses arquivos; o aviso evita que alguém conte com eles."""
    return [
        checks.Warning(
            f"O arquivo {name} não é usado pelo sistema.",
            hint="Use só .env.<branch>.casaprospera (develop, homolog, main ou demo).",
            id="web.W001",
        )
        for name in find_wrong_env_files(settings.BASE_DIR)
    ]
