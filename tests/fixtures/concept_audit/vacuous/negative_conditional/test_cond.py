import pytest


@pytest.mark.skipif(True, reason='conditional')
def test_cond():
    assert True
