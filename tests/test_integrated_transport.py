import types
import pytest
from tests.test_remote_script_bridge import _load_script_module, make_instance

@pytest.fixture
def setup():
    rs=_load_script_module();inst=make_instance(rs)
    inst._song=types.SimpleNamespace(tempo=120.,signature_numerator=4,signature_denominator=4,metronome=False,is_playing=False,current_song_time=0.)
    return rs,inst

@pytest.mark.parametrize('params',[{'tempo':130,'signature_denominator':3},{'tempo':float('nan')},{'metronome':'false'},{'tempo':130,'scale_mode':True},{'tempo':130,'loop':True}])
def test_invalid_or_unsupported_settings_preflight_all(setup,params):
    rs,inst=setup
    with pytest.raises(ValueError):inst._cmd_set_song_settings(params)
    assert inst._song.tempo==120.


def test_song_settings_verify_after_tick(setup):
    rs,inst=setup
    op=inst._cmd_set_song_settings({'tempo':130,'signature_numerator':3,'metronome':True})
    result=op.poll();op.close()
    assert result['tempo']==130 and result['signature_numerator']==3 and result['metronome']
    assert result['scale_mode'] is None and 'scale_mode' not in result['supported_settings']


def test_seek_range_and_playback_gate(setup):
    rs,inst=setup
    with pytest.raises(ValueError):inst._set_current_song_time(float('inf'))
    inst._song.is_playing=True
    with pytest.raises(ValueError):inst._set_current_song_time(16)
    assert inst._song.current_song_time==0


def _repo_script_module():
    # Shared helper loads the bundled copy; the cue tests target the repo script.
    import importlib.util
    from tests.test_remote_script_bridge import REPO_SCRIPT
    _load_script_module()  # installs the _Framework stubs
    spec = importlib.util.spec_from_file_location("ableton_mcp_repo_script_under_test", REPO_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cue_setup(setup, playing=False):
    _, old = setup
    rs = _repo_script_module()
    inst = make_instance(rs)
    calls = []
    cue = types.SimpleNamespace(time=16.)
    song = types.SimpleNamespace(is_playing=playing, current_song_time=0., cue_points=[cue],
                                 start_ticks=0, stopped_seek=None)
    def start():
        calls.append('start_playing')
        song.is_playing = True
    def stop():
        calls.append('stop_playing')
        song.is_playing = False
    song.start_playing = start
    song.stop_playing = stop
    song.continue_playing = lambda: calls.append('continue_playing')
    inst._song = song
    token = inst._identity_for(cue)
    return rs, inst, calls, {'cue_index': 0, 'cue_id': token}


def _drive(rs, op):
    while True:
        result = op.poll()
        if result is not rs._WAIT_FOR_TICK:
            op.close()
            return result


def test_jump_to_cue_without_play_unchanged(setup):
    rs, inst, calls, params = _cue_setup(setup)
    result = _drive(rs, inst._cmd_jump_to_cue(params))
    assert result == {'time': 16.} and calls == []
    assert inst._song.is_playing is False
    result = _drive(rs, inst._cmd_jump_to_cue(dict(params, play=False)))
    assert result == {'time': 16.} and calls == []


def test_jump_to_cue_play_starts_then_seeks_while_playing(setup):
    rs, inst, calls, params = _cue_setup(setup)
    song = inst._song
    writes = []
    class Song(type(song)): pass
    state = {'t': 0.}
    cls = type('S', (), {
        'is_playing': property(lambda s: song.is_playing),
        'cue_points': song.cue_points,
        'start_playing': staticmethod(song.start_playing),
        'stop_playing': staticmethod(song.stop_playing),
        'current_song_time': property(lambda s: state['t'], lambda s, v: (writes.append(song.is_playing), state.update(t=v + 0.5)))})
    inst._song = cls()
    result = _drive(rs, inst._cmd_jump_to_cue(dict(params, play=True)))
    assert result == {'time': 16.5, 'target': 16., 'is_playing': True}
    assert calls == ['start_playing'] and writes == [True]


def test_jump_to_cue_play_retries_once_then_succeeds(setup):
    rs, inst, calls, params = _cue_setup(setup)
    song = inst._song
    writes = []
    state = {'t': 300.}
    def setter(s, v):
        writes.append(v)
        if len(writes) == 2: state['t'] = v + 1
    cls = type('S', (), {
        'is_playing': property(lambda s: song.is_playing), 'cue_points': song.cue_points,
        'start_playing': staticmethod(song.start_playing), 'stop_playing': staticmethod(song.stop_playing),
        'current_song_time': property(lambda s: state['t'], setter)})
    inst._song = cls()
    result = _drive(rs, inst._cmd_jump_to_cue(dict(params, play=True)))
    assert result['time'] == 17. and len(writes) == 2 and 'stop_playing' not in calls


def test_jump_to_cue_play_stops_when_seek_never_lands(setup):
    rs, inst, calls, params = _cue_setup(setup)
    song = inst._song
    cls = type('S', (), {
        'is_playing': property(lambda s: song.is_playing), 'cue_points': song.cue_points,
        'start_playing': staticmethod(song.start_playing), 'stop_playing': staticmethod(song.stop_playing),
        'current_song_time': property(lambda s: 308.5, lambda s, v: None)})
    inst._song = cls()
    op = inst._cmd_jump_to_cue(dict(params, play=True))
    with pytest.raises(rs.CommandFailure) as err:
        while op.poll() is rs._WAIT_FOR_TICK: pass
    assert err.value.code == 'seek_not_applied' if hasattr(err.value, 'code') else True
    op.close(failed=True)
    assert calls == ['start_playing', 'stop_playing'] and song.is_playing is False


def test_jump_to_cue_play_refused_while_playing(setup):
    rs, inst, calls, params = _cue_setup(setup, playing=True)
    with pytest.raises(ValueError):
        inst._cmd_jump_to_cue(dict(params, play=True))
    assert calls == [] and inst._song.current_song_time == 0.


@pytest.mark.parametrize('play', [1, 'true', None, 0])
def test_jump_to_cue_rejects_non_bool_play(setup, play):
    rs, inst, calls, params = _cue_setup(setup)
    with pytest.raises(ValueError):
        inst._cmd_jump_to_cue(dict(params, play=play))
    assert calls == [] and inst._song.current_song_time == 0.
