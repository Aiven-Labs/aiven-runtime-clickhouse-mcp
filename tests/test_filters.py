import pytest

from visual_tools.filters import DAYS, PAYMENT_TYPES, Filters


def test_no_filters_add_no_conditions():
    f = Filters()
    assert not f.active
    assert f.conditions() == []
    assert f.describe() == ""


def test_each_filter_becomes_one_condition():
    f = Filters(start="2010-01", end="2010-06", payment="free", days="weekends")
    assert f.active
    assert f.conditions() == [
        "day >= toDate('2010-01-01')",
        "day < addMonths(toDate('2010-06-01'), 1)",
        "payment_type = 'no_charge'",
        "toDayOfWeek(day) >= 6",
    ]


def test_weekdays_are_monday_to_friday():
    assert Filters(days="weekdays").conditions() == ["toDayOfWeek(day) <= 5"]


def test_empty_strings_mean_no_filter():
    assert Filters(start="", end="", payment="", days="").conditions() == []


def test_describe_names_the_active_filters():
    assert Filters(payment="credit", days="weekends").describe() == "credit trips, weekends only"
    assert Filters(start="2010-01", end="2010-06").describe() == "2010-01 to 2010-06"
    assert Filters(start="2010-03").describe() == "from 2010-03"
    assert Filters(end="2009-12").describe() == "up to 2009-12"


@pytest.mark.parametrize("month", ["2010-13", "2010-1", "10-01", "2010-01-01", "2010-01'; DROP TABLE x; --"])
def test_months_must_be_yyyy_mm(month):
    with pytest.raises(ValueError, match="YYYY-MM"):
        Filters(start=month)
    with pytest.raises(ValueError, match="YYYY-MM"):
        Filters(end=month)


def test_start_after_end_is_rejected():
    with pytest.raises(ValueError, match="start month 2010-06 is after the end month 2010-01"):
        Filters(start="2010-06", end="2010-01")


def test_payment_and_days_must_be_known_values():
    with pytest.raises(ValueError, match="payment must be one of all, cash, credit"):
        Filters(payment="bitcoin")
    with pytest.raises(ValueError, match="days must be one of all, weekdays, weekends"):
        Filters(days="holidays")


def test_the_lists_offered_to_users_match_what_is_accepted():
    assert list(PAYMENT_TYPES) == ["cash", "credit", "free", "dispute", "unknown"]
    assert DAYS == ("all", "weekdays", "weekends")
