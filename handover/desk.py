"""Desk-local recheck dispatch, performance and handover points.

Every desk keeps its own recheck evidence and the first accepted handover
command for a session.  Orders (dispatches) and performances share one
per-desk sequence starting at 1.  A desk can dispatch rechecks for its peer
desk, perform orders addressed to itself and record its handover point even
while the console is unreachable.
"""

import json

from desk.lock import require_locked_patch
from desk.listen import resolve_installed_path
from monitor.levels import is_over_limit, validate_decibels
from store import (
    artifact_data, artifact_id, canonical, counter, fail, fields, identifier,
    sign, verify,
)
from wiring.presets import preset_for_desk

ORDER_FIELDS = ('session', 'desk', 'sequence', 'operation', 'target', 'channel')
COMMAND_FIELDS = ('session', 'handover', 'desk')
MARK_FIELDS = ('session', 'desk', 'handover', 'last_sequence')


def initialize_rechecks(db):
    db.execute('''CREATE TABLE IF NOT EXISTS rechecks (
        session TEXT NOT NULL, desk TEXT NOT NULL, sequence INTEGER NOT NULL CHECK(sequence > 0),
        kind TEXT NOT NULL CHECK(kind IN ('order', 'perform')),
        operation TEXT NOT NULL, order_id TEXT, body TEXT NOT NULL,
        PRIMARY KEY(session, desk, sequence)
    )''')
    db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS recheck_orders_by_operation
        ON rechecks(session, desk, operation) WHERE kind = 'order' ''')
    db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS recheck_performs_by_order
        ON rechecks(session, desk, order_id) WHERE kind = 'perform' ''')
    db.execute('''CREATE TABLE IF NOT EXISTS desk_handovers (
        session TEXT PRIMARY KEY, handover TEXT NOT NULL,
        command_body TEXT NOT NULL, last_sequence INTEGER NOT NULL, mark_body TEXT NOT NULL
    )''')


def last_recheck_sequence(db, session, desk):
    row = db.execute(
        'SELECT COALESCE(MAX(sequence), 0) AS last FROM rechecks WHERE session = ? AND desk = ?',
        (session, desk),
    ).fetchone()
    return row['last']


def _store(db, session, desk, sequence, kind, operation, order_id, envelope):
    db.execute(
        'INSERT INTO rechecks VALUES (?, ?, ?, ?, ?, ?, ?)',
        (session, desk, sequence, kind, operation, order_id, canonical(envelope)),
    )


def send_recheck(db, desk, key, session, operation, target, channel):
    session = identifier(session, 'session')
    operation = identifier(operation, 'operation')
    target = identifier(target, 'target')
    channel = identifier(channel, 'channel')
    patch = require_locked_patch(db, desk, session)
    if target not in patch.revision.layout.desks or target == desk:
        fail(409, 'invalid_recheck_target', desk=desk, target=target)
    preset = preset_for_desk(patch.revision.presets, target)
    if channel not in preset.channels:
        fail(404, 'channel_not_installed', desk=target, channel=channel)
    prior = db.execute(
        "SELECT body FROM rechecks WHERE session = ? AND desk = ? AND kind = 'order' AND operation = ?",
        (session, desk, operation),
    ).fetchone()
    if prior is not None:
        envelope = json.loads(prior['body'])
        if envelope['data']['target'] != target or envelope['data']['channel'] != channel:
            fail(409, 'operation_conflict', operation=operation)
        return envelope
    data = {
        'session': session, 'desk': desk, 'sequence': last_recheck_sequence(db, session, desk) + 1,
        'operation': operation, 'target': target, 'channel': channel,
    }
    envelope = sign('recheck-order', data, key)
    _store(db, session, desk, data['sequence'], 'order', operation, None, envelope)
    return envelope


def _order_facts(envelope):
    data = artifact_data(envelope, 'recheck-order')
    fields(data, ORDER_FIELDS)
    for name in ('session', 'desk', 'operation', 'target', 'channel'):
        identifier(data[name], name)
    counter(data['sequence'], 1)
    return data


def perform_recheck(db, desk, key, session, order_value, db_value, command_value=None):
    session = identifier(session, 'session')
    db_value = validate_decibels(db_value)
    source = _order_facts(order_value)
    order_id = artifact_id(order_value)
    if source['session'] != session:
        fail(409, 'recheck_order_mismatch', session=session, order_id=order_id)
    if source['target'] != desk or source['desk'] == desk:
        fail(409, 'wrong_recheck_desk', desk=desk, order_id=order_id)
    patch = require_locked_patch(db, desk, session)
    if source['desk'] not in patch.revision.layout.desks:
        fail(409, 'wrong_recheck_desk', desk=desk, order_id=order_id)
    preset = preset_for_desk(patch.revision.presets, desk)
    if source['channel'] not in preset.channels:
        fail(409, 'recheck_order_mismatch', desk=desk, channel=source['channel'])
    prior = db.execute(
        "SELECT body FROM rechecks WHERE session = ? AND desk = ? AND kind = 'perform' AND order_id = ?",
        (session, desk, order_id),
    ).fetchone()
    if prior is not None:
        envelope = json.loads(prior['body'])
        if envelope['data']['db'] != db_value:
            fail(409, 'operation_conflict', order_id=order_id)
    else:
        heard = resolve_installed_path(db, desk, session, source['channel'])
        data = {
            'session': session, 'desk': desk, 'sequence': last_recheck_sequence(db, session, desk) + 1,
            'order_id': order_id, 'channel': heard.channel, 'db': db_value,
            'path': list(heard.path), 'over_limit': is_over_limit(db_value, heard.limit_db),
            'revision_id': heard.revision_id, 'install_id': heard.install_id,
            'opening_id': heard.opening_id,
        }
        envelope = sign('recheck-perform', data, key)
        _store(db, session, desk, data['sequence'], 'perform', '', order_id, envelope)
    if command_value is not None:
        accept_command(db, desk, key, command_value)
    return envelope


def accept_command(db, desk, key, command_value):
    data = verify(command_value, 'handover-command', key)
    fields(data, COMMAND_FIELDS)
    session = identifier(data['session'], 'session')
    handover = identifier(data['handover'], 'handover')
    identifier(data['desk'], 'desk')
    if data['desk'] != desk:
        fail(409, 'command_wrong_desk', desk=desk)
    patch = require_locked_patch(db, desk, session)
    if patch.order.desk != desk:
        fail(409, 'command_wrong_desk', desk=desk)
    row = db.execute('SELECT handover, mark_body FROM desk_handovers WHERE session = ?', (session,)).fetchone()
    if row is not None:
        if row['handover'] != handover:
            fail(409, 'handover_conflict', session=session)
        return json.loads(row['mark_body'])
    mark_data = {
        'session': session, 'desk': desk, 'handover': handover,
        'last_sequence': last_recheck_sequence(db, session, desk),
    }
    mark = sign('handover-mark', mark_data, key)
    db.execute(
        'INSERT INTO desk_handovers VALUES (?, ?, ?, ?, ?)',
        (session, handover, canonical(command_value), mark_data['last_sequence'], canonical(mark)),
    )
    return mark


def mark_handover(db, desk, key, command_value):
    return accept_command(db, desk, key, command_value)
