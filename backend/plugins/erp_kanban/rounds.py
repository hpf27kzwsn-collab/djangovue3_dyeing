from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal

from django.utils import timezone


def code(value):
    return (value or '').strip().upper()


def card_process(card, process_no):
    return code(card), process_no


@dataclass(frozen=True)
class Work:
    id: int
    number: str
    card: str
    process_no: int | None
    machine: str
    state: str
    at: datetime
    weight: Decimal | None

    vat: str = ''
    members: frozenset = frozenset()
    issue: str = ''
    class_id: str | None = None
    shift: str | None = None
    rolls: Decimal | None = None

    @property
    def key(self):
        return card_process(self.card, self.process_no)


@dataclass
class DyeRound:
    entered: Work
    occupied: str | None
    completed: Work | None = None
    abnormal: Work | None = None
    activities: list[Work] = field(default_factory=list)


def work_events(rows, paired=(), until=None):
    for row in rows:
        at = row['old_start_time']
        if not at or timezone.localtime(at).date() == date(1900, 1, 1):
            continue
        event = Work(
            row['id'], code(row['old_wprocess_no']), code(row['old_job_sheet_no']),
            row['old_process_no'], code(row['old_machine_id']), code(row['old_dye_state']),
            at, row['old_curr_kg'], row.get('vat', ''), row.get('members', frozenset()),
            row.get('issue', ''), row.get('old_class_id'), row.get('old_shift_id'), row.get('old_curr_rolls'),
        )
        end = row.get('old_end_time')
        if event.state == '3' and event.id in paired:
            if 'old_end_time' not in row:
                yield replace(event, issue='统计受限，无法判定完工时间')
            elif not end or end < at:
                yield replace(event, issue='完工时间缺失或早于开工')
            else:
                yield replace(event, state='1', weight=None)
                if until is None or end < until:
                    yield replace(event, at=end)
        else:
            yield event


def build_rounds(events):
    rounds = []
    pending = defaultdict(list)
    open_rounds = {}
    seen = set()
    for event in sorted(events, key=lambda row: (row.at, row.id, row.state)):
        signature = event.key, event.machine, event.state, event.at
        if signature in seen:
            continue
        seen.add(signature)
        if not event.card or event.process_no is None or not event.number or event.issue:
            pending[event.machine].append(event)
            continue
        current = open_rounds.get(event.key)
        if event.state == '1':
            if current is None:
                current = DyeRound(event, event.machine)
                open_rounds[event.key] = current
                rounds.append(current)
            elif event.machine != current.occupied or event.vat:
                pending[event.machine].append(event)
            else:
                current.activities.append(event)
        elif event.state == '2' and current:
            current.activities.append(event)
        elif event.state == '6' and current and current.occupied is None and event.machine:
            current.occupied = event.machine
            current.activities.append(event)
        elif (
            event.state in ('3', '4', '5', '7') and current
            and current.occupied is not None
            and (not event.machine or not current.occupied or event.machine == current.occupied)
        ):
            machine = event.machine or current.occupied
            if machine and current.occupied == '' and not current.entered.machine:
                current.entered = replace(current.entered, machine=machine)
            action = replace(event, machine=machine)
            current.occupied = None
            if event.state == '5':
                current.activities.append(action)
                continue
            if event.state == '3':
                current.completed = action
            else:
                current.abnormal = action
                pending[machine].append(action)
            del open_rounds[event.key]
        elif event.state in ('3', '4', '5', '6', '7'):
            pending[event.machine].append(event)
    return rounds, pending
