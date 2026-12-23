"""
Цикл P10: поисковая настройка "ResumeAI Polyglot": title/description/canonical/Open Graph на публичных страницах,
noindex на служебных, /robots.txt и /sitemap.xml. Пути от __file__. Запуск: python -m pytest tests/test_frontend_seo.py -q
"""
import os
import re
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ['FLASK_ENV'] = 'testing'
os.environ.setdefault('SECRET_KEY', 'test-secret-key-for-tests-only')
os.environ.setdefault('JWT_SECRET_KEY', 'test-jwt-secret-for-tests-only')

BASE = 'https://resumeai-2-uaul.onrender.com'
PUBLIC = {'index.html': '/', 'help.html': '/help.html', 'privacy.html': '/privacy.html', 'terms.html': '/terms.html'}
SERVICE = ['login.html', 'dashboard.html', 'history.html', 'admin.html', 'admin-login.html']


def _read(name):
    with open(os.path.join(ROOT, name), 'rb') as f:
        return f.read().decode('utf-8-sig').replace('\r\n', '\n')


def _head(name):
    h = _read(name)
    return h[h.index('<head>'):h.index('</head>')]


def _one(name, pattern):
    found = re.findall(pattern, _head(name))
    assert len(found) == 1, (name, pattern, found)
    return found[0]


@pytest.mark.parametrize('name', list(PUBLIC))
def test_public_page_tags(name):
    url = BASE + PUBLIC[name]
    title = _one(name, r'<title>([^<]*)</title>')
    desc = _one(name, r'<meta name="description" content="([^"]*)">')
    assert 'ResumeAI Polyglot' in title and len(title) <= 60
    assert 0 < len(desc) <= 155
    assert _one(name, r'<link rel="canonical" href="([^"]*)">') == url
    assert _one(name, r'<meta property="og:title" content="([^"]*)">') == title
    assert _one(name, r'<meta property="og:description" content="([^"]*)">') == desc
    assert _one(name, r'<meta property="og:url" content="([^"]*)">') == url
    assert _one(name, r'<meta property="og:type" content="([^"]*)">') == 'website'
    assert _one(name, r'<meta property="og:site_name" content="([^"]*)">') == 'ResumeAI Polyglot'
    assert 'noindex' not in _head(name)
    assert not re.search(r'guarantee|\bbest\b', title + desc, re.I)


def test_titles_and_descriptions_are_unique():
    titles = [_one(n, r'<title>([^<]*)</title>') for n in PUBLIC]
    descs = [_one(n, r'<meta name="description" content="([^"]*)">') for n in PUBLIC]
    assert len(set(titles)) == len(PUBLIC) and len(set(descs)) == len(PUBLIC)


def test_index_description_states_only_the_facts():
    d = _one('index.html', r'<meta name="description" content="([^"]*)">')
    for word in ('English', 'Russian', 'Ukrainian', 'Chinese', 'Hebrew', 'Arabic', 'beta', 'DOCX', 'ODT', 'RTF', '2 free credits'):
        assert word in d
    assert 'PDF' not in d


@pytest.mark.parametrize('name', SERVICE)
def test_service_pages_are_noindex(name):
    assert _head(name).count('<meta name="robots" content="noindex">') == 1


def test_footer_names_the_product_and_extra_paragraph_is_gone():
    h = _read('index.html')
    footer = h[h.index('<footer'):h.index('</footer>')]
    assert footer.count('ResumeAI Polyglot — ') == 1
    assert 'Use the same email at checkout as in your ResumeAI account' not in h
    assert 'id="buyHint"' in h


@pytest.fixture(scope='module')
def client():
    from app import create_app
    return create_app('testing').test_client()


def test_robots_txt_is_served(client):
    r = client.get('/robots.txt')
    assert r.status_code == 200
    lines = r.data.decode().replace('\r\n', '\n').split('\n')
    for line in ('User-agent: *', 'Allow: /', 'Disallow: /admin', 'Disallow: /admin-login.html', 'Disallow: /api/',
                 'Sitemap: %s/sitemap.xml' % BASE):
        assert line in lines
    assert 'Disallow: /' not in lines


def test_sitemap_xml_is_served_with_public_pages_only(client):
    r = client.get('/sitemap.xml')
    assert r.status_code == 200 and 'xml' in r.content_type
    ns = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
    locs = [e.text for e in ET.fromstring(r.data).iter(ns + 'loc')]
    assert locs == [BASE + p for p in PUBLIC.values()]
