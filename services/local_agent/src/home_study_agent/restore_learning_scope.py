"""Read-only ownership checks on a staged family database before publication."""
from __future__ import annotations

import re


class LearningScopeMismatch(ValueError):
    pass


def _name(value):
    # Identifiers originate in the archive, not in the running installation.
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*', value):
        raise LearningScopeMismatch()
    return '"' + value + '"'


def validate_learning_scope(connection):
    """Foreign keys alone allow a child's answer to credit the other child's skill."""
    columns, primary_keys = {}, {}
    for (name,) in connection.execute(
        """SELECT name FROM main.sqlite_master WHERE type='table'
        AND (instr(lower(sql),'child_id')>0 OR name='plan_item')
        AND upper(sql) NOT LIKE 'CREATE VIRTUAL TABLE%'"""
    ):
        schema = connection.execute(f'PRAGMA main.table_info({_name(name)})').fetchall()
        fields = {r[1] for r in schema}
        if 'child_id' in fields or name == 'plan_item':
            columns[name] = fields
            primary_keys[name] = {r[5] - 1: r[1] for r in schema if r[5]}

    def mismatch(sql):
        if connection.execute(sql + ' LIMIT 1').fetchone():
            raise LearningScopeMismatch()

    for table, fields in columns.items():
        if 'child_id' not in fields:
            continue
        edges = {}
        for fk in connection.execute(f'PRAGMA main.foreign_key_list({_name(table)})'):
            parent = fk[2]
            if parent == 'child_profile' or 'child_id' not in columns.get(parent, ()):
                continue
            # SQLite stores a NULL target for REFERENCES table without (column).
            target = fk[4] if fk[4] is not None else primary_keys[parent].get(fk[1])
            edges.setdefault((parent, fk[0]), []).append((fk[3], target))
        # Early behavior journals have no session FK. An unlinked historical
        # observation is not proof of anything, but a conflicting owner is unsafe.
        if ('session_id' in fields and table != 'daily_session' and 'daily_session' in columns
                and not any(parent == 'daily_session' for parent, _ in edges)):
            edges['daily_session', -1] = [('session_id', 'session_id')]
        for (parent, _), pairs in edges.items():
            # Composite references must be checked as a unit. Joining just one
            # component (e.g. report day) would reject two kids studying together.
            if ('child_id', 'child_id') in pairs:
                continue
            join = ' AND '.join(f'p.{_name(target)}=r.{_name(source)}' for source, target in pairs)
            mismatch(f'''SELECT 1 FROM main.{_name(table)} r JOIN main.{_name(parent)} p ON {join}
                         WHERE r.child_id<>p.child_id''')

    if {'mastery_update_event', 'learning_evidence'} <= columns.keys():
        mismatch('''SELECT 1 FROM mastery_update_event m JOIN learning_evidence e USING(evidence_id)
                    WHERE m.knowledge_node_id IS NOT e.knowledge_node_id OR m.child_id IS NOT e.child_id''')
    if {'diagnostic_attempt', 'learning_evidence'} <= columns.keys():
        mismatch('''SELECT 1 FROM diagnostic_attempt a JOIN learning_evidence e USING(evidence_id)
                    WHERE a.session_id IS NOT e.session_id OR a.child_id IS NOT e.child_id''')
    if ('completion_artifact_id' in columns.get('plan_item', ())
            and {'capture_artifact', 'daily_plan'} <= columns.keys()):
        mismatch('''SELECT 1 FROM plan_item i JOIN daily_plan p USING(plan_id)
                    JOIN capture_artifact a ON a.artifact_id=i.completion_artifact_id
                    WHERE a.child_id IS NOT p.child_id''')
