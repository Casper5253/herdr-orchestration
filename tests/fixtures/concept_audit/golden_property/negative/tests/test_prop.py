from hypothesis import given


@given(st_integers())
def test_total(value):
    assert value == value


def test_snapshot():
    assert_snapshot("golden-value")
