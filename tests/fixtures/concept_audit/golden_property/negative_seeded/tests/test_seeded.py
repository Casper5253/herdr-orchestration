import random


def test_seeded():
    rng = random.Random(0)
    for _ in range(10):
        assert rng.uniform(0, 1) >= 0


def test_snapshot():
    assert_snapshot("golden-value")
