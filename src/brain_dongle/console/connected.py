"""Join optional client connections to a verified Herdr layout."""

import re
from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from brain_dongle.console_scope import same_prompt

from .binding import valid_text
from .jobs import same_owner
from .remote import _UUID
from .requests import OWNER, Requests
from .watches import full

WARNING = 'Billing may differ from the box owner. Work uses the account signed in on this box.'


def join_clients(row, facts, result):
    if result.get('status') != 'ok' or not isinstance(result.get('clients'), list) or len(result['clients']) > 512:
        raise ValueError('invalid client read')
    panes = {p['pane_id']: p for p in facts.get('panes', [])}
    prompts = []
    seen = set()
    for item in result['clients']:
        pane = panes.get(item['pane_id'])
        if not pane or not pane.get('worktree') or item['worktree'] != pane['worktree']:
            continue
        if not (
            item.get('herdr_session') == 'default'
            and re.fullmatch(_UUID, item['session'])
            and re.fullmatch(_UUID, item['connection'])
            and item['agent'] in ('Claude', 'Codex')
            and item['mode'] in ('work', 'plan')
            and item['state'] in ('idle', 'waiting', 'working')
        ):
            raise ValueError('invalid session')
        identity = (item['session'], item['agent'])
        if identity in seen or item['pane_id'] in seen or item['connection'] in seen:
            raise ValueError('ambiguous session')
        seen.update([identity, item['pane_id'], item['connection']])
        agents = facts['agents']
        prior = next((a for a in agents if a['pane_id'] == item['pane_id']), None)
        if prior:
            if prior['agent'] != item['agent'] or prior.get('session', item['session']) != item['session']:
                continue
            agents.remove(prior)
        agent = {k: v for k, v in pane.items() if k != 'progress'}
        agent.update({k: item[k] for k in ('session', 'connection', 'agent', 'herdr_session', 'mode', 'state')})
        if 'launch_id' in item and re.fullmatch(_UUID, item['launch_id']):
            agent['launch_id'] = item['launch_id']
        # This is a login binding, never a model-provided or transient billing ID.
        agent.update(
            account=row['target']['user'],
            billing_warning=WARNING,
            can_assign=True,
            can_answer=row['policy'].get('questions') is True,
        )
        text = item.get('update')
        if row['policy'].get('updates') is True and valid_text(text) and len(text) <= 500:
            pane['update'] = text
            if type(item.get('updated')) in (float, int):
                pane['updated'] = datetime.fromtimestamp(item['updated'], UTC).isoformat()
        agents.append(agent)
        if agent['can_answer'] and item.get('prompt'):
            prompts.append((agent, item['prompt']))
    return prompts


class Connected(Requests):
    def enable_clients(self, key, *, actor, history=False, questions=False, updates=False, labels=False):
        if actor != OWNER or not all(type(flag) is bool for flag in (history, questions, updates, labels)):
            return False
        with self.conn.transaction():
            rows = self.rows(
                "select * from console_box where id=%s and expires>%s and state='active' for update", (key, self.now())
            )
            if not rows:
                return False
            box = rows[0]
            policy = box['policy'] | {
                'display': 'full',
                'retain': 'full',
                'agent_write': True,
                'history': history,
                'questions': questions,
                'updates': updates,
                'labels': labels,
                'connected': True,
            }
            if box['policy'].get('connected') and policy != box['policy']:
                raise ValueError('remove the prior grant before changing scope')
            self.conn.execute(
                """update console_box set policy=%s,generation=generation+1,status='unknown',
                roster='[]',layout='{}' where id=%s""",
                (Jsonb(policy), key),
            )
            return True

    def _tracked(self, row, facts):
        if not row['policy'].get('history'):
            return {}
        jobs = self.rows(
            """select * from console_job where state='open' and expires>%s
            and owner->>'box'=%s order by id for update""",
            (self.now(), str(row['id'])),
        )
        tracked = {}
        panes = {p['pane_id']: p for p in facts.get('panes', [])}
        for agent in facts['agents']:
            if 'connection' not in agent:
                continue
            target = {'box': row['id'], **row['target'], **agent}
            matches = [job['id'] for job in jobs if same_owner(job['owner'], target)]
            if len(matches) != 1:
                continue
            job = tracked[agent['connection']] = matches[0]
            pane = panes[agent['pane_id']]
            if 'updated' not in pane:
                continue
            last = self.rows(
                """select occurred, source from console_job_event where job=%s
                and kind in ('goal','progress','received') order by id desc limit 1""",
                (job,),
            )[0]
            stamp = datetime.fromisoformat(pane['updated'])
            if stamp > last['occurred'] and last['source'].get('updated') != pane['updated']:
                self._event(job, target | {'updated': pane['updated']}, 'progress', pane['update'])
        return tracked

    def save_connected(self, row, facts):
        flags = row['policy']
        if not full(row) or not flags.get('agent_write'):
            raise ValueError('client grant missing')
        data = self.box.clients(
            row['target'],
            deadline=row['expires'].timestamp(),
            questions=flags.get('questions') is True,
            updates=flags.get('updates') is True,
        )
        prompts = join_clients(row, facts, data)
        with self.conn.transaction():
            if not self._save_read(row, facts):
                return False
            tracked = self._tracked(row, facts)
            live = []
            for agent, prompt in prompts:
                if not (
                    re.fullmatch(_UUID, prompt['question'])
                    and type(prompt['revision']) is int
                    and prompt['revision'] == 1
                    and prompt['kind'] in ('answer', 'feedback')
                    and valid_text(prompt['text'])
                ):
                    continue
                deadline = min(row['expires'], datetime.fromtimestamp(prompt['deadline'], UTC))
                target = {'box': row['id'], **row['target'], **agent, 'question': prompt['question']}
                args = {
                    'target': target,
                    'text': prompt['text'],
                    'until': deadline,
                    'job': tracked.get(agent['connection']),
                }
                if prompt['kind'] == 'answer':
                    self.question(**args, choices=prompt.get('choices', []), free_reply=prompt.get('free_reply', True))
                else:
                    if 'assignment' in prompt:
                        args['assignment'] = prompt['assignment']
                    self.feedback(**args, state='proposed')
                saved = self.rows(
                    """select * from console_request where box=%s and state='pending'
                    and target->>'question'=%s for update""",
                    (row['id'], prompt['question']),
                )
                if len(saved) == 1 and same_prompt(saved[0], target, prompt, deadline):
                    live.append(saved[0]['id'])
            self.conn.execute(
                """update console_request set state='closed',body=null where box=%s
                and state='pending' and not (id=any(%s::uuid[]))""",
                (row['id'], live),
            )
            return True
