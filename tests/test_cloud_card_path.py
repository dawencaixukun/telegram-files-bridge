import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class CloudCardPathTest(unittest.TestCase):
    def test_path_line_shows_dir_not_filename(self):
        tpl = (ROOT / "templates/partials/_cloud_cards.html").read_text(encoding="utf-8")
        self.assertIn('class="cloud-path" title="{{ f.cloud_path }}">{{ f.cloud_dir', tpl)
        self.assertNotIn('class="cloud-path" title="{{ f.cloud_path }}">{{ f.cloud_path }}', tpl)

    def test_rows_carry_cloud_dir(self):
        src = (ROOT / "services/archive_service.py").read_text(encoding="utf-8")
        self.assertEqual(src.count('"cloud_dir":'), 2)


if __name__ == "__main__":
    unittest.main()
