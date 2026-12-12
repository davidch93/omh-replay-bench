"""The statistics behind a score and a comparison, against values that follow from their definitions."""

import pytest

from replay_bench.domain import stats

Z2 = 1.959963984540054**2


def test_the_sign_test_of_11_against_1_is_13_in_2048() -> None:
    # Two-sided: 2 * P(X <= 1) for X ~ Binomial(12, 1/2) = 2 * (1 + 12) / 4096.
    assert stats.sign_test(11, 1) == pytest.approx(13 / 2048)


def test_the_sign_test_does_not_care_which_way_the_pairs_lean() -> None:
    assert stats.sign_test(1, 11) == stats.sign_test(11, 1)


@pytest.mark.parametrize(("up", "down"), [(0, 0), (3, 3)])
def test_the_sign_test_of_a_balance_is_1(up: int, down: int) -> None:
    assert stats.sign_test(up, down) == 1


def test_one_seed_draws_one_interval_and_another_seed_another() -> None:
    # Few resamples, so the interval moves with the draw: at 10,000 it barely moves, and a seed left unused would pass.
    differences = [1, 0, 2, -1, 0, 1, 3, 0, 1, 1]

    first, again, other = (stats.paired_bootstrap(differences, seed=seed, resamples=20) for seed in (1, 1, 3))

    assert first == again != other


def test_the_interval_holds_the_observed_sum_of_differences() -> None:
    differences = [1, 0, 2, -1, 0, 1, 3, 0, 1, 1]

    low, high = stats.paired_bootstrap(differences, seed=5)

    assert low < sum(differences) < high


def test_differences_that_never_vary_give_an_interval_of_one_point() -> None:
    assert stats.paired_bootstrap([2, 2, 2], seed=1, resamples=100) == (6, 6)


def test_no_items_give_an_interval_at_zero() -> None:
    assert stats.paired_bootstrap([], seed=1) == (0, 0)


def test_the_wilson_interval_of_no_successes_ends_at_z2_over_trials_plus_z2() -> None:
    # With no successes the score interval's upper end is z^2 / (n + z^2), and its lower end is 0.
    assert stats.wilson(0, 10) == pytest.approx((0.0, Z2 / (10 + Z2)))


def test_the_wilson_interval_of_all_successes_starts_at_trials_over_trials_plus_z2() -> None:
    assert stats.wilson(10, 10) == pytest.approx((10 / (10 + Z2), 1.0))


def test_the_wilson_interval_of_no_trials_is_everything() -> None:
    assert stats.wilson(0, 0) == (0.0, 1.0)
