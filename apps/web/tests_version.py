from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.governance.services import create_family
from config.api import api
from config.settings import read_version


class VersionTests(TestCase):
    def test_footer_on_public_signed_in_and_manager_pages(self):
        text = f"CasaPróspera 27 · versão {read_version()}</footer>"
        for url in ("/suite/", "/app/login/", "/gestor/login/", "/app/esqueci-senha/"):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), text, count=1)
        user = get_user_model().objects.create_superuser("ana", password="x")
        create_family(user=user, name="Casa", display_name="Ana")
        self.client.force_login(user)
        for url in ("/app/", "/app/lancamentos/", "/gestor/", "/plataforma/"):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), text, count=1)

    def test_version_has_one_source(self):
        content = (settings.BASE_DIR / "pyproject.toml").read_text()
        self.assertTrue(read_version())
        self.assertIn(f'version = "{read_version()}"', content)
        self.assertEqual(api.version, read_version())

    def test_missing_file_does_not_break_the_page(self):
        with mock.patch("config.settings.BASE_DIR", Path("/nao-existe")):
            self.assertEqual(read_version(), "")
        with self.settings(APP_VERSION=""):
            page = self.client.get("/suite/")
        self.assertContains(page, "CasaPróspera 27</footer>")
