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

    @property
    def key(self):
        return card_process(self.card, self.process_no)


@dataclass
class DyeRound:
    entered: Work
    occupied: str | None
    completed: Work | None = None
    activities: list[Work] = field(default_factory=list)


def work_events(rows, paired=(), until=None):
    for row in rows:
        at = row['old_start_time']
        if not at or timezone.localtime(at).date() == date(1900, 1, 1):
            continue
        event = Work(
            row['id'], code(row['old_wprocess_no']), code(row['old_job_sheet_no']),
            row['old_process_no'], code(row['old_machine_id']), code(row['old_dye_state']),
            at, row['old_curr_kg'],
        )
        end = row.get('old_end_time')
        if event.state=='3' and event.id in paired and end and end>=at:
            yield replace(event,state='1',weight=None)
            if until is None or end<until:
                yield replace(event,at=end)
        else:
            yield event


def build_rounds(events):
    rounds = []
    pending = defaultdict(list)
    open_rounds = {}
    seen = set()
    for event in sorted(events, key=lambda row: (row.at, row.id)):
        signature = event.key, event.machine, event.state, event.at
        if signature in seen:
            continue
        seen.add(signature)
        if not event.card or event.process_no is None or not event.number:
            continue
        current = open_rounds.get(event.key)
        if event.state == '1':
            if current is None:
                current = DyeRound(event, event.machine)
                open_rounds[event.key] = current
                rounds.append(current)
            elif event.machine != current.occupied:
                pending[event.machine].append(event)
            else:
                current.activities.append(event)
        elif event.state == '2' and current:
            current.activities.append(event)
        elif event.state == '5' and current and event.machine == current.occupied:
            current.occupied = None
            current.activities.append(event)
        elif event.state == '6' and current and current.occupied is None and event.machine:
            current.occupied = event.machine
            current.activities.append(event)
        elif (
            event.state == '3' and current
            and current.occupied is not None
            and (not event.machine or not current.occupied or event.machine == current.occupied)
        ):
            machine = event.machine or current.occupied
            if machine and current.occupied == '' and not current.entered.machine:
                current.entered = replace(current.entered, machine=machine)
            current.completed = replace(event, machine=machine)
            current.occupied = None
            del open_rounds[event.key]
        elif event.state in ('4', '7') or (current and event.state in ('3', '5', '6')):
            if current and event.state in ('4','7') and event.machine==current.occupied:
                current.occupied=None
                current.activities.append(event)
                del open_rounds[event.key]
            pending[event.machine].append(event)
    return rounds, pending
