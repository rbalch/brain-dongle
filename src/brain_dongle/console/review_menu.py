"""Owner review of selected GitHub projects, post text and destination."""

from .connected import WARNING
from .jobs import OWNER
from .projects import catalog


def matches(row, target):
    if not row:
        return True
    return row['id'] == target['box'] and (row['entry'] == 'box' or row['workspace'] == target['workspace_id'])


def describe(item):
    t = item['target']
    print(f'{item["company"]} · {t["alias"]} · {t["worktree"]} · {t["agent"]} {t["session"]}')
    print(f'{item["provider"]} · {item["repo"] or "unknown repo"} · {item["account"] or "unknown account"}')
    print(item['status'], item.get('reason', ''), item['rules'] or '', 'Expires', item['expires'])


def review_menu(service, row=None):
    print('PR feedback · Coverage')
    grants = {str(item['id']): item for item in service.feedback_coverage() if matches(row, item['target'])}
    outcomes = {}
    if grants:
        for review in service.review_evidence():
            key = str(review['coverage'])
            if key in grants:
                outcomes.setdefault(key, []).append(review)
    for key, item in grants.items():
        print('Coverage', key)
        describe(item)
        for review in outcomes.get(key, []):
            print('PR', review['pr'], review['head'], review['state'])
    print('Preview checks GitHub access, project rules and existing reviewers on each selected box.')
    print('Only idle connected read-only plan sessions can draft reviews. No automatic posts.')
    print(WARNING)
    action = input('Type preview, pause ID, resume ID or remove ID, or Enter to cancel > ').split()
    if len(action) == 2 and action[0] in ('pause', 'resume', 'remove') and action[1] in grants:
        changed = service.control_feedback(grants[action[1]]['id'], action[0], actor=OWNER)
        print('Coverage updated.' if changed else 'Check current coverage.')
        return
    if action != ['preview']:
        return
    boxes, projects, agents = catalog(service.boxes())
    for box in boxes:
        if (not row or box['id'] == row['id']) and (box['status'] != 'ok' or box['state'] != 'active'):
            print(box['company'], box['target']['alias'], 'Unavailable. Refresh to check coverage.')
    available = []
    for project in projects:
        workspace = project['workspace']
        if not matches(row, {'box': project['id'], 'workspace_id': workspace}):
            continue
        print(project['company'], project['target']['alias'], project['name'])
        candidates = [
            a['agent']
            for a in agents
            if a['id'] == project['id'] and a['workspace'] == workspace and a['agent'].get('connection')
        ]
        if not candidates:
            print('No connected reviewer. Start a connected plan session first.')
        for agent in candidates:
            target = {'box': project['id'], **project['target'], **agent}
            preview = service.feedback_preview(target)
            if preview['status'] == 'available':
                available.append(preview)
                print('Option', len(available))
            describe(preview)
    if not available:
        return
    print('Check open PRs at refresh and while the approved poller runs. Drafting may use the box subscription.')
    print('Check for independent watchers before approval. Keep existing watchers running.')
    choice = input('Type approve NUMBER or approve all for these projects only > ').split()
    if len(choice) != 2 or choice[0] != 'approve':
        return
    selected = [p for n, p in enumerate(available, 1) if choice[1] in ('all', str(n))]
    scopes = [(p['company'], p['provider'], p['repo']) for p in selected]
    for item, scope in zip(selected, scopes, strict=True):
        if scopes.count(scope) != 1:
            print(item['repo'], 'Multiple reviewers. Select one option.')
            continue
        key = service.grant_feedback(item, actor=OWNER)
        print(item['repo'], 'Coverage ' + str(key) if key else 'Scope changed. Preview again.')


def post_review(service, item):
    preview = service.review_post(item['coverage'], item['pr'], item['head'], item['text'])
    if not preview or any(preview[k] != item.get(k) for k in preview):
        print('Proposal or destination changed. Review again.')
        return
    print(preview['company'], preview['target']['alias'], preview['account'], preview['url'])
    print('Commit', preview['head'])
    print('Exact public review')
    print(preview['text'])
    print('End of review')
    if input('Type post to publish this exact review > ') == 'post':
        outcome = service.approve_post(preview, actor=OWNER)
        print(
            {'posted': 'Feedback posted. Check Inbox for the receipt.', 'changed': 'Scope changed. Review again.'}.get(
                outcome, 'Outcome unknown. Check the receipt.'
            )
        )
