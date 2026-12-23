# Software by other people

OpenTurn uses these packages at run time. Each keeps its own license and copyright; the full texts come with the packages when you install or build OpenTurn. In a container image, this list is `/app/THIRD_PARTY.md`, the texts for the packages built into the page script are in `/app/licenses`, and each Python package keeps its text in its own folder. Development and test tools are not listed.

| Package | License | Project |
| --- | --- | --- |
| alembic | MIT | https://alembic.sqlalchemy.org |
| annotated-doc | MIT | https://github.com/fastapi/annotated-doc |
| annotated-types | MIT | https://github.com/annotated-types/annotated-types |
| anyio | MIT | https://github.com/agronholm/anyio |
| certifi | Mozilla Public License 2.0 (MPL 2.0) | https://github.com/certifi/python-certifi |
| cffi | MIT-0 | https://github.com/python-cffi/cffi |
| click | BSD-3-Clause | https://github.com/pallets/click/ |
| cryptography | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography |
| fastapi | MIT | https://github.com/fastapi/fastapi |
| h11 | MIT License | https://github.com/python-hyper/h11 |
| httpcore | BSD-3-Clause | https://www.encode.io/httpcore/ |
| httpx | BSD License | https://github.com/encode/httpx |
| idna | BSD-3-Clause | https://github.com/kjd/idna |
| mako | MIT | https://www.makotemplates.org/ |
| markupsafe | BSD-3-Clause | https://github.com/pallets/markupsafe/ |
| opentelemetry-api | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/opentelemetry-api |
| psycopg | LGPL-3.0-only | https://psycopg.org/ |
| psycopg-binary | LGPL-3.0-only | https://psycopg.org/ |
| pycparser | BSD-3-Clause | https://github.com/eliben/pycparser |
| pydantic | MIT | https://github.com/pydantic/pydantic |
| pydantic-core | MIT | https://github.com/pydantic |
| pyjwt | MIT | https://github.com/jpadilla/pyjwt |
| sqlalchemy | MIT | https://www.sqlalchemy.org |
| starlette | BSD-3-Clause | https://github.com/Kludex/starlette |
| typing-extensions | PSF-2.0 | https://github.com/python/typing_extensions |
| typing-inspection | MIT | https://github.com/pydantic/typing-inspection |
| uvicorn | BSD-3-Clause | https://uvicorn.dev/ |
| react | MIT | https://github.com/react/react |
| react-dom | MIT | https://github.com/react/react |
| scheduler | MIT | https://github.com/react/react |
| lucide-react | ISC | https://github.com/lucide-icons/lucide |

The self-hosted setup also runs these unmodified container images: PostgreSQL (PostgreSQL License), Caddy (Apache-2.0), Python (PSF License) and their Alpine or Debian base systems.
