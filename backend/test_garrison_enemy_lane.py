"""Publication and generation guards for the independent PC enemy worker."""
from threading import Event
from time import monotonic

from backend.app.services.garrison_enemy_lane import PcEnemyLane
from backend.test_garrison_host_runtime import wait_for

OWNER = (1, (22, 1234., 1))
GUARD = ('scene-digest', ((1, 'digest'),))


def scene(frame, epoch=1):
    return {'captureSessionId': 'same-match', 'stageId': 'stage', 'round': 11, 'phase': 4,
            'observedSeatCode': 1, 'selfSeat': 1, '_clockEpoch': epoch, 'battleClock': {'sourceFrame': frame},
            'fieldStates': {'battleEnemies': {'collectionState': 'unavailable', 'sourceFrame': None}}, 'meta': {}}


def enemies(frame, items=None):
    return {'battleEnemies': {'sourceFrame': frame, 'seat': 1, 'items': items or []}, 'latestKnownFrame': frame}


def test_independent_frames_while_slow_scene_is_outstanding_and_scope_retirement():
    entered, resume, next_read = Event(), Event(), Event()
    calls = []

    def read(owner, guard):
        assert (owner, guard) == (OWNER, GUARD)
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            assert resume.wait(3)
        if len(calls) == 3:
            next_read.set()
            resume.wait(3)
        return enemies(100 + len(calls))

    received = []
    lane = PcEnemyLane(read, lambda: OWNER, lambda: received.append(lane.take_pending()), list)
    try:
        original = scene(100)
        assert lane.project(OWNER, GUARD, original)['enemyGeneration'] == 1
        assert entered.wait(2)
        resume.set()
        wait_for(lambda: len(received) >= 2)
        # The slow snapshot cannot include an enemy frame that is still in its future.
        assert lane.project(OWNER, GUARD, scene(100)).get('battleEnemies') is None
        full = lane.project(OWNER, GUARD, scene(101))
        assert full['battleEnemies']['sourceFrame'] == 101
        assert full['enemyRevision'] == received[0][1]['enemyRevision']
        assert received[1][1]['enemyRevision'] > full['enemyRevision']
        lane.bind(None)
        assert received[-1] == (True, None)
        assert lane.take_pending() == (False, None)
    finally:
        resume.set()
        wait_for(lane.close)


def test_late_read_after_unbind_and_rebind_cannot_land_in_same_public_scope():
    entered, release, keep_new_read = Event(), Event(), Event()
    calls = []

    def read(owner, guard):
        calls.append(guard)
        if len(calls) == 1:
            entered.set()
            release.wait(3)
            return enemies(50)
        keep_new_read.wait(3)
        return enemies(51)

    lane = PcEnemyLane(read, lambda: OWNER, lambda: None, list)
    try:
        lane.project(OWNER, GUARD, scene(40))
        assert entered.wait(2)
        lane.bind(None)
        lane.project(OWNER, GUARD, scene(40))
        release.set()
        wait_for(lambda: len(calls) == 2)
        assert lane.take_pending() == (True, None)
        keep_new_read.set()
        result = wait_for(lambda: lane.take_pending()[1])
        assert result['battleEnemies']['sourceFrame'] == 51
    finally:
        release.set()
        keep_new_read.set()
        wait_for(lane.close)


def test_failure_and_same_frame_recovery_keep_verified_frame_and_coalesce_notifications():
    def read(owner, guard):
        gate.wait(3)
        return enemies(1)

    gate = Event()
    notifications = []
    lane = PcEnemyLane(read, lambda: OWNER, lambda: notifications.append(True), list)
    try:
        lane.project(OWNER, GUARD, scene(8))
        target = lane._target
        lane._complete(target, enemies(9))
        current = lane.take_pending()[1]
        failure = {'latestKnownFrame': 11, 'issues': {'battleEnemies': 'CAPTURE.FRAME_INCONSISTENT'}}
        lane._complete(target, failure)
        held = lane.take_pending()[1]
        assert held['battleEnemies']['sourceFrame'] == 9
        assert held['fieldStates']['battleEnemies']['observedAt'] == current['fieldStates']['battleEnemies']['observedAt']
        assert held['fieldStates']['battleEnemies']['collectionState'] == 'last_known'
        assert lane.project(OWNER, GUARD, scene(10))['fieldStates']['battleEnemies']['collectionState'] == 'current'
        lane._complete(target, {**enemies(9), 'latestKnownFrame': 11})
        recovered = lane.take_pending()[1]
        assert recovered['enemyRevision'] > held['enemyRevision']
        assert recovered['fieldStates']['battleEnemies']['collectionState'] == 'current'
        lane._recent[-1] = monotonic() - 3, recovered
        lane._complete(target, {**enemies(9), 'latestKnownFrame': 11})
        assert lane.project(OWNER, GUARD, scene(11))['fieldStates']['battleEnemies']['collectionState'] == 'current'
        lane._complete(target, enemies(8))
        assert lane.take_pending() == (False, None)
    finally:
        gate.set()
        wait_for(lane.close)


def test_name_projection_fault_recovers_on_next_read_without_losing_source_or_worker():
    frames = []
    def names(rows):
        if len(frames) == 2:
            raise ValueError('broken row')
        return rows

    def read(owner, guard):
        frames.append(len(frames) + 1)
        return enemies(frames[-1], [{'enemyId': 'sample'}])

    patches = []
    lane = PcEnemyLane(read, lambda: OWNER, lambda: patches.append(lane.take_pending()[1]), names)
    try:
        view = lane.project(OWNER, GUARD, {**scene(0), 'battleClock': None})
        assert view['enemyGeneration'] == 1
        wait_for(lambda: len(patches) >= 3)
        assert patches[1]['fieldStates']['battleEnemies']['code'] == 'CONTRACT.SCHEMA_INVALID'
        assert patches[1]['battleEnemies']['sourceFrame'] == 1
        assert patches[2]['fieldStates']['battleEnemies']['collectionState'] == 'current'
        assert patches[2]['battleEnemies']['sourceFrame'] == 3
    finally:
        wait_for(lane.close)


def test_scene_fallback_compares_enemy_frames_separately_from_the_observed_clock():
    gate = Event()

    def read(owner, guard):
        gate.wait(3)
        return enemies(1)

    def fallback(clock, frame):
        view = scene(clock)
        view['battleEnemies'] = enemies(frame)['battleEnemies']
        view['fieldStates']['battleEnemies'] = {'collectionState': 'current', 'sourceFrame': frame}
        return lane.project(OWNER, GUARD, view)

    lane = PcEnemyLane(read, lambda: OWNER, lambda: None, list)
    try:
        lane.project(OWNER, GUARD, scene(9))
        target = lane._target
        lane._complete(target, enemies(10))
        lane._complete(target, {'latestKnownFrame': 14, 'issues': {'battleEnemies': 'CAPTURE.READ_FAILED'}})
        # The fast worker already saw clock 14, but has not supplied enemy frame 12.
        earlier = fallback(13, 12)
        assert earlier['fieldStates']['battleEnemies']['sourceFrame'] == 12
        recovered = fallback(15, 13)
        assert recovered['fieldStates']['battleEnemies'] == {'collectionState': 'current', 'sourceFrame': 13}
        assert lane.project(OWNER, GUARD, scene(16))['battleEnemies']['sourceFrame'] == 13
    finally:
        gate.set()
        wait_for(lane.close)
