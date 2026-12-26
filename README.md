![MPTVSeries-API](src/mptvseries_api/static/banner.svg)

[![CI](https://github.com/madmickstar/mptvseries-api/actions/workflows/ci.yml/badge.svg)](https://github.com/madmickstar/mptvseries-api/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
![Python 3.10 | 3.11 | 3.12](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue)

- [mptvseries-api](#mptvseries-api)
- [Metadata providers](#metadata-providers)
- [Settings GUI](#settings-gui)
- [Quick start: Windows](#quick-start-windows)
- [Quick start: Linux](#quick-start-linux)
- [PKI (certificates)](#pki-certificates)
- [How it works](#how-it-works)
- [License](#license)

---

## mptvseries-api

A Python proxy that lets MediaPortal's **MP-TVSeries** plugin keep fetching TV metadata. It answers in
**TheTVDB's retired v1 XML API**, which is all the plugin speaks, and fills the answers from a modern
metadata provider:

| Provider | Used for | Needs | Cost |
| --- | --- | --- | --- |
| [TheTVDB v4](https://thetvdb.com) (default) | all metadata and artwork | `TVDB_API_KEY` | paid / subscription |
| [TMDb](https://www.themoviedb.org) | all metadata and artwork except series banners | `TMDB_TOKEN` | free for non-commercial use |
| [fanart.tv](https://fanart.tv) | series banners, alongside TMDb | `FANART_API_KEY` | free key |

The plugin builds URLs like `{server}/api/{key}/series/7880/all/en.zip`, which TheTVDB no longer serves.
Rather than rewrite a .NET plugin, this proxy reproduces those responses.

> **Not affiliated with TheTVDB, TMDb or fanart.tv.** You need your own keys and must follow each
> provider's terms of use.
>
> This product uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB.

---

## Metadata providers

Pick one with `METADATA_PROVIDER=tvdb` (default) or `METADATA_PROVIDER=tmdb`. fanart.tv is an add-on to
TMDb, not a provider of its own.

```ini
# TheTVDB
METADATA_PROVIDER=tvdb
TVDB_API_KEY=...

# TMDb, with fanart.tv banners
METADATA_PROVIDER=tmdb
TMDB_TOKEN=...            # the "API Read Access Token"
FANART_API_KEY=...        # optional; FANART_CLIENT_KEY too if you have a personal key
```

What differs under TMDb:

| Area | `tvdb` | `tmdb` |
| --- | --- | --- |
| Series banners | from TheTVDB | only with `FANART_API_KEY` |
| Season ordering | `SEASON_TYPE` | default order only |
| Updates feed | series and episodes (banners optional) | series only, and only series this proxy has already looked up |
| Languages list | from v4 | built-in table |
| Director / writer / guest stars | left empty | with `EPISODE_DETAILS=true` |
| `mptvseries-api check` and `probe` | supported | not supported (they test TheTVDB only) |
| `/healthz` | probes upstream and credentials | reports status only, probes nothing |

**IDs.** The plugin only knows TheTVDB series ids, so the proxy translates them through TMDb. A show TMDb
cannot link to TheTVDB is published as `900000000 + TMDb id`. Episode ids are always of that synthetic
form. The mapping is kept in `tmdb_ids.json` under `CACHE_DIR`, so keep that directory when upgrading.

Test a fanart.tv key with `python -m mptvseries_api.fanart <tvdb_series_id>`.

---

## Settings GUI

Open `https://localhost:8443/` to edit settings in a browser. It saves to `.env` and applies the change
straight away; only `HOST`, `PORT`, `SSL_CERTFILE` and `SSL_KEYFILE` need a restart.

The Home page picks the metadata provider and shows whether its API keys work. "Reload settings" picks up
edits made to `.env` by hand. From another machine, set `GUI_PASSWORD` in `.env` first (any username works). API keys are never
sent back to the browser.

**Logos:** the About page shows the files in `src/mptvseries_api/static/logos/`. `tvdb.svg` and `fanart.svg` are
this project's own text badges. `tmdb.svg` is TMDb's logo, which belongs to TMDB and is not covered by the MIT
licence.

---

## Quick start: Windows

Needs [Python 3.10 or newer](https://www.python.org/downloads/).

1. Double-click `install.bat`. It creates `.venv`, installs the app and creates `.env`.
2. Edit `.env` and set your provider and API key.
3. Put `cert.pem` and `key.pem` in `certs\` (see [PKI](#pki-certificates)).
4. Double-click `start.bat`.

In MediaPortal, go to MP-TVSeries → **Online settings → Mirror** and set the base URL of this proxy,
e.g. `https://tvdb.local:8443`.

Full instructions, including firewall, updating and Task Scheduler:
**[Installing on Windows](docs/install-windows.md)**

---

## Quick start: Linux

Needs Python 3.10 or newer, `git` and venv support (Debian/Ubuntu: `sudo apt install python3-venv git`).
Everything runs from a virtual environment in `.venv`.

```bash
sudo git clone https://github.com/madmickstar/mptvseries-api.git /opt/mptvseries-api
sudo chown -R "$USER": /opt/mptvseries-api
cd /opt/mptvseries-api
python3 -m venv .venv
.venv/bin/pip install -e .
cp .env.example .env                  # then set your provider and API key
# put cert.pem and key.pem in ./certs
.venv/bin/mptvseries-api serve
```

In MediaPortal, go to MP-TVSeries → **Online settings → Mirror** and set the base URL of this proxy,
e.g. `https://tvdb.local:8443`.

Full instructions, including the service account and running as a systemd service:
**[Installing on Linux](docs/install-linux.md)**

---

## PKI (certificates)

HTTPS is required. MP-TVSeries rewrites `http://` mirror addresses to `https://`, so the proxy needs a
certificate, and the MediaPortal machine must trust it. Otherwise the connection is rejected and the plugin
reports nothing useful.

**Option 1: your own CA.** My [mypki](https://github.com/madmickstar/mypki) project is a small self-hosted PKI
app for home and lab use. Use it to create a root CA and issue a `server` certificate for the proxy's name,
save that as `certs/cert.pem` and `certs/key.pem`, then trust the CA on the MediaPortal machine.

**Option 2: a self-signed certificate.** Replace `tvdb.local` with the name MediaPortal will use:

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -keyout certs/key.pem -out certs/cert.pem \
  -subj "/CN=tvdb.local" -addext "subjectAltName=DNS:tvdb.local"
```

On Windows, `openssl` comes with Git for Windows. In Git Bash, put `MSYS_NO_PATHCONV=1` in front of the
command, or Git Bash rewrites `/CN=...` as a file path.

Then import `cert.pem` into "Trusted Root Certification Authorities" (Local Computer) on the MediaPortal machine.

---

## How it works

Endpoints, plugin quirks, every configuration setting, logging, caching, known gaps and development:
**[How it works](docs/how-it-works.md)**

---

## License

MIT, see [LICENSE](LICENSE). Notes on the upstream sources this project cites are in
[How it works](docs/how-it-works.md#upstream-sources-and-licensing).
