"""Every copy says who made it and where its source code is."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import about
from backend.app import create_app


def test_the_source_address_is_shown_and_can_be_replaced_by_a_modified_copy(monkeypatch):
    monkeypatch.setattr(about, 'SOURCE_URL', 'https://example.com/openturn')
    monkeypatch.delenv('OPENTURN_SOURCE_URL', raising=False)
    assert about.source_url() == 'https://example.com/openturn'
    monkeypatch.setenv('OPENTURN_SOURCE_URL', 'https://example.org/our-version')
    assert about.source_url() == 'https://example.org/our-version'


@pytest.mark.parametrize('value', ['http://example.com', 'javascript:alert(1)', 'https://example.com/"><script>', 'https://a b'])
def test_an_unusable_source_address_stops_the_start(monkeypatch, value):
    monkeypatch.setenv('OPENTURN_SOURCE_URL', value)
    with pytest.raises(ValueError, match='OPENTURN_SOURCE_URL'):
        about.source_url()


def test_configuration_carries_it(monkeypatch):
    monkeypatch.setenv('OPENTURN_SOURCE_URL', 'https://example.org/our-version')
    with TestClient(create_app(), base_url='http://127.0.0.1:4317') as client:
        assert client.get('/api/config').json() == {'authMode': 'demo', 'source': 'https://example.org/our-version'}


@pytest.mark.parametrize('url', ['', 'https://example.org/our-version'])
def test_the_welcome_page_links_the_source_once_it_is_public(monkeypatch, url):
    monkeypatch.setattr(about, 'SOURCE_URL', '')  # A copy with no address of its own says the source is coming.
    monkeypatch.setenv('OPENTURN_SOURCE_URL', url)
    with TestClient(create_app(), base_url='http://127.0.0.1:4317') as client:
        page = client.get('/welcome').text
    assert page.count(f'href="{url}"') == (3 if url else 0)
    assert [words in page for words in about.SOON] == [not url]*3


def test_the_app_serves_its_own_license_and_notices():
    with TestClient(create_app(), base_url='http://127.0.0.1:4317') as client:
        page = client.get('/license')
    assert page.status_code == 200 and page.headers['content-type'].startswith('text/plain')
    for words in ('Copyright (C) 2026 Rayon Hunte\n', 'ABSOLUTELY NO', 'GNU AFFERO GENERAL PUBLIC LICENSE', '13. Remote Network Interaction'):
        assert words in page.text


def test_private_files_cannot_reach_the_image_builder():
    """In a .dockerignore, !folder/ lets in everything under that folder, such as settings and backups."""
    root = Path(__file__).resolve().parents[1]
    rules = [line for line in (root/'.dockerignore').read_text().splitlines() if line and line[0] != '#']
    allowed = [line[1:] for line in rules if line[0] == '!']
    assert rules[0] == '**' and not [line for line in allowed if line.endswith('/') or (root/line).is_dir()]
    assert [line for line in allowed if line.startswith('selfhost')] == ['selfhost/Caddyfile']
