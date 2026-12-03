import datetime
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('backlog_search', Path(__file__).parents[1] / 'scripts/backlog-search.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

NOW = datetime.datetime(2026, 12, 3, tzinfo=datetime.timezone.utc)
MONTH = datetime.timedelta(days=30)


def ago(days):
    return (NOW - datetime.timedelta(days=days)).isoformat().replace('+00:00', 'Z')


class MoviesTest(unittest.TestCase):
    def test_never_searched_first_then_oldest(self):
        movies = [{'id': 1, 'lastSearchTime': ago(40)}, {'id': 2}, {'id': 3, 'lastSearchTime': ago(90)}]
        self.assertEqual([m['id'] for m in module.pick_movies(movies, set(), NOW, 5, MONTH)], [2, 3, 1])

    def test_recently_searched_queued_and_unreleased_are_skipped(self):
        movies = [{'id': 1, 'lastSearchTime': ago(3)}, {'id': 2}, {'id': 3, 'isAvailable': False}, {'id': 4}]
        self.assertEqual([m['id'] for m in module.pick_movies(movies, {2}, NOW, 5, MONTH)], [4])

    def test_limit(self):
        movies = [{'id': i} for i in range(10)]
        self.assertEqual(len(module.pick_movies(movies, set(), NOW, 5, MONTH)), 5)


class SeasonsTest(unittest.TestCase):
    def ep(self, id, series, season, searched=None, aired=100):
        return {'id': id, 'seriesId': series, 'seasonNumber': season, 'airDateUtc': ago(aired),
                'lastSearchTime': ago(searched) if searched is not None else None}

    def test_grouped_by_season_oldest_first(self):
        eps = [self.ep(1, 10, 1, 60), self.ep(2, 10, 1, 50), self.ep(3, 20, 2), self.ep(4, 10, 2, 45)]
        picked = module.pick_seasons(eps, set(), NOW, 3, MONTH)
        # A season's age is its most recent search: (10, 1) was last searched 50 days ago.
        self.assertEqual([k for k, _ in picked], [(20, 2), (10, 1), (10, 2)])
        self.assertEqual(len(picked[1][1]), 2)

    def test_season_with_a_recent_search_waits(self):
        eps = [self.ep(1, 10, 1, 60), self.ep(2, 10, 1, 5)]
        self.assertEqual(module.pick_seasons(eps, set(), NOW, 3, MONTH), [])

    def test_unaired_and_queued_episodes_are_ignored(self):
        eps = [self.ep(1, 10, 1, aired=-7), self.ep(2, 10, 2)]
        self.assertEqual(module.pick_seasons(eps, {2}, NOW, 3, MONTH), [])
        self.assertEqual([k for k, _ in module.pick_seasons(eps, set(), NOW, 3, MONTH)], [(10, 2)])


if __name__ == '__main__':
    unittest.main()
