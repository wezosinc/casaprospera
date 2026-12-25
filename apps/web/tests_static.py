import re
import tempfile
from pathlib import Path

from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

HASHED_STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "config.storage.HashedStaticFilesStorage"},
}


class HashedStaticFilesTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        settings = override_settings(STORAGES=HASHED_STORAGES, STATIC_ROOT=self.root)
        settings.enable()
        self.addCleanup(settings.disable)

    def test_page_uses_addresses_that_change_with_the_content(self):
        call_command("collectstatic", interactive=False, verbosity=0)
        html = self.client.get(reverse("web:app_login")).content.decode()
        for pattern in (
            r"/static/(web/css/suite-dark\.[0-9a-f]{12}\.css)",
            r"/static/(web/img/icone\.[0-9a-f]{12}\.svg)",
        ):
            name = re.search(pattern, html)
            self.assertIsNotNone(name, pattern)
            self.assertTrue((self.root / name[1]).is_file())

    def test_missing_manifest_does_not_break_the_page(self):
        response = self.client.get(reverse("web:app_login"))
        self.assertContains(response, "/static/web/css/suite-dark.css")


class StaticReferencesTests(TestCase):
    def test_templates_use_the_static_tag(self):
        templates = Path(__file__).parent / "templates"
        for path in templates.rglob("*.html"):
            text = path.read_text()
            self.assertNotIn("/static/", text, path.name)
            for name in re.findall(r"{% static '([^']+)' %}", text):
                self.assertIsNotNone(finders.find(name), name)

    def test_development_keeps_simple_names(self):
        self.assertEqual(
            staticfiles_storage.url("web/css/suite-dark.css"),
            "/static/web/css/suite-dark.css",
        )

    def test_inline_icons_have_a_size_without_css(self):
        templates = Path(__file__).parent / "templates"
        for path in templates.rglob("*.html"):
            for tag in re.findall(r"<svg[^>]*>", path.read_text()):
                self.assertRegex(tag, r'width="\d+" height="\d+"', path.name)
