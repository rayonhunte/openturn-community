"""Where people who use this copy of OpenTurn can get its source code (AGPL section 13)."""
import os
import re

VERSION = '0.2.0'  # The same as package.json, which the running app does not carry.

# The public repository. A release is not prepared without it.
SOURCE_URL = 'https://github.com/rayonhunte/openturn-community'
URL = re.compile(r'https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~/%@+-]*)?')

# What the welcome page says before there is a public address, and what it says after.
SOON = {
    'The public source repository is coming soon.': 'The <a href="{url}">source code</a> is public.',
    '<span class="btn soon" aria-disabled="true">Source code · coming soon</span>':
        '<a class="btn light" href="{url}">Source code</a>',
    'Source code coming soon': '<a href="{url}">Source code</a>',
}


def link_source(html, url):
    for before, after in SOON.items() if url else ():
        html = html.replace(before, after.format(url=url))
    return html


def source_url():
    """Whoever runs a modified version sets OPENTURN_SOURCE_URL to their own source."""
    value = os.environ.get('OPENTURN_SOURCE_URL') or SOURCE_URL
    if value and not URL.fullmatch(value):
        raise ValueError('OPENTURN_SOURCE_URL must be a plain https:// address.')
    return value
