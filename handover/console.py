"""Console-side handover start, material intake and volume sealing.

The console only gathers what the two desks produced.  It never invents a
mark: every mark, dispatch and performance is a signed original.  The volume
covers each desk's recheck stream up to its first accepted handover point,
extended only as far as a later dispatch is actually required by an included
performance.
"""

import json
from dataclasses import dataclass

from archive.provenance import ArchiveContext
from monitor.levels import is_over_limit, validate_decibels
from store import (
    array, artifact_data, artifact_id, canonical, counter, fail, fields,
    fingerprint, identifier, sign, verify,
)
from wiring.presets import preset_for_desk

ORDER_FIELDS = ('session', 'desk', 'sequence', 'operation', 'target', 'channel')
PERFORM_FIELDS = (
    'session', 'desk', 'sequence', 'order_id', 'channel', 'db', 'path',
    'over_limit', 'revision_id', 'install_id', 'opening_id',
)
MARK_FIELDS = ('session', 'desk', 'handover', 'last_sequence')


def initialize_handovers(db):
    db.execute('''CREATE TABLE IF NOT EXISTS handover_starts (
        session TEXT PRIMARY KEY REFERENCES openings(session), handover TEXT NOT NULL, body TEXT NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS handover_marks (
        session TEXT NOT NULL, desk TEXT NOT NULL, handover TEXT NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY(session, desk)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS handover_materials (
        session TEXT NOT NULL, handover TEXT NOT NULL, desk TEXT NOT NULL, sequence INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('order', 'perform')), order_id TEXT, body TEXT NOT NULL,
        PRIMARY KEY(session, desk, sequence)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS handover_volumes (
        volume_id TEXT PRIMARY KEY, session TEXT UNIQUE NOT NULL REFERENCES openings(session),
        handover TEXT NOT NULL, body TEXT NOT NULL
    )''')


@dataclass(frozen=True)
class HandoverEvaluation:
    marks: dict[str, dict]
    prefixes: dict[str, int]
    orders: list[dict]
    performed: list[dict]
    missing_marks: list[str]
    missing_sequences: dict[str, list[int]]
    missing_orders: list[str]
    pending_rechecks: list[str]


def start_handover(db, keys, context: ArchiveContext, session, handover):
    session = identifier(session, 'session')
    handover = identifier(handover, 'handover')
    row = db.execute('SELECT handover, body FROM handover_starts WHERE session = ?', (session,)).fetchone()
    if row is not None:
        if row['handover'] != handover:
            fail(409, 'handover_conflict', session=session)
        return json.loads(row['body'])
    commands = {
        desk: sign('handover-command', {'session': session, 'handover': handover, 'desk': desk}, keys[desk])
        for desk in context.desks
    }
    db.execute('INSERT INTO handover_starts VALUES (?, ?, ?)', (session, handover, canonical(commands)))
    return commands


def load_start(db, session, handover):
    row = db.execute('SELECT handover FROM handover_starts WHERE session = ?', (session,)).fetchone()
    if row is None or row['handover'] != handover:
        fail(404, 'handover_not_found', session=session, handover=handover)


def _origin_desk(context, keys, envelope, kind):
    source = artifact_data(envelope, kind)
    desk = identifier(source.get('desk'), 'desk')
    if desk not in context.desks or desk not in keys:
        fail(409, 'material_origin_mismatch', desk=desk, kind=kind)
    return desk, verify(envelope, kind, keys[desk])


def _validate_order(context, keys, envelope):
    desk, data = _origin_desk(context, keys, envelope, 'recheck-order')
    fields(data, ORDER_FIELDS)
    identifier(data['session'], 'session')
    counter(data['sequence'], 1)
    identifier(data['operation'], 'operation')
    target = identifier(data['target'], 'target')
    channel = identifier(data['channel'], 'channel')
    if data['session'] != context.opening.session:
        fail(409, 'material_origin_mismatch', desk=desk, kind='recheck-order')
    if target not in context.desks or target == desk:
        fail(409, 'material_origin_mismatch', desk=desk, kind='recheck-order')
    if channel not in preset_for_desk(context.revision.presets, target).channels:
        fail(409, 'material_origin_mismatch', desk=desk, kind='recheck-order')
    return data


def _validate_perform(context, keys, envelope):
    desk, data = _origin_desk(context, keys, envelope, 'recheck-perform')
    fields(data, PERFORM_FIELDS)
    identifier(data['session'], 'session')
    counter(data['sequence'], 1)
    order_id = identifier(data['order_id'], 'order_id')
    channel = identifier(data['channel'], 'channel')
    opening = context.opening
    preset = preset_for_desk(context.revision.presets, desk)
    if data['session'] != opening.session:
        fail(409, 'material_origin_mismatch', desk=desk, kind='recheck-perform')
    if channel not in preset.channels or data['path'] != list(context.revision.paths[channel]):
        fail(409, 'material_path_mismatch', desk=desk, channel=channel)
    reading = validate_decibels(data['db'])
    if data['over_limit'] is not is_over_limit(reading, preset.limit_db):
        fail(409, 'material_level_mismatch', desk=desk, channel=channel)
    if (data['revision_id'] != opening.revision_id
            or data['install_id'] != artifact_id(opening.receipts[desk])
            or data['opening_id'] != artifact_id(opening.passes[desk])):
        fail(409, 'material_origin_mismatch', desk=desk, kind='recheck-perform')
    return data, order_id


def _validate_mark(context, keys, envelope, session, handover):
    desk, data = _origin_desk(context, keys, envelope, 'handover-mark')
    fields(data, MARK_FIELDS)
    if (data['session'] != session or data['handover'] != handover
            or data['desk'] != desk):
        fail(409, 'material_origin_mismatch', desk=desk, kind='handover-mark')
    counter(data['last_sequence'])
    return desk, data


def _receive(db, context, keys, session, handover, marks, orders, performed):
    for envelope in array(marks):
        desk, _ = _validate_mark(context, keys, envelope, session, handover)
        row = db.execute('SELECT body FROM handover_marks WHERE session = ? AND desk = ?', (session, desk)).fetchone()
        body = canonical(envelope)
        if row is not None:
            if row['body'] != body:
                fail(409, 'handover_mark_conflict', desk=desk)
            continue
        db.execute('INSERT INTO handover_marks VALUES (?, ?, ?, ?)', (session, desk, handover, body))
    for envelope in array(orders):
        data = _validate_order(context, keys, envelope)
        _store_material(db, session, handover, data['desk'], data['sequence'], 'order', None, envelope)
    for envelope in array(performed):
        data, order_id = _validate_perform(context, keys, envelope)
        _store_material(db, session, handover, data['desk'], data['sequence'], 'perform', order_id, envelope)


def _store_material(db, session, handover, desk, sequence, kind, order_id, envelope):
    body = canonical(envelope)
    row = db.execute(
        'SELECT kind, body FROM handover_materials WHERE session = ? AND desk = ? AND sequence = ?',
        (session, desk, sequence),
    ).fetchone()
    if row is not None:
        if row['body'] != body:
            fail(409, 'recheck_material_conflict', desk=desk, sequence=sequence)
        return
    db.execute(
        'INSERT INTO handover_materials VALUES (?, ?, ?, ?, ?, ?, ?)',
        (session, handover, desk, sequence, kind, order_id, body),
    )


def evaluate(db, context, session, handover):
    desks = context.desks
    marks = {
        row['desk']: json.loads(row['body'])
        for row in db.execute('SELECT desk, body FROM handover_marks WHERE session = ?', (session,))
    }
    rows = list(db.execute(
        'SELECT desk, sequence, kind, order_id, body FROM handover_materials WHERE session = ?',
        (session,),
    ))
    by_desk = {desk: {} for desk in desks}
    for row in rows:
        if row['desk'] in by_desk:
            by_desk[row['desk']][row['sequence']] = row
    order_lookup = {}
    for row in rows:
        if row['kind'] == 'order' and row['desk'] in by_desk:
            order_lookup[artifact_id(json.loads(row['body']))] = row

    missing_marks = [desk for desk in desks if desk not in marks]
    prefixes = {desk: marks[desk]['data']['last_sequence'] for desk in desks if desk in marks}

    changed = True
    while changed:
        changed = False
        for desk in desks:
            if desk not in prefixes:
                continue
            for sequence, row in by_desk[desk].items():
                if sequence > prefixes[desk] or row['kind'] != 'perform':
                    continue
                order = order_lookup.get(row['order_id'])
                if order is None:
                    continue
                owner, needed = order['desk'], order['sequence']
                if needed > prefixes.get(owner, 0):
                    prefixes[owner] = needed
                    changed = True

    missing_orders = []
    seen = set()
    for desk in desks:
        for sequence, row in sorted(by_desk[desk].items()):
            if row['kind'] != 'perform':
                continue
            if desk in prefixes and sequence > prefixes[desk]:
                continue
            if row['order_id'] in order_lookup:
                order = json.loads(order_lookup[row['order_id']]['body'])['data']
                perform = json.loads(row['body'])['data']
                if order['target'] != desk or order['channel'] != perform['channel']:
                    fail(409, 'recheck_material_mismatch', desk=desk, sequence=sequence)
                continue
            if row['order_id'] in seen:
                continue
            seen.add(row['order_id'])
            missing_orders.append(row['order_id'])

    missing_sequences = {}
    for desk in desks:
        if desk not in prefixes:
            continue
        gaps = [sequence for sequence in range(1, prefixes[desk] + 1) if sequence not in by_desk[desk]]
        if gaps:
            missing_sequences[desk] = gaps

    if missing_marks:
        return HandoverEvaluation(marks, prefixes, [], [], missing_marks, missing_sequences, missing_orders, [])

    orders_out = []
    performed_out = []
    for desk in desks:
        for sequence, row in sorted(by_desk[desk].items()):
            if sequence > prefixes[desk]:
                continue
            (orders_out if row['kind'] == 'order' else performed_out).append(json.loads(row['body']))

    referenced = {
        row['order_id']
        for desk in desks
        for sequence, row in by_desk[desk].items()
        if sequence <= prefixes[desk] and row['kind'] == 'perform'
    }
    pending_rechecks = []
    for desk in desks:
        for sequence, row in sorted(by_desk[desk].items()):
            if sequence > prefixes[desk] or row['kind'] != 'order':
                continue
            order_id = artifact_id(json.loads(row['body']))
            if order_id not in referenced:
                pending_rechecks.append(order_id)
    return HandoverEvaluation(
        marks, prefixes, orders_out, performed_out, [], missing_sequences, missing_orders, pending_rechecks,
    )


def seal_handover(db, context, session, handover):
    load_start(db, session, handover)
    existing = db.execute(
        'SELECT volume_id, body FROM handover_volumes WHERE session = ?', (session,)
    ).fetchone()
    if existing is not None:
        stored = json.loads(existing['body'])
        return {
            'status': 'sealed',
            'volume_id': existing['volume_id'],
            'prefixes': stored['prefixes'],
            'pending_rechecks': stored['pending_rechecks'],
        }
    result = evaluate(db, context, session, handover)
    if result.missing_marks or result.missing_sequences or result.missing_orders:
        return {
            'status': 'pending',
            'missing_marks': result.missing_marks,
            'missing_sequences': result.missing_sequences,
            'missing_orders': result.missing_orders,
        }
    desks = context.desks
    core = {
        'session': session,
        'handover': handover,
        'marks': [result.marks[desk] for desk in desks],
        'orders': result.orders,
        'performed': result.performed,
        'prefixes': {desk: result.prefixes[desk] for desk in desks},
        'pending_rechecks': result.pending_rechecks,
    }
    volume_id = fingerprint('handover-volume', core)
    body = canonical({'volume_id': volume_id, **core})
    db.execute('INSERT INTO handover_volumes VALUES (?, ?, ?, ?)', (volume_id, session, handover, body))
    return {
        'status': 'sealed',
        'volume_id': volume_id,
        'prefixes': core['prefixes'],
        'pending_rechecks': result.pending_rechecks,
    }


def receive_handover_materials(db, context, keys, session, handover, marks, orders, performed):
    load_start(db, session, handover)
    _receive(db, context, keys, session, handover, marks, orders, performed)


def load_handover_volume(db, volume_id):
    volume_id = identifier(volume_id, 'volume_id')
    row = db.execute('SELECT body FROM handover_volumes WHERE volume_id = ?', (volume_id,)).fetchone()
    if row is None:
        fail(404, 'handover_volume_not_found', volume_id=volume_id)
    return row['body']
