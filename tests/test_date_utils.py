import unittest
from datetime import date

from date_utils import is_valid_for_today


class TestIsValidForToday(unittest.TestCase):
    def test_other_date_always_false(self):
        item = {"box_date_type": "OTHER_DATE", "box_date_label": "12/25"}
        self.assertFalse(is_valid_for_today(item, today=date(2026, 12, 25)))

    def test_single_slash_date(self):
        item = {"box_date_type": "TODAY_ONLY", "box_date_label": "12/25(金)限り"}
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 25)))
        self.assertFalse(is_valid_for_today(item, today=date(2026, 12, 24)))

    def test_fullwidth_and_year_prefix(self):
        item = {"box_date_type": "TODAY_ONLY", "box_date_label": "２０２６年１２月２５日（金）"}
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 25)))
        self.assertFalse(is_valid_for_today(item, today=date(2026, 12, 26)))

    def test_normal_range(self):
        item = {"box_date_type": "PERIOD_VALID", "box_date_label": "11/17(火)〜20(金)"}
        self.assertFalse(is_valid_for_today(item, today=date(2026, 11, 16)))
        self.assertTrue(is_valid_for_today(item, today=date(2026, 11, 17)))
        self.assertTrue(is_valid_for_today(item, today=date(2026, 11, 19)))
        self.assertTrue(is_valid_for_today(item, today=date(2026, 11, 20)))
        self.assertFalse(is_valid_for_today(item, today=date(2026, 11, 21)))

    def test_year_wrap_around_range(self):
        item = {"box_date_type": "PERIOD_VALID", "box_date_label": "12/28(月)〜1/3(日)"}
        self.assertFalse(is_valid_for_today(item, today=date(2026, 12, 27)))
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 28)))
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 31)))
        self.assertTrue(is_valid_for_today(item, today=date(2027, 1, 1)))
        self.assertTrue(is_valid_for_today(item, today=date(2027, 1, 3)))
        self.assertFalse(is_valid_for_today(item, today=date(2027, 1, 4)))

    def test_month_wrap_omitted_end_month(self):
        item_dec = {"box_date_type": "PERIOD_VALID", "box_date_label": "12/29〜3"}
        self.assertTrue(is_valid_for_today(item_dec, today=date(2026, 12, 30)))
        self.assertTrue(is_valid_for_today(item_dec, today=date(2027, 1, 2)))
        self.assertFalse(is_valid_for_today(item_dec, today=date(2026, 12, 28)))
        self.assertFalse(is_valid_for_today(item_dec, today=date(2027, 1, 4)))

        item_jan = {"box_date_type": "PERIOD_VALID", "box_date_label": "1月30日〜2日"}
        self.assertTrue(is_valid_for_today(item_jan, today=date(2026, 1, 31)))
        self.assertTrue(is_valid_for_today(item_jan, today=date(2026, 2, 1)))
        self.assertFalse(is_valid_for_today(item_jan, today=date(2026, 2, 3)))

    def test_kanji_single_date(self):
        item = {"box_date_type": "TODAY_ONLY", "box_date_label": "12月25日限り"}
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 25)))
        self.assertFalse(is_valid_for_today(item, today=date(2026, 12, 24)))

    def test_discrete_enumerated_dates_not_treated_as_range(self):
        item = {"box_date_type": "PERIOD_VALID", "box_date_label": "12/24・26限定"}
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 24)))
        self.assertFalse(is_valid_for_today(item, today=date(2026, 12, 25)))
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 26)))

        kanji_enum = {"box_date_type": "PERIOD_VALID", "box_date_label": "12月24日・26日"}
        self.assertFalse(is_valid_for_today(kanji_enum, today=date(2026, 12, 25)))
        self.assertTrue(is_valid_for_today(kanji_enum, today=date(2026, 12, 26)))

    def test_until_date_expression(self):
        item = {"box_date_type": "PERIOD_VALID", "box_date_label": "〜12/26まで"}
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 25)))
        self.assertTrue(is_valid_for_today(item, today=date(2026, 12, 26)))
        self.assertFalse(is_valid_for_today(item, today=date(2026, 12, 27)))

        year_end_until = {"box_date_type": "PERIOD_VALID", "box_date_label": "1月3日まで"}
        self.assertTrue(is_valid_for_today(year_end_until, today=date(2026, 12, 31)))
        self.assertTrue(is_valid_for_today(year_end_until, today=date(2027, 1, 3)))
        self.assertFalse(is_valid_for_today(year_end_until, today=date(2027, 1, 4)))

    def test_day_only_and_duration_labels(self):
        self.assertTrue(
            is_valid_for_today({"box_date_type": "TODAY_ONLY", "box_date_label": "25日限り"}, today=date(2026, 12, 25))
        )
        self.assertFalse(
            is_valid_for_today({"box_date_type": "TODAY_ONLY", "box_date_label": "25日限り"}, today=date(2026, 12, 24))
        )
        # 「3日間限り」は「3日」として誤認せず有効扱い
        self.assertTrue(
            is_valid_for_today({"box_date_type": "PERIOD_VALID", "box_date_label": "3日間限り"}, today=date(2026, 12, 25))
        )

    def test_dateless_always_on_labels(self):
        for label in ["毎日この価格", "期間限定", ""]:
            self.assertTrue(
                is_valid_for_today({"box_date_type": "PERIOD_VALID", "box_date_label": label}, today=date(2026, 12, 25))
            )


if __name__ == "__main__":
    unittest.main()
