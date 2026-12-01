from backend.app.services.garrison_forecast import EnemyForecast


def test_first_observation_tracks_round_and_session():
    forecast = EnemyForecast()
    row = {'round': 7, 'enemyId': 'enemy_a', 'count': 2, 'source': 'level_manager'}

    def sample(session, current, phase):
        observed = forecast.observe(session, {
            'round': current, 'phase': phase, 'selfSeat': 1, 'observedSeatCode': 1,
            'enemyForecast': {'items': [row]},
        })
        return observed['byRound'][7][0]

    assert sample('first', 0, 1)['firstSeenRound'] == 0
    assert sample('first', 5, 2)['firstSeenRound'] == 0
    assert sample('second', 3, 2)['firstSeenRound'] == 3
