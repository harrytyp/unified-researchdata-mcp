# Third-party components

This repository is MIT licensed (see `LICENSE`). The following components keep their own
licenses and are not covered by it.

## Source components

| Component | License | Location |
|---|---|---|
| NOMAD Oasis plugins and distribution | Apache License 2.0 | `nomad/`, see `nomad/LICENSE` |
| datatagger-mcp | MIT | submodule, tum-research-data-hub/datatagger-mcp |
| elabmcp | MIT | submodule, tum-research-data-hub/elabmcp |
| nomad-mcp | MIT | submodule, e-conversion/nomad-oasis-mcp |
| elabR | MIT | submodule, MarvinLuepke/elabR |

Each submodule ships its own license file with its sources.

## Python packages installed into the images

The images built from this repository install the packages below at build time. Most are
MIT, BSD or PSF and only require that their copyright notice and permission text travel
with the copy — `pip` already places each package's `licenses/` directory inside
`site-packages`, so those are present in the image. The four entries in the next section
carry obligations that are easy to miss, which is why the full texts are in `licenses/`.

The table is the **union** of what the `datatagger-proxy` and `elabmcp` images install; the
`elab-app` and `proespm-app` images are outside this audit and need their own pass.

Versions as measured on 30 November 2026 (Python 3.12, MCP SDK 2.3.0). Versions are pinned
only by `pyproject.toml` ranges, so re-derive this table when the images are rebuilt with
new pins:

```
uv venv /tmp/lic && uv pip install --python /tmp/lic/bin/python \
  -r datatagger-proxy/requirements.txt \
  "mcp>=2.2.0,<3" httpx pyyaml fastapi uvicorn python-multipart starlette pip-licenses
/tmp/lic/bin/python -m piplicenses --format=markdown --with-urls
```

| Package | Version | License | Project |
|---|---|---|---|
| annotated-doc | 0.0.7 | MIT | https://github.com/fastapi/annotated-doc |
| annotated-types | 0.8.0 | MIT | https://github.com/annotated-types/annotated-types |
| anyio | 4.16.0 | MIT | https://github.com/agronholm/anyio |
| attrs | 26.1.0 | MIT | https://github.com/python-attrs/attrs |
| certifi | 2026.11.20 | **MPL-2.0** | https://github.com/certifi/python-certifi |
| cffi | 2.1.1 | MIT-0 | https://github.com/python-cffi/cffi |
| click | 8.5.1 | BSD-3-Clause | https://github.com/pallets/click/ |
| cryptography | 50.0.2 | **Apache-2.0** (or BSD-3) | https://github.com/pyca/cryptography |
| fastapi | 0.165.0 | MIT | https://github.com/fastapi/fastapi |
| h11 | 0.16.0 | MIT | https://github.com/python-hyper/h11 |
| httpcore | 1.0.9 | BSD-3-Clause | https://github.com/encode/httpcore |
| httpcore2 | 2.16.2 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| httpx | 0.29.0 | BSD-3-Clause | https://github.com/encode/httpx |
| httpx2 | 2.16.2 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| idna | 3.20 | BSD-3-Clause | https://github.com/kjd/idna |
| jsonschema | 4.26.0 | MIT | https://github.com/python-jsonschema/jsonschema |
| jsonschema-specifications | 2025.9.1 | MIT | https://github.com/python-jsonschema/jsonschema-specifications |
| mcp | 2.3.0 | MIT | https://modelcontextprotocol.io |
| mcp-types | 2.3.0 | MIT | https://modelcontextprotocol.io |
| opentelemetry-api | 1.45.2 | **Apache-2.0** | https://github.com/open-telemetry/opentelemetry-python |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| pydantic | 2.14.4 | MIT | https://github.com/pydantic/pydantic |
| pydantic_core | 2.50.5 | MIT | https://github.com/pydantic |
| PyJWT | 2.15.1 | MIT | https://github.com/jpadilla/pyjwt |
| python-multipart | 0.0.34 | **Apache-2.0** | https://github.com/Kludex/python-multipart |
| pywin32 | 312 | PSF-2.0 | https://github.com/mhammond/pywin32 |
| PyYAML | 6.0.4 | MIT | https://pyyaml.org/ |
| referencing | 0.37.0 | MIT | https://github.com/python-jsonschema/referencing |
| rpds-py | 2026.9.1 | MIT | https://github.com/crate-py/rpds |
| sse-starlette | 3.7.1 | BSD-3-Clause | https://github.com/sysid/sse-starlette |
| starlette | 1.10.0 | BSD-3-Clause | https://github.com/Kludex/starlette |
| truststore | 0.10.5 | MIT | https://github.com/sethmlarson/truststore |
| typing-inspection | 0.4.5 | MIT | https://github.com/pydantic/typing-inspection |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| uvicorn | 0.55.0 | BSD-3-Clause | https://github.com/Kludex/uvicorn |

`pywin32`, `colorama` and `click` reach the image only on the platforms their markers name;
`pywin32` is Windows-only and is therefore absent from the Linux images. `httpx2`, `httpcore2`
and `mcp-types` are the SDK's own split-out packages, not separate projects.

No package in this set is GPL, LGPL or AGPL, so nothing here forces this repository's own
code to be published under a copyleft licence. The MIT/BSD/PSF majority needs only that its
copyright line and permission text travel with the copy, which `pip` does on its own.

## The four that need more than a copyright line

**Apache-2.0 — cryptography, opentelemetry-api, python-multipart.** Apache-2.0 §4(a)
requires a copy of the licence with any distribution; the full text is
`licenses/Apache-2.0.txt`. §4(d) requires passing on a `NOTICE` file if one exists — none of
these three ships a separate `NOTICE` file, so no extra attribution list applies. `4(b)`
only matters if we modify the packages; we do not.

**MPL-2.0 — certifi.** File-level copyleft: the MPL applies to certifi's own files, not to
anything that merely imports it, so this repository's licence is unaffected. §3.1 requires
telling recipients how to obtain the source of the covered files; certifi's own notice
already names it (`https://hg.mozilla.org/mozilla-central/.../certdata.txt`), and the
unmodified form is on PyPI. Both are kept in `licenses/MPL-2.0-certifi.txt`.

**cryptography** is offered under Apache-2.0 *or* BSD-3-Clause (both texts ship in its
`dist-info/licenses/`). Apache-2.0 is documented here, which is the stricter of the two.

**Python itself** (the `python:3.12-slim` base image) is under the PSF licence and is not
covered by this repository's MIT licence.

## Where the texts are actually shipped

The obligations above are satisfied by the `licenses/` files in this repository *and* by
what `pip` puts into the image. Verified on the built image layout: every package installs
a `licenses/` directory inside its `dist-info`, so `Apache-2.0` is present for the three
Apache packages, `LICENSE.APACHE` and `LICENSE.BSD` for cryptography, and certifi's own MPL
notice. The files in `licenses/` are the readable summary for someone reading this
repository instead of the image.

If an image is ever built with those directories stripped (a `find -delete` cleanup step,
a distroless assembly that copies only `site-packages`), the obligation falls back on
`licenses/` alone, and that directory must then be copied into the image.
