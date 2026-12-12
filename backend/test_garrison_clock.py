from queue import Queue
from threading import Event

from backend.app.services.garrison_clock import PcGarrisonClock


def test_clock_switch_discards_inflight_sample_and_clears_on_disable():
    samples = Queue()
    started, release = Event(), Event()
    owner = (1, (2, 3., 4))
    view = {
        'captureSessionId': 'match', 'round': 1, 'phase': 4, 'observedSeatCode': 0,
        '_clockEpoch': 1, 'battleClock': {'sourceFrame': 10, 'seconds': 1.},
    }

    def read(_owner, guard):
        if guard == 'first-board':
            started.set()
            assert release.wait(2.)
            return {'sourceFrame': 20, 'seconds': 2.}
        return {'sourceFrame': 3, 'seconds': .1}

    clock = PcGarrisonClock(read, lambda: owner, samples.put)
    try:
        before = clock.synchronize(owner, 'first-board', view)
        assert started.wait(2.)
        after = clock.synchronize(owner, 'next-board', {
            **view, 'round': 2, '_clockEpoch': 2, 'battleClock': {'sourceFrame': 2, 'seconds': .08},
        })
        release.set()
        assert after['clockGeneration'] != before['clockGeneration']
        assert samples.get(timeout=2.) is None
        assert samples.get(timeout=2.) == {
            'clockGeneration': after['clockGeneration'], 'captureSessionId': 'match',
            'battleClock': {'sourceFrame': 3, 'seconds': .1},
        }
        clock.bind(None)
        assert samples.get(timeout=2.) is None
    finally:
        release.set()
        clock.close()
