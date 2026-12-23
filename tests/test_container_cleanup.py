"""Image-smoke interruption recovery must validate ownership and stay within local evidence."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip('alembic')
pytest.importorskip('jwt')

from tests import container_smoke as smoke  # noqa: E402


@pytest.mark.parametrize('damage', ['foreign-owner', 'foreign-image', 'foreign-name'])
def test_smoke_cleanup_refuses_foreign_container(tmp_path, monkeypatch, damage):
    monkeypatch.setattr(smoke, 'ROOT', tmp_path)
    directory = tmp_path/'evidence/smoke-test'
    directory.mkdir(parents=True)
    owner, name, image = 'a'*32, 'openturn-container-'+'b'*12, 'sha256:'+'c'*64
    (directory/'container-intent.json').write_text(json.dumps({'owner': owner, 'name': name, 'image': image}))
    item = {'Id': 'd'*64, 'Name': '/'+name, 'Image': image,
            'Config': {'Labels': {'openturn.container-check.owner': owner}}}
    if damage == 'foreign-owner':
        item['Config']['Labels']['openturn.container-check.owner'] = 'e'*32
    elif damage == 'foreign-image':
        item['Image'] = 'sha256:'+'f'*64
    else:
        item['Name'] = '/other-service'
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps([item])))
    monkeypatch.setattr(smoke.subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='ownership mismatch'):
        smoke.remove_owned_api(directory)
    assert run.call_count == 1 and run.call_args.args[0][:2] == ['docker', 'inspect']


def test_smoke_cleanup_recovers_lost_creation_ack_by_verified_name(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, 'ROOT', tmp_path)
    directory = tmp_path/'evidence/smoke-test'
    directory.mkdir(parents=True)
    owner, name, image = 'a'*32, 'openturn-container-'+'b'*12, 'sha256:'+'c'*64
    (directory/'container-intent.json').write_text(json.dumps({'owner': owner, 'name': name, 'image': image}))
    item = {'Id': 'd'*64, 'Name': '/'+name, 'Image': image,
            'Config': {'Labels': {'openturn.container-check.owner': owner}}}
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps([item])))
    monkeypatch.setattr(smoke.subprocess, 'run', run)
    smoke.remove_owned_api(directory)
    assert run.call_args.args[0] == ['docker', 'rm', '-f', '-v', 'd'*64]


def test_smoke_cleanup_does_not_treat_daemon_failure_as_absent_container(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, 'ROOT', tmp_path)
    directory = tmp_path/'evidence/smoke-test'
    directory.mkdir(parents=True)
    (directory/'container-intent.json').write_text(json.dumps({'owner': 'a'*32,
        'name': 'openturn-container-'+'b'*12, 'image': 'sha256:'+'c'*64}))
    run = Mock(return_value=SimpleNamespace(returncode=1, stderr='Docker daemon unavailable'))
    monkeypatch.setattr(smoke.subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='unavailable'):
        smoke.remove_owned_api(directory)
    assert run.call_count == 1


@pytest.mark.parametrize('message', ['error: no such object: ', 'Error: No such object: ',
                                   'Error response from daemon: No such container: '])
def test_smoke_cleanup_is_repeatable_for_absent_owned_objects(tmp_path, monkeypatch, message):
    monkeypatch.setattr(smoke, 'ROOT', tmp_path)
    directory = tmp_path/'evidence/smoke-test'
    directory.mkdir(parents=True)
    name = 'openturn-container-'+'b'*12
    (directory/'container-intent.json').write_text(json.dumps({'owner': 'a'*32,
        'name': name, 'image': 'sha256:'+'c'*64}))
    run = Mock(return_value=SimpleNamespace(returncode=1, stderr=message+name))
    monkeypatch.setattr(smoke.subprocess, 'run', run)
    smoke.remove_owned_api(directory)
    assert run.call_count == 1
