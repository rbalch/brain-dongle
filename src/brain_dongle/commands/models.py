"""Compare models on a held-out coding dataset."""

import argparse
import json
import sys

import psycopg

from brain_dongle import config, db, decision_policy, model_scores
from brain_dongle.training_sets import TrainingError


def register(subparsers: argparse._SubParsersAction) -> None:
    models = subparsers.add_parser('models', help='compare models on frozen decisions')
    actions = models.add_subparsers(dest='action', required=True)
    score = actions.add_parser('score', help='score available variants on the held-out test split')
    score.add_argument('domain', choices=['code-ryan'])
    score.add_argument('--set', dest='set_id', type=int, required=True, help='verified training set ID')
    score.add_argument('--json', action='store_true', help='print structured JSON')
    score.set_defaults(handler=_run)


def _print_report(report: dict) -> None:
    print(f'Set {report["set_id"]} · {report["manifest_hash"]} · test {len(report["case_ids"])} · simulated only')
    for name, variant in report['variants'].items():
        data = variant['simulated']
        if data is None:
            print(f'{name}: unavailable')
            continue
        policy = variant['input_policy']
        policy_name = policy['version'] if policy else 'none'
        print(f'{name} · {variant["model_revision"]} · policy {policy_name} · {variant["status"]}')
        _print_metrics(data, '  ')
        for task, metrics in data['by_task'].items():
            print(f'  {task}')
            _print_metrics(metrics, '    ')


def _print_metrics(data: dict, indent: str) -> None:
    accuracy = f'{data["accuracy"]:.1%}' if data['accuracy'] is not None else 'unknown'
    coverage = f'{data["coverage"]:.1%}' if data['coverage'] is not None else 'unknown'
    latency = f'{data["mean_latency_ms"]:.1f} ms' if data['mean_latency_ms'] is not None else 'unknown'
    print(
        f'{indent}{data["correct"]}/{data["scored"]} correct · accuracy {accuracy} · '
        f'labeled {data["labeled"]}/{data["total"]} · coverage {coverage} · '
        f'abstentions {data["abstentions"]} · errors {data["errors"]} · mean latency {latency}'
    )
    print(
        f'{indent}false approvals {data["false_approvals"]} · prompts saved {data["prompts_saved"]}'
        f' · reviewed approval choices {data["approval_labeled"]}'
    )
    for band in data['calibration']:
        if band['count']:
            print(
                f'{indent}band {band["lower"]:.1f}-{band["upper"]:.1f} · n={band["count"]}'
                f' · confidence {band["mean_confidence"]:.2f} · accuracy {band["accuracy"]:.2f}'
            )


def _run(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            report = model_scores.score(conn, cfg, args.set_id)
    except (TrainingError, decision_policy.PolicyError) as exc:
        print(f'bdongle models: {exc}', file=sys.stderr)
        return 1
    except (psycopg.Error, OSError, ValueError, TypeError, KeyError):
        print('bdongle models: cannot score; check the database, migrations and config', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report))
    else:
        _print_report(report)
    return 0
