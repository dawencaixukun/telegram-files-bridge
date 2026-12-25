import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class CloudCardPathTest(unittest.TestCase):
    def test_card_has_no_path_line(self):
        # 卡片不显示 onedrive/yello/ 路径行，完整路径在详情弹窗里
        tpl = (ROOT / "templates/partials/_cloud_cards.html").read_text(encoding="utf-8")
        self.assertNotIn('class="cloud-path"', tpl)

    def test_rows_carry_cloud_dir(self):
        src = (ROOT / "services/archive_service.py").read_text(encoding="utf-8")
        self.assertEqual(src.count('"cloud_dir":'), 2)


if __name__ == "__main__":
    unittest.main()
