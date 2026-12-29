from types import SimpleNamespace

from dimsechord._cache import MemoryCachedSeries
from dimsechord._pull_engine import PullEngine
from tests.factories import make_instance


class _EvictingMemoryCache:
    # First get_series_from_memory call per series is a hit; any later call
    # misses, simulating an eviction between the completeness check and the
    # per-series read on the iter_study fast path.
    def __init__(self, entries: dict[str, MemoryCachedSeries]) -> None:
        self._entries = entries
        self._served: set[str] = set()
        self.series_uids_requested: list[str] = []

    def get_series_from_memory(self, _study_uid: str, series_uid: str):
        self.series_uids_requested.append(series_uid)
        if series_uid in self._served:
            return None
        self._served.add(series_uid)
        return self._entries.get(series_uid)


def test_iter_study_fast_path_survives_eviction_between_check_and_read() -> None:
    study = "1.2.826.0.1.3680043.8.498.1"
    series_a = "1.2.826.0.1.3680043.8.498.2"
    series_b = "1.2.826.0.1.3680043.8.498.3"
    entries = {
        s: MemoryCachedSeries(
            study_uid=study,
            series_uid=s,
            instances={
                f"{s}.1": make_instance(study, s, f"{s}.1"),
                f"{s}.2": make_instance(study, s, f"{s}.2"),
            },
            cached_at=0.0,
        )
        for s in (series_a, series_b)
    }
    cache = _EvictingMemoryCache(entries)
    # pool/scp/pacs are only stored by __init__, never touched on the fast path.
    eng = PullEngine(SimpleNamespace(), SimpleNamespace(), cache, SimpleNamespace())

    got = list(eng.iter_study(study, [series_a, series_b]))

    assert got == [
        entries[series_a].instances[f"{series_a}.1"],
        entries[series_a].instances[f"{series_a}.2"],
        entries[series_b].instances[f"{series_b}.1"],
        entries[series_b].instances[f"{series_b}.2"],
    ]
    # The completeness check must not burn the single hit per series.
    assert cache.series_uids_requested == [series_a, series_b]
