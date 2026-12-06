from visual_tools.terminal import BAR_WIDTH, LABEL_WIDTH, bars, markdown_table, short_number


def bar_lines(block: str) -> list[str]:
    lines = block.splitlines()
    assert lines[0] == "```" and lines[-1] == "```"
    return lines[1:-1]


def test_short_number_uses_k_m_b_with_one_decimal():
    assert short_number(950) == "950"
    assert short_number(13_437) == "13.4K"
    assert short_number(21_480_000) == "21.5M"
    assert short_number(1_360_000_000) == "1.4B"
    assert short_number(2_000_000) == "2.0M"
    assert short_number(-13_437) == "-13.4K"


def test_short_number_keeps_small_fractions():
    assert short_number(9.84) == "9.84"
    assert short_number(0) == "0"


def test_bars_scale_to_the_largest_value_and_align_labels():
    lines = bar_lines(bars(["a", "bbb"], [10, 5]))
    assert lines[0] == "a   " + "█" * BAR_WIDTH + "  10"
    assert lines[1] == "bbb " + "█" * (BAR_WIDTH // 2) + " " * (BAR_WIDTH - BAR_WIDTH // 2) + "  5"


def test_bars_show_at_least_one_block_for_tiny_values_and_none_for_zero_or_negative():
    lines = bar_lines(bars(["big", "tiny", "zero", "neg"], [1000, 1, 0, -5]))
    assert lines[1].split()[1] == "█"
    assert "█" not in lines[2] and "█" not in lines[3]
    assert lines[3].endswith("-5")


def test_bars_use_the_given_formatter():
    lines = bar_lines(bars(["x"], [12.3], fmt=lambda v: f"{v}%"))
    assert lines[0].endswith("12.3%")


def test_bars_of_nothing_is_empty():
    assert bars([], []) == ""


def test_markdown_table_formats_numbers_and_escapes_pipes():
    table = markdown_table(["name", "trips", "tip"], [{"name": "a|b", "trips": 1942968, "tip": 9.8456, "x": 1}])
    assert table.splitlines() == [
        "| name | trips | tip |",
        "| --- | ---: | ---: |",
        "| a\\|b | 1,942,968 | 9.85 |",
    ]


def test_markdown_table_truncates_and_says_so():
    rows = [{"n": i} for i in range(25)]
    lines = markdown_table(["n"], rows, limit=20).splitlines()
    assert lines[-1] == "5 more rows not shown."
    assert len(lines) == 2 + 20 + 1


def test_markdown_table_shows_none_as_empty_and_leaves_text_columns_left_aligned():
    lines = markdown_table(["a", "b"], [{"a": None, "b": "x"}]).splitlines()
    assert lines[1] == "| --- | --- |"
    assert lines[2] == "|  | x |"


def test_markdown_table_of_no_rows_says_so():
    assert markdown_table(["a"], []) == "No rows."


def test_bars_shorten_long_labels():
    line = bar_lines(bars(["x" * 40], [1]))[0]
    assert line.startswith("x" * (LABEL_WIDTH - 1) + "… ")
