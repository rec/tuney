import pytest
from ufor.accidentals import Accidentals

from test import twelve_tet
from tuney.scale.nearest_note import nearest_note
from tuney.scale.scale import Scale
from tuney.scale.table import Table
from tuney.scale.tuning import Tuning, TuningSource


def test_flat_sharp():
    actual = [''.join(i) for i in Scale().flats_sharps]
    expected = ['CD♭DE♭EFG♭GA♭AB♭B', 'CC♯DD♯EFF♯GG♯AA♯B']

    assert actual == expected


def test_accidentals_none_keeps_octave_steps_without_accidental_names() -> None:
    scale = Scale(accidentals=Accidentals.none)

    assert scale.note_count == 12
    assert scale.to_name(1) == 'C0'
    assert scale.to_number('C0') == 0
    assert scale._to_notes('C♯ D') == (['C', 'D'], ['♯'])
    with pytest.raises(ValueError, match='Bad number'):
        scale.to_number('C♯0')


def test_accidentals_half_adds_half_sharps_and_flats() -> None:
    scale = Scale(accidentals=Accidentals.half)

    assert [''.join(i) for i in scale.flats_sharps] == [
        'CDvDEvEFGvGAvABvB',
        'CC^DD^EFF^GG^AA^B',
    ]
    assert scale.to_number('C^0') == 1
    assert scale.to_number('Dv0') == 1


def test_accidentals_half_orders_larger_accidentals_before_smaller() -> None:
    scale = Scale(
        note_names='CD',
        root='C',
        begin='C',
        end='D',
        intervals=[5, 5],
        accidentals='half',
    )

    assert [scale.to_name(i) for i in range(6)] == [
        'C0',
        'C^0',
        'C♯0',
        'D♭0',
        'Dv0',
        'D0',
    ]
    assert scale.to_number('C#0') == 2
    assert scale.to_number('D♭0') == 3


def test_accidentals_half_names_third_tones() -> None:
    scale = Scale(
        note_names='CD',
        root='C',
        begin='C',
        end='D',
        intervals=[3, 3],
        accidentals=Accidentals.half,
    )

    assert [scale.to_name(i) for i in range(4)] == ['C0', 'C^0', 'Dv0', 'D0']
    assert [scale.to_name(i, use_sharp=False) for i in range(4)] == [
        'C0',
        'D♭0',
        'C♯0',
        'D0',
    ]


def test_white_notes():
    actual = [''.join(i) for i in Scale(notes='ABCDEFG').flats_sharps]
    expected = ['CDEFGAB', 'CDEFGAB']

    assert actual == expected


def test_interval_string_ignores_whitespace() -> None:
    assert Scale(intervals='221 2221').intervals == [2, 2, 1, 2, 2, 2, 1]


def test_note_range_must_match_note_names() -> None:
    with pytest.raises(ValueError, match='root must be present in note_names'):
        Scale(note_names='AB', root='C', begin='A', end='B')

    with pytest.raises(
        ValueError, match='begin, root, and end must be ordered in note_names'
    ):
        Scale(note_names='CDEFGAB')


def test_white_notes_are_enumerated_without_accidentals():
    scale = Scale(notes='ABCDEFG')

    assert [scale.to_name(i) for i in range(8)] == [
        'C0',
        'D0',
        'E0',
        'F0',
        'G0',
        'A0',
        'B0',
        'C1',
    ]
    assert scale.to_number('D0') == 1
    assert scale.tuning_number(1) == Scale().to_number('D0')


def test_white_notes_reject_accidentals():
    scale = Scale(notes='ABCDEFG')

    try:
        scale.to_number('C♯0')
    except ValueError:
        pass
    else:
        raise AssertionError('C♯ should not be allowed')


def test_bad_notes_are_ignored() -> None:
    scale = Scale(notes='C frog D')

    assert scale._to_notes(scale.notes or '') == (['C', 'D'], ['frog'])
    assert [''.join(i) for i in scale.flats_sharps] == ['CD', 'CD']


def test_empty_or_bad_notes_use_scale_names() -> None:
    assert Scale(notes='')._to_notes('') == (list('CDEFGAB'), [])
    assert [''.join(i) for i in Scale(notes='frog').flats_sharps] == [
        'CDEFGAB',
        'CDEFGAB',
    ]


def test_scale():
    for i in range(-100, 100):
        name = twelve_tet.to_name(i)  # ty: ignore[missing-argument] !
        number = twelve_tet.to_number(name)
        assert number == i


def test_nearest_note():
    actual = [nearest_note(twelve_tet.tuning, i) for i in range(400, 500, 20)]
    expected = [(67, 68), (68, 69), 69, (69, 70), (70, 71)]
    assert actual == expected


def test_nearest_note_checks_endpoints_and_one_table_period() -> None:
    tuning = Tuning()
    for note in (0, -64, 64):
        assert nearest_note(tuning, float(tuning(note))) == note
    tuning = Tuning(type=TuningSource.table, table=Table(text='440'))
    assert nearest_note(tuning, 440) == tuning.root_note
    with pytest.raises(ValueError, match='outside'):
        nearest_note(tuning, 450)
    tuning.table = Table(text='440; 660; 550')
    assert nearest_note(tuning, 600) == (71, 70)
